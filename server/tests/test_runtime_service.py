"""Real PostgreSQL tests for unified runtime transactions and HTTP scopes."""
from tests.postgres_fixture import loopback_conninfo
from concurrent.futures import ThreadPoolExecutor
from base64 import b64encode
import importlib.util
from datetime import datetime
import json
from pathlib import Path
from random import Random
import struct
import tempfile
import unittest
from unittest.mock import patch
import zlib

import psycopg
from psycopg import sql
from psycopg.conninfo import make_conninfo
from psycopg.rows import dict_row

from business.security import password_hash, token_digest, verify_password
from business.store import Problem
from management import runtime_schema
from management.runtime_service import RuntimeStore
from tests.runtime_permission_checks import ADMIN as ORGANIZATION_ADMIN_TOKEN, PermissionAlignmentChecks


USER_TOKEN = 'wxu_' + 'u' * 43
OTHER_USER_TOKEN = 'wxu_' + 'v' * 43
ADMIN_TOKEN = 'wxu_' + 'a' * 43
ENROLLMENT_TOKEN = 'wxu_' + 'n' * 43
DEVICE_TOKEN = 'wxd_' + 'd' * 43


def checkin(ref='offline-1'):
    return dict(event_ref=ref, lesson_id='lesson-a', student_id='student-a',
                occurred_at=100, attendance_revision=0, balance_revision=1,
                previous_balance_units=10, consumed_units=1)


def correction(ref='teacher-1'):
    return dict(student_id='student-a', reason='虚构测试原因', event_ref=ref, expected_revision=0)


FACE_KEY = 'AAECAwQFBgcICQoLDA0ODxAREhMUFRYXGBkaGxwdHh8='


def face_frames(position=0):
    frame = [0.0] * 128
    frame[position] = 1.0
    return [frame.copy(), frame.copy(), frame.copy()]


def face_profile(ref='face-profile-1', frames=None):
    return dict(model_version='sface-int8bq-v1', descriptors=frames or face_frames(),
                consent_ref='fiction-guardian-consent-2026', command_ref=ref)


def face_checkin(ref='web-face-1', frames=None, student_id='student-a'):
    return dict(event_ref=ref, student_id=student_id, model_version='sface-int8bq-v1',
                descriptors=frames or face_frames())


@unittest.skipUnless(importlib.util.find_spec('pgserver'), 'optional pgserver is not installed')
class RuntimeBusinessTests(PermissionAlignmentChecks, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import pgserver
        cls.tmp = tempfile.TemporaryDirectory(prefix='runtime-business-pg-')
        cls.server = pgserver.get_server(str(Path(cls.tmp.name) / 'data'), cleanup_mode='stop')
        cls.base = loopback_conninfo(cls.server)
        cls.sequence = 0

    @classmethod
    def tearDownClass(cls):
        cls.server.cleanup()
        cls.tmp.cleanup()

    def setUp(self):
        type(self).sequence += 1
        self.name = 'runtime_business_' + str(type(self).sequence)
        with psycopg.connect(self.base, dbname='postgres', autocommit=True) as connection:
            connection.execute(sql.SQL('CREATE DATABASE {}').format(sql.Identifier(self.name)))
        self.addCleanup(self.drop_database)
        self.conninfo = make_conninfo(self.base, dbname=self.name)
        with psycopg.connect(self.conninfo) as connection:
            connection.execute(runtime_schema.full_schema())
            self.seed(connection)
        self.store = RuntimeStore(self.conninfo, lambda: 1000)

    def drop_database(self):
        with psycopg.connect(self.base, dbname='postgres', autocommit=True) as connection:
            connection.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(self.name)))

    @staticmethod
    def seed(connection):
        connection.execute("""
            INSERT INTO organizations VALUES('org-fiction','fiction',1);
            INSERT INTO courses VALUES
                ('course-a','org-fiction','虚构课程','虚构课程内容',12800,TRUE,1),
                ('course-b','org-fiction','虚构课程乙','虚构课程乙内容',19800,TRUE,1);
            INSERT INTO classes VALUES
                ('class-a','org-fiction','虚构甲班','course-a',1),
                ('class-b','org-fiction','虚构乙班','course-b',1);
            INSERT INTO students(id,org_id,name,external_ref,active) VALUES
                ('student-a','org-fiction','虚构学生甲','fiction-a',TRUE),
                ('student-b','org-fiction','虚构学生乙','fiction-b',TRUE);
            INSERT INTO student_class_enrollments VALUES
                ('enrollment-a','org-fiction','student-a','class-a',0,NULL,0),
                ('enrollment-b','org-fiction','student-b','class-b',0,NULL,0);
            INSERT INTO users VALUES
                ('teacher-a','org-fiction','fiction-teacher-a','虚构教师甲',TRUE,1,FALSE),
                ('teacher-b','org-fiction','fiction-teacher-b','虚构教师乙',TRUE,1,FALSE),
                ('admin-a','org-fiction','fiction-admin-a','虚构管理员',TRUE,1,FALSE);
            INSERT INTO roles VALUES
                ('org-fiction','teacher-a','teacher'),('org-fiction','teacher-b','teacher'),
                ('org-fiction','admin-a','admin');
            INSERT INTO teacher_classes VALUES
                ('org-fiction','teacher-a','class-a'),('org-fiction','teacher-b','class-b');
            INSERT INTO devices VALUES('device-a','org-fiction','虚构平板',TRUE,1,FALSE);
            INSERT INTO device_classes VALUES('org-fiction','device-a','class-a');
            INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                ('lesson-a','org-fiction','class-a',100,200,'scheduled',1),
                ('lesson-b','org-fiction','class-b',100,200,'scheduled',1);
            INSERT INTO lesson_teachers VALUES
                ('org-fiction','lesson-a','teacher-a','虚构教师甲'),
                ('org-fiction','lesson-b','teacher-b','虚构教师乙');
            INSERT INTO lesson_students VALUES
                ('org-fiction','class-a','lesson-a','student-a',TRUE,1),
                ('org-fiction','class-b','lesson-b','student-b',TRUE,1);
            INSERT INTO opening_balances VALUES
                ('org-fiction','student-a',10,'manual_review','fiction-review'),
                ('org-fiction','student-b',10,'manual_review','fiction-review');
            INSERT INTO student_balances VALUES
                ('org-fiction','student-a',10,1,1),('org-fiction','student-b',10,1,1);
            INSERT INTO balance_ledger VALUES
                ('ledger-a','org-fiction','student-a','opening','opening-a',0,10,10,0,1,'system',NULL,'虚构期初',1),
                ('ledger-b','org-fiction','student-b','opening','opening-b',0,10,10,0,1,'system',NULL,'虚构期初',1);
            INSERT INTO attendance_records VALUES
                ('org-fiction','lesson-a','student-a','missing',0,NULL,1),
                ('org-fiction','lesson-b','student-b','missing',0,NULL,1);
        """)
        connection.execute("INSERT INTO device_credentials VALUES('org-fiction','device-a','generation-a',%s,1,100000,NULL)",
                           (token_digest(DEVICE_TOKEN),))
        connection.execute("""INSERT INTO auth_sessions VALUES
            ('session-a','org-fiction','teacher-a',%s,1,100000,NULL),
            ('session-b','org-fiction','teacher-b',%s,1,100000,NULL),
            ('session-admin','org-fiction','admin-a',%s,1,100000,NULL)""",
            (token_digest(USER_TOKEN), token_digest(OTHER_USER_TOKEN), token_digest(ADMIN_TOKEN)))

    def read(self, query, params=()):
        with psycopg.connect(self.conninfo, row_factory=dict_row) as connection:
            return connection.execute(query, params).fetchone()

    def assert_problem(self, status, code, function, *args):
        with self.assertRaises(Problem) as caught:
            function(*args)
        self.assertEqual((status, code), (caught.exception.status, caught.exception.code))


    def test_readiness_rejects_missing_migrations_tables_and_database_errors(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        self.assertEqual(200, client.get('/health/ready').status_code)
        with psycopg.connect(self.conninfo) as db:
            db.execute("DELETE FROM schema_migrations WHERE version='runtime-campus-access-v1'")
        response = client.get('/health/ready')
        self.assertEqual(503, response.status_code)
        self.assertEqual('schema_incomplete', response.json()['status'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO schema_migrations VALUES('runtime-campus-access-v1',1)")
            db.execute("ALTER TABLE organization_staff_access RENAME TO unavailable_staff_access")
        self.assertEqual(503, client.get('/health/ready').status_code)
        with patch('management.runtime_service.RuntimeStore.connect',
                   side_effect=psycopg.OperationalError('private connection detail')):
            response = client.get('/health/ready')
        self.assertEqual(503, response.status_code)
        self.assertNotIn('private connection detail', response.text)
        self.assertEqual('database_unavailable', response.json()['status'])

    def test_admin_directory_keeps_students_with_unreviewed_opening_balance(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO students(id,org_id,name,external_ref,active) "
                       "VALUES('student-pending','org-fiction','Fiction pending','pending',TRUE)")
        items = self.store.admin_students(ADMIN_TOKEN)['items']
        pending = next(row for row in items if row['id'] == 'student-pending')
        self.assertIsNone(pending['balance_units'])
        self.assertEqual(3, len(items))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])


    def test_account_admin_migration_preserves_existing_access(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("""ALTER TABLE organization_staff_access DROP CONSTRAINT organization_staff_access_role_check;
                ALTER TABLE organization_staff_access ADD CONSTRAINT organization_staff_access_role_check
                    CHECK (role IN ('owner','campus_admin','performance_reviewer'));
                INSERT INTO organization_staff_access VALUES('org-fiction','admin-a','owner',NULL);
                DELETE FROM schema_migrations WHERE version='runtime-account-admin-v1'""")
            self.assertEqual('schema_incomplete', runtime_schema.runtime_readiness(db)['status'])
            runtime_schema.upgrade_staff_schema(db)
            runtime_schema.upgrade_staff_schema(db)
            self.assertEqual('ready', runtime_schema.runtime_readiness(db)['status'])
            db.execute("INSERT INTO organization_staff_access VALUES('org-fiction','teacher-a','account_admin',NULL)")
        self.assertEqual(['owner'], self.store.me(ADMIN_TOKEN)['roles'])
        self.assertEqual(['account_admin', 'admin', 'teacher'], self.store.me(USER_TOKEN)['roles'])

    def test_owner_is_read_only_and_administrator_can_manage_roles_and_business(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        password = 'fictional-organization-admin-password'
        with psycopg.connect(self.conninfo, row_factory=dict_row) as db:
            manager_id = self.provision_management_fixture(db, password)
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        owner = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        admin = {'Authorization': 'Bearer ' + ORGANIZATION_ADMIN_TOKEN}
        self.assertEqual(['owner'], client.get('/v1/me', headers=owner).json()['roles'])
        self.assertEqual(['account_admin', 'admin'], client.get('/v1/me', headers=admin).json()['roles'])
        for path in ('/v1/admin/accounts', '/v1/admin/campuses', '/v1/admin/students',
                     '/v1/admin/classes', '/v1/admin/reports/weekly', '/v1/admin/reports/monthly',
                     '/v1/admin/report-runs?kind=weekly&period_start=1969-12-29',
                     '/v1/owner/staff-access', '/v1/owner/access-audit', '/v1/fee-reviews',
                     '/v1/balance-adjustment-requests', '/v1/course-fee-proposals'):
            self.assertEqual(200, client.get(path, headers=owner).status_code, path)
        self.assertFalse(any(item['editable'] for item in
                             client.get('/v1/admin/accounts', headers=owner).json()['items']))
        self.assertEqual(403, client.get('/v1/admin/staff-access', headers=teacher).status_code)
        campus_data = {'name': '虚构新校区'}
        self.assertEqual(403, client.post('/v1/admin/campuses', headers=owner, json=campus_data).status_code)
        campus = client.post('/v1/admin/campuses', headers=admin, json=campus_data)
        self.assertEqual(201, campus.status_code, campus.text)
        campus_id = campus.json()['id']
        account_data = self.account_data('manager-teacher', login='managed.teacher',
                                         campus_id=campus_id)
        self.assertEqual(403, client.post('/v1/admin/accounts', headers=owner, json=account_data).status_code)
        account = client.post('/v1/admin/accounts', headers=admin, json=account_data)
        self.assertEqual(201, account.status_code, account.text)
        user_id = account.json()['user_id']
        profile_path = '/v1/admin/accounts/' + user_id + '/profile'
        profile = dict(login='renamed.teacher', display_name='虚构更新姓名', reason='核对实名',
                       expected_version=0, command_ref='manager-profile')
        self.assertEqual(403, client.put(profile_path, headers=owner, json=profile).status_code)
        managed_login = self.store.login('', 'managed.teacher', account.json()['activation_code'], 'managed-teacher',activation_password=password)['access_token']
        changed = client.put(profile_path, headers=admin, json=profile)
        self.assertEqual(200, changed.status_code, changed.text)
        self.assertEqual((1, 1), (changed.json()['version'], changed.json()['sessions_revoked']))
        self.assertTrue(client.put(profile_path, headers=admin, json=profile).json()['duplicate'])
        self.assert_problem(401, 'unauthorized', self.store.me, managed_login)

        grant = dict(login='renamed.teacher', user_id=user_id, role='campus_admin',
                     campus_id=campus_id, reason='虚构授权')
        for path in ('/v1/admin/staff-access', '/v1/owner/staff-access'):
            self.assertEqual(403, client.put(path, headers=owner, json=grant).status_code)
        self.assertEqual(200, client.put('/v1/admin/staff-access', headers=admin, json=grant).status_code)
        handoff = dict(login='organization-admin', user_id=manager_id, role=None,
                       campus_id=None, reason='虚构交接')
        self.assertEqual('last_administrator', client.put('/v1/admin/staff-access', headers=admin,
                                                        json=handoff).json()['error']['code'])
        status_path = '/v1/admin/accounts/' + manager_id + '/status'
        self.assertEqual('last_administrator', client.put(status_path, headers=admin, json=
                         self.account_status_data('disable-last')).json()['error']['code'])
        peer = client.put('/v1/admin/staff-access', headers=admin, json=dict(
            login='another.admin', role='account_admin', campus_id=None, display_name='虚构接班人',
            reason='虚构新增管理员'))
        self.assertEqual(200, peer.status_code, peer.text)
        self.store.login('', 'another.admin', peer.json()['activation_code'], 'peer',activation_password=password)
        owner_role = dict(login='fiction-admin-a', role='account_admin', campus_id=None, reason='虚构越权')
        self.assertEqual(409, client.put('/v1/admin/staff-access', headers=admin, json=owner_role).status_code)
        balance = dict(units=12, reason='虚构余额核对', expected_revision=1, command_ref='admin-balances')
        balance_path = '/v1/owner/students/student-a/balance'
        self.assertEqual(403, client.put(balance_path, headers=owner, json=balance).status_code)
        self.assertEqual(200, client.put(balance_path, headers=admin, json=balance).status_code)
        self.assertEqual(200, client.put('/v1/admin/staff-access', headers=admin, json=handoff).status_code)
        self.assertEqual(401, client.get('/v1/me', headers=admin).status_code)
        peer_login = self.store.login('', 'another.admin', password, 'test-peer-admin')['access_token']
        self.assertIn('account_admin', self.store.me(peer_login)['roles'])

    def test_teacher_campus_login_and_substitute_fees(self):
        campus = self.store.admin_create_campus(ADMIN_TOKEN, '虚构北校区')
        password = 'fictional-password-for-fee-test'
        account = self.store.admin_create_account(ADMIN_TOKEN, {
            'login': 'fictional.substitute', 'display_name': '虚构代课老师',
            'campus_id': campus['id'], 'reason': '虚构测试', 'command_ref': 'campus-account'})
        substitute = self.store.login('', account['login'], account['activation_code'], 'staff-feature-test',activation_password=password)['access_token']
        self.assertEqual(campus['name'], self.store.me(substitute)['campus_name'])
        self.assert_problem(403, 'admin_required', self.store.admin_campuses, substitute)
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE lessons SET starts_at=2000,ends_at=7400 WHERE id='lesson-a'")
            connection.execute("UPDATE lessons SET starts_at=8000,ends_at=15200 WHERE id='lesson-b'")
        payload = {'teacher_id': account['user_id'], 'expected_version': 0,
                   'reason': '虚构代课', 'command_ref': 'substitute-once'}
        result = self.store.admin_substitute_lesson(ADMIN_TOKEN, 'lesson-a', payload)
        self.assertEqual(1, result['version'])
        self.assertTrue(self.store.admin_substitute_lesson(ADMIN_TOKEN, 'lesson-a', payload)['duplicate'])
        self.assertEqual([], self.store.teacher_lessons(USER_TOKEN)['items'])
        self.assertTrue(self.store.teacher_lessons(substitute)['items'][0]['is_substitute'])
        self.assert_problem(403, 'lesson_scope', self.store.teacher_lesson, USER_TOKEN, 'lesson-a')
        self.assert_problem(403, 'lesson_scope', self.store.teacher_lesson, substitute, 'lesson-b')
        self.assertEqual('student-a', self.store.teacher_lesson(substitute, 'lesson-a')['students'][0]['student_id'])
        self.assertEqual(0, self.store.teaching_fees(substitute, 'week')['total_cents'])
        self.store.clock = lambda: 16000
        self.store.teacher_correction(substitute, 'lesson-a', 'makeup', correction('fee-makeup'))
        self.store.teacher_correction(OTHER_USER_TOKEN, 'lesson-b', 'makeup',
                                      dict(correction('fee-other-makeup'), student_id='student-b'))
        own = self.store.teaching_fees(substitute, 'week')
        self.assertEqual(300, own['total_cents'])
        self.assertEqual([account['user_id']], [row['id'] for row in own['items']])
        self.assertEqual(0, self.store.teaching_fees(USER_TOKEN, 'week')['total_cents'])
        self.assertEqual(750, self.store.teaching_fees(ADMIN_TOKEN, 'month', administrator=True)['total_cents'])

    def test_dual_teacher_and_campus_admin_keep_separate_campus_scopes(self):
        north = self.store.admin_create_campus(ADMIN_TOKEN, '虚构北校区')['id']
        south = self.store.admin_create_campus(ADMIN_TOKEN, '虚构南校区')['id']
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE classes SET campus_id=%s WHERE id='class-a'", (south,))
            db.execute("UPDATE classes SET campus_id=%s WHERE id='class-b'", (north,))
            db.execute("UPDATE devices SET campus_id=%s WHERE id='device-a'", (south,))
            db.execute("INSERT INTO teacher_campuses VALUES('org-fiction','teacher-a',%s)", (south,))
            db.execute("""INSERT INTO organization_staff_access
                VALUES('org-fiction','teacher-a','campus_admin',%s)""", (north,))
        identity = self.store.me(USER_TOKEN)
        self.assertEqual(['campus_admin', 'teacher'], identity['roles'])
        self.assertEqual((north, '虚构北校区', '虚构南校区'),
                         (identity['campus_id'], identity['campus_name'], identity['teacher_campus_name']))
        self.assertEqual(['lesson-a'], [row['id'] for row in self.store.teacher_lessons(USER_TOKEN)['items']])
        self.assert_problem(403, 'lesson_scope', self.store.teacher_lesson, USER_TOKEN, 'lesson-b')
        self.assertEqual(['class-b'], [row['id'] for row in self.store.admin_classes(USER_TOKEN)['items']])
        self.assertEqual([], self.store.admin_devices(USER_TOKEN)['items'])

    def test_campus_permissions_and_monthly_review_are_isolated(self):
        north = self.store.admin_create_campus(ADMIN_TOKEN, '虚构北校区')['id']
        south = self.store.admin_create_campus(ADMIN_TOKEN, '虚构南校区')['id']
        password = 'fictional-staff-test-password'
        with psycopg.connect(self.conninfo, row_factory=dict_row) as connection:
            self.provision_management_fixture(connection, password)
            connection.execute("UPDATE lessons SET ends_at=5500 WHERE id='lesson-a'")
        self.assertIn('owner', self.store.me(ADMIN_TOKEN)['roles'])
        for class_id, campus_id in (('class-a', north), ('class-b', south)):
            self.store.assign_class_campus(ORGANIZATION_ADMIN_TOKEN, class_id, {
                'campus_id': campus_id, 'include_history': True, 'reason': '虚构校区归属'})
        for login, role, campus_id in (('north-admin', 'campus_admin', north),
                                       ('fee-reviewer', 'performance_reviewer', None)):
            issued=self.store.set_staff_access(ORGANIZATION_ADMIN_TOKEN, {'login': login, 'role': role, 'campus_id': campus_id,
                'display_name': login, 'reason': '虚构授权'})
            self.store.login('',login,issued['activation_code'],'test-staff',activation_password=password)
        admin = self.store.login('', 'north-admin', password, 'test-staff')['access_token']
        reviewer = self.store.login('', 'fee-reviewer', password, 'test-staff')['access_token']
        self.assertEqual(['class-a'], [row['id'] for row in self.store.admin_classes(admin)['items']])
        self.assertEqual(['student-a'], [row['id'] for row in self.store.admin_students(admin)['items']])
        self.assertEqual(['lesson-a'], [row['id'] for row in self.store.admin_lessons(admin)['items']])
        self.assertEqual(['device-a'], [row['id'] for row in self.store.admin_devices(admin)['items']])
        self.assert_problem(404, 'campus_scope', self.store.admin_lesson, admin, 'lesson-b')
        self.assert_problem(403, 'admin_required', self.store.admin_students, reviewer)
        self.assertEqual(0, self.store.admin_monthly_report(admin)['overall']['renewal_events'])
        self.assert_problem(404, 'campus_scope', self.store.preview_fee_review, admin, south, 'month', '1970-01-01')
        rate = {'rate_cents': 600, 'expected_version': 0, 'reason': '虚构费率调整', 'command_ref': 'campus-rate'}
        self.assert_problem(404, 'course_missing', self.store.submit_course_fee_proposal, admin, 'course-b', rate)
        self.assert_problem(403, 'admin_required', self.store.admin_set_course_teaching_fee, admin, 'course-a', rate)
        proposal = self.store.submit_course_fee_proposal(admin, 'course-a', rate)
        approval = {'action': 'approved', 'reason': '虚构批准'}
        self.assert_problem(403, 'account_admin_required', self.store.decide_course_fee_proposal, reviewer, proposal['id'], approval)
        self.assertEqual('approved', self.store.decide_course_fee_proposal(ORGANIZATION_ADMIN_TOKEN, proposal['id'], approval)['status'])
        self.assertEqual(600, next(row for row in self.store.admin_courses(admin)['items']
                                   if row['id'] == 'course-a')['teaching_fee_cents'])
        self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction('historical-review-attendance'))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute('UPDATE auth_sessions SET expires_at=9000000')
        self.store.clock = lambda: 3000000
        submitted = self.store.submit_fee_review(admin, {'campus_id': north, 'period': 'month',
            'date': '1970-01-01', 'reason': '虚构月度审核'})
        entries = self.store.fee_reviews(reviewer)
        self.assertEqual({north, south}, {row['id'] for row in entries['campuses']})
        snapshot = entries['items'][0]['snapshot']
        summary = self.store.fee_reviews(reviewer, include_snapshots=False)
        self.assertEqual([submitted['id']], [row['id'] for row in summary['items']])
        self.assertNotIn('snapshot', summary['items'][0])
        self.assertEqual({'version': 1, 'snapshot': snapshot}, self.store.fee_review_detail(admin, submitted['id']))
        self.assert_problem(403, 'review_required', self.store.fee_review_detail, USER_TOKEN, submitted['id'])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE organization_staff_access SET campus_id=%s WHERE role='campus_admin'", (south,))
        self.assert_problem(404, 'review_missing', self.store.fee_review_detail, admin, submitted['id'])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE organization_staff_access SET campus_id=%s WHERE role='campus_admin'", (north,))
        self.assertEqual(300, snapshot['total_cents'])
        self.assertEqual(1, snapshot['items'][0]['lessons'][0]['arrived_count'])
        self.assertNotIn('虚构学生甲', json.dumps(snapshot, ensure_ascii=False))
        self.assertNotIn('student_id', json.dumps(snapshot))
        approve = {'action': 'approved', 'expected_version': 1, 'reason': '虚构核对'}
        self.assert_problem(403, 'review_role_required', self.store.decide_fee_review, admin, submitted['id'], approve)
        self.assertEqual('approved', self.store.decide_fee_review(reviewer, submitted['id'], approve)['status'])
        settle = {'action': 'settled', 'expected_version': 2, 'reason': '虚构结算'}
        self.assert_problem(403, 'review_role_required', self.store.decide_fee_review, reviewer, submitted['id'], settle)
        self.assertEqual('settled', self.store.decide_fee_review(ORGANIZATION_ADMIN_TOKEN, submitted['id'], settle)['status'])
        self.assertEqual(snapshot, self.store.fee_reviews(ADMIN_TOKEN)['items'][0]['snapshot'])

    def test_course_teaching_fee_changes_only_apply_to_later_lessons(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE lessons SET ends_at=5500 WHERE id='lesson-a'")
        fee = {'rate_cents': 650, 'expected_version': 0, 'reason': '虚构费率', 'command_ref': 'fee-rate'}
        self.assert_problem(403, 'admin_required', self.store.admin_set_course_teaching_fee, USER_TOKEN, 'course-a', fee)
        saved = self.store.admin_set_course_teaching_fee(ADMIN_TOKEN, 'course-a', fee)
        self.assertEqual(1, saved['version'])
        self.assertTrue(self.store.admin_set_course_teaching_fee(ADMIN_TOKEN, 'course-a', fee)['duplicate'])
        self.assertEqual(650, next(item for item in self.store.admin_courses(ADMIN_TOKEN)['items']
                                   if item['id'] == 'course-a')['teaching_fee_cents'])
        scheduled = self.store.admin_create_lesson(ADMIN_TOKEN, {
            'class_id': 'class-a', 'teacher_id': 'teacher-a', 'starts_at': 6000, 'ends_at': 11400,
            'charge_units': 1, 'reason': '虚构课次', 'command_ref': 'fee-lesson'})
        self.store.clock = lambda: 12000
        self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction('fee-old-attendance'))
        self.store.teacher_correction(USER_TOKEN, scheduled['lesson_id'], 'makeup', correction('fee-new-attendance'))
        self.store.admin_set_course_teaching_fee(ADMIN_TOKEN, 'course-a', dict(
            fee, rate_cents=None, expected_version=1, command_ref='fee-restore'))
        self.store.admin_update_class(ADMIN_TOKEN, 'class-a', {
            'course_id': 'course-b', 'name': '虚构甲班', 'expected_version': 0,
            'reason': '虚构转课', 'command_ref': 'fee-class-change'})
        report = self.store.teaching_fees(USER_TOKEN, 'week')
        self.assertEqual(950, report['total_cents'])
        self.assertEqual([300, 650], [row['rate_cents'] for row in report['items'][0]['lessons']])

    def test_tablet_bootstrap_contains_only_authorized_classes_and_versions(self):
        result = self.store.tablet_bootstrap(DEVICE_TOKEN)
        self.assertEqual(['class-a'], [row['id'] for row in result['classes']])
        self.assertEqual(['lesson-a'], [row['id'] for row in result['lessons']])
        student = result['lessons'][0]['students'][0]
        self.assertEqual(('student-a', 'missing', 0, 10, 1),
                         (student['student_id'], student['status'], student['attendance_revision'],
                          student['balance_units'], student['balance_revision']))
        self.assert_problem(403, 'device_required', self.store.tablet_bootstrap, USER_TOKEN)

    def test_tablet_checkin_commits_attendance_balance_ledger_audit_and_receipt(self):
        result = self.store.tablet_checkin(DEVICE_TOKEN, checkin())
        self.assertEqual((False, 'arrived', 1, 2, 9),
                         (result['duplicate'], result['status'], result['attendance_revision'],
                          result['balance_revision'], result['balance_units']))
        self.assertEqual((9, 2), tuple(self.read("SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(('arrived', 1), tuple(self.read("SELECT status,revision FROM attendance_records WHERE lesson_id='lesson-a'").values()))
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM audit_log')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_duplicate_returns_same_result_without_double_debit_and_changed_body_conflicts(self):
        first = self.store.tablet_checkin(DEVICE_TOKEN, checkin())
        second = self.store.tablet_checkin(DEVICE_TOKEN, checkin())
        self.assertFalse(first['duplicate'])
        self.assertTrue(second['duplicate'])
        self.assertEqual(first['event_id'], second['event_id'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        changed = checkin()
        changed['consumed_units'] = 2
        self.assert_problem(409, 'idempotency_conflict', self.store.tablet_checkin, DEVICE_TOKEN, changed)
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    def test_concurrent_identical_retries_create_one_business_event(self):
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.tablet_checkin(DEVICE_TOKEN, checkin()), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in results))
        self.assertEqual(1, sum(result['duplicate'] for result in results))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_stale_revisions_do_not_leave_events_or_audit(self):
        stale = checkin()
        stale['balance_revision'] = 0
        self.assert_problem(409, 'balance_changed', self.store.tablet_checkin, DEVICE_TOKEN, stale)
        stale = checkin()
        stale['attendance_revision'] = 2
        self.assert_problem(409, 'attendance_changed', self.store.tablet_checkin, DEVICE_TOKEN, stale)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM audit_log')['n'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_device_scope_token_type_and_lesson_day_are_enforced(self):
        outside = checkin()
        outside.update(lesson_id='lesson-b', student_id='student-b')
        self.assert_problem(403, 'checkin_scope', self.store.tablet_checkin, DEVICE_TOKEN, outside)
        self.assert_problem(403, 'device_required', self.store.tablet_checkin, USER_TOKEN, checkin())
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE lessons SET starts_at=100000,ends_at=100100 WHERE id='lesson-a'")
        wrong_day = checkin()
        self.assert_problem(409, 'lesson_day', self.store.tablet_checkin, DEVICE_TOKEN, wrong_day)
        future = checkin()
        future['occurred_at'] = 1121
        self.assert_problem(409, 'device_clock', self.store.tablet_checkin, DEVICE_TOKEN, future)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    def test_tablet_resolution_waits_for_web_makeup_then_is_idempotent_and_non_mutating(self):
        self.assert_problem(409, 'resolution_pending', self.store.tablet_resolve_checkin,
                            DEVICE_TOKEN, checkin())
        corrected = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction())
        first = self.store.tablet_resolve_checkin(DEVICE_TOKEN, checkin())
        self.assertEqual((True, True, False, 'arrived', corrected['event_id'], 1, 2, 9, False),
                         tuple(first[key] for key in ('accepted', 'resolved', 'duplicate', 'status',
                               'event_id', 'attendance_revision', 'balance_revision', 'balance_units',
                               'apply_local_debit')))
        second = self.store.tablet_resolve_checkin(DEVICE_TOKEN, checkin())
        self.assertTrue(second['duplicate'])
        self.assertEqual(first['event_id'], second['event_id'])
        self.assertEqual(('arrived', 1, corrected['event_id']), tuple(self.read(
            "SELECT status,revision,last_event_id FROM attendance_records WHERE lesson_id='lesson-a'").values()))
        self.assertEqual((9, 2), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM audit_log')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM api_commands')['n'])
        changed = checkin()
        changed['consumed_units'] = 2
        self.assert_problem(409, 'idempotency_conflict', self.store.tablet_resolve_checkin,
                            DEVICE_TOKEN, changed)
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_tablet_resolution_archives_web_leave_without_debit(self):
        corrected = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'leave', correction())
        result = self.store.tablet_resolve_checkin(DEVICE_TOKEN, checkin())
        self.assertEqual(('leave', corrected['event_id'], 1, 1, 10),
                         tuple(result[key] for key in ('status', 'event_id', 'attendance_revision',
                               'balance_revision', 'balance_units')))
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='tablet_checkin_resolved'")['n'])

    def test_tablet_resolution_enforces_token_device_scope_and_existing_roster(self):
        self.assert_problem(403, 'device_required', self.store.tablet_resolve_checkin,
                            USER_TOKEN, checkin())
        outside = checkin()
        outside.update(lesson_id='lesson-b', student_id='student-b')
        self.assert_problem(403, 'checkin_scope', self.store.tablet_resolve_checkin,
                            DEVICE_TOKEN, outside)
        self.assert_problem(404, 'lesson_student_missing', self.store.tablet_resolve_checkin,
                            DEVICE_TOKEN, checkin('missing').copy() | {'lesson_id': 'missing'})
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE lessons SET state='cancelled' WHERE id='lesson-a'")
        self.assert_problem(409, 'lesson_unavailable', self.store.teacher_correction,
                            USER_TOKEN, 'lesson-a', 'makeup', correction())
        self.assert_problem(409, 'resolution_pending', self.store.tablet_resolve_checkin,
                            DEVICE_TOKEN, checkin())
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_http_tablet_resolution_enforces_auth_validation_and_never_double_debits(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        path = '/v1/tablet/checkins/resolve'
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        self.assertEqual(401, client.post(path, json=checkin()).status_code)
        self.assertEqual(403, client.post(path, headers=teacher, json=checkin()).status_code)
        extra = checkin() | {'unexpected': True}
        self.assertEqual(422, client.post(path, headers=device, json=extra).status_code)
        pending = client.post(path, headers=device, json=checkin())
        self.assertEqual(409, pending.status_code, pending.text)
        self.assertEqual('resolution_pending', pending.json()['error']['code'])
        # Existing deployments may have recorded a makeup before the web route was retired.
        corrected = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction())
        resolved = client.post(path, headers=device, json=checkin())
        self.assertEqual(200, resolved.status_code, resolved.text)
        self.assertEqual(('arrived', corrected['event_id'], 9),
                         tuple(resolved.json()[key] for key in ('status', 'event_id', 'balance_units')))
        repeated = client.post(path, headers=device, json=checkin())
        self.assertEqual(200, repeated.status_code, repeated.text)
        self.assertTrue(repeated.json()['duplicate'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_teacher_lesson_list_is_date_and_scope_limited(self):
        result = self.store.teacher_lessons(USER_TOKEN, '1970-01-01')
        self.assertEqual('1970-01-01', result['date'])
        self.assertEqual(['lesson-a'], [row['id'] for row in result['items']])
        lesson = result['items'][0]
        self.assertEqual(('虚构甲班', 1, 0, 0, 1),
                         (lesson['class_name'], lesson['expected_count'], lesson['arrived_count'],
                          lesson['leave_count'], lesson['missing_count']))
        self.assertEqual(['lesson-b'], [row['id'] for row in self.store.teacher_lessons(OTHER_USER_TOKEN)['items']])
        self.assertEqual([], self.store.teacher_lessons(USER_TOKEN, '1970-01-02')['items'])
        self.assert_problem(403, 'teacher_required', self.store.teacher_lessons, ADMIN_TOKEN)
        self.assert_problem(403, 'user_required', self.store.teacher_lessons, DEVICE_TOKEN)
        self.assert_problem(422, 'invalid_date', self.store.teacher_lessons, USER_TOKEN, '2026-02-30')

    def test_teacher_weekly_report_is_weighted_scoped_and_excludes_pending(self):
        initial = self.store.teacher_weekly_report(USER_TOKEN)
        self.assertEqual(('1969-12-29', '1970-01-04', 1, 0, 1, 0.0),
                         (initial['week_start'], initial['week_end'], initial['overall']['expected_count'],
                          initial['overall']['arrived_count'], initial['overall']['missing_count'],
                          initial['overall']['rate_percent']))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO teacher_classes VALUES('org-fiction','teacher-a','class-b');
                INSERT INTO lesson_teachers VALUES('org-fiction','lesson-b','teacher-a','虚构教师甲');
                UPDATE attendance_records SET status='arrived' WHERE lesson_id='lesson-a';
                UPDATE attendance_records SET status='leave' WHERE lesson_id='lesson-b';
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                    ('lesson-pending','org-fiction','class-a',500,1100,'scheduled',1),
                    ('lesson-cancelled','org-fiction','class-a',600,700,'cancelled',1);
                INSERT INTO lesson_teachers VALUES
                    ('org-fiction','lesson-pending','teacher-a','虚构教师甲'),
                    ('org-fiction','lesson-cancelled','teacher-a','虚构教师甲');
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-a','lesson-pending','student-a',TRUE,1),
                    ('org-fiction','class-a','lesson-cancelled','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','lesson-pending','student-a','missing',0,NULL,1),
                    ('org-fiction','lesson-cancelled','student-a','missing',0,NULL,1);
            """)
        result = self.store.teacher_weekly_report(USER_TOKEN, '1969-12-29')
        self.assertEqual((2, 1, 1, 0, 2, 1, 50.0),
                         tuple(result['overall'][key] for key in ('expected_count', 'arrived_count', 'leave_count',
                               'missing_count', 'completed_lessons', 'pending_lessons', 'rate_percent')))
        classes = {row['class_id']: row for row in result['classes']}
        self.assertEqual((100.0, 1), (classes['class-a']['rate_percent'], classes['class-a']['pending_lessons']))
        self.assertEqual((0.0, 1), (classes['class-b']['rate_percent'], classes['class-b']['leave_count']))
        other = self.store.teacher_weekly_report(OTHER_USER_TOKEN, '1969-12-29')
        self.assertEqual(['class-b'], [row['class_id'] for row in other['classes']])
        self.assertEqual(1, other['overall']['expected_count'])
        self.assert_problem(403, 'teacher_required', self.store.teacher_weekly_report, ADMIN_TOKEN)
        self.assert_problem(403, 'user_required', self.store.teacher_weekly_report, DEVICE_TOKEN)
        self.assert_problem(422, 'invalid_week', self.store.teacher_weekly_report, USER_TOKEN, '1970-01-04')

    def test_http_teacher_weekly_report_reflects_current_attendance_and_scope(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        other = {'Authorization': 'Bearer ' + OTHER_USER_TOKEN}
        response = client.get('/v1/teacher/reports/weekly?week_start=1969-12-29', headers=teacher)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual((1, 0, 0.0), tuple(response.json()['overall'][key] for key in ('expected_count', 'arrived_count', 'rate_percent')))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE attendance_records SET status='arrived' WHERE lesson_id='lesson-a'")
        updated = client.get('/v1/teacher/reports/weekly', headers=teacher)
        self.assertEqual(100.0, updated.json()['overall']['rate_percent'])
        scoped = client.get('/v1/teacher/reports/weekly', headers=other)
        self.assertEqual(['class-b'], [row['class_id'] for row in scoped.json()['classes']])
        self.assertEqual(403, client.get('/v1/teacher/reports/weekly', headers={'Authorization': 'Bearer ' + ADMIN_TOKEN}).status_code)
        self.assertEqual(422, client.get('/v1/teacher/reports/weekly?week_start=1970-01-01', headers=teacher).status_code)
        self.assertEqual(422, client.get('/v1/teacher/reports/weekly?week_start=bad', headers=teacher).status_code)

    def test_admin_weekly_report_is_school_wide_weighted_and_historical(self):
        initial = self.store.admin_weekly_report(ADMIN_TOKEN)
        self.assertEqual((2, 0, 2, 0.0), tuple(initial['overall'][key] for key in (
            'expected_count', 'arrived_count', 'missing_count', 'rate_percent')))
        # Database collation can order Chinese class names differently by platform.
        self.assertCountEqual(['class-a', 'class-b'], [row['class_id'] for row in initial['classes']])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                UPDATE attendance_records SET status='arrived' WHERE lesson_id='lesson-a';
                UPDATE attendance_records SET status='leave' WHERE lesson_id='lesson-b';
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                    ('lesson-b-extra','org-fiction','class-b',300,400,'scheduled',1),
                    ('lesson-pending','org-fiction','class-a',500,1100,'scheduled',1),
                    ('lesson-cancelled','org-fiction','class-a',600,700,'cancelled',1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-b','lesson-b-extra','student-b',TRUE,1),
                    ('org-fiction','class-a','lesson-pending','student-a',TRUE,1),
                    ('org-fiction','class-a','lesson-cancelled','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','lesson-b-extra','student-b','arrived',0,NULL,1),
                    ('org-fiction','lesson-pending','student-a','missing',0,NULL,1),
                    ('org-fiction','lesson-cancelled','student-a','missing',0,NULL,1);
                INSERT INTO organizations VALUES('org-other','other',1);
                INSERT INTO courses VALUES('course-other','org-other','其他课程','其他内容',10000,TRUE,1);
                INSERT INTO classes VALUES('class-other','org-other','其他机构班','course-other',1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES('lesson-other','org-other','class-other',100,200,'scheduled',1);
            """)
        result = self.store.admin_weekly_report(ADMIN_TOKEN, '1969-12-29')
        self.assertEqual((3, 2, 1, 0, 3, 1, 66.7), tuple(result['overall'][key] for key in (
            'expected_count', 'arrived_count', 'leave_count', 'missing_count',
            'completed_lessons', 'pending_lessons', 'rate_percent')))
        classes = {row['class_id']: row for row in result['classes']}
        self.assertEqual({'class-a', 'class-b'}, set(classes))
        self.assertEqual(100.0, classes['class-a']['rate_percent'])
        self.assertEqual((2, 1, 1, 50.0), tuple(classes['class-b'][key] for key in (
            'expected_count', 'arrived_count', 'leave_count', 'rate_percent')))
        historical = self.store.admin_weekly_report(ADMIN_TOKEN, '1969-12-22')
        self.assertEqual(('1969-12-22', '1969-12-28'), (historical['week_start'], historical['week_end']))
        self.assertIsNone(historical['overall']['rate_percent'])
        self.assertEqual([], historical['classes'])
        self.assert_problem(403, 'admin_required', self.store.admin_weekly_report, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_weekly_report, DEVICE_TOKEN)
        self.assert_problem(422, 'invalid_week', self.store.admin_weekly_report, ADMIN_TOKEN, '1970-01-04')

    def test_http_admin_weekly_report_enforces_scope_and_supports_history(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        response = client.get('/v1/admin/reports/weekly', headers=admin)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual((2, 0, 0.0), tuple(response.json()['overall'][key] for key in (
            'expected_count', 'arrived_count', 'rate_percent')))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE attendance_records SET status='arrived'")
        updated = client.get('/v1/admin/reports/weekly?week_start=1969-12-29', headers=admin)
        self.assertEqual(100.0, updated.json()['overall']['rate_percent'])
        historical = client.get('/v1/admin/reports/weekly?week_start=1969-12-22', headers=admin)
        self.assertEqual(200, historical.status_code, historical.text)
        self.assertIsNone(historical.json()['overall']['rate_percent'])
        self.assertEqual([], historical.json()['classes'])
        self.assertEqual(403, client.get('/v1/admin/reports/weekly', headers=teacher).status_code)
        self.assertEqual(403, client.get('/v1/admin/reports/weekly', headers=device).status_code)
        self.assertEqual(401, client.get('/v1/admin/reports/weekly').status_code)
        self.assertEqual(422, client.get('/v1/admin/reports/weekly?week_start=1970-01-01', headers=admin).status_code)
        self.assertEqual(422, client.get('/v1/admin/reports/weekly?week_start=bad', headers=admin).status_code)
        self.assertEqual(200, client.get('/admin-report.js').status_code)

    def test_admin_monthly_report_uses_business_dates_and_distinct_records(self):
        initial = self.store.admin_monthly_report(ADMIN_TOKEN)
        self.assertEqual((0, 0, 0, 0, 0), tuple(initial['overall'].values()))
        self.assertFalse(initial['final_period'])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO enrollment_records VALUES
                    ('enroll-a','org-fiction','student-a','class-a',100,'enroll-source-a','admin-a',9999),
                    ('enroll-b','org-fiction','student-b','class-b',2678400,'enroll-source-b','admin-a',9999);
                INSERT INTO renewal_records(id,org_id,student_id,course_id,units_added,amount_cents,unit_price_cents,occurred_at,source_ref,actor_id,reason,created_at) VALUES
                    ('renewal-a1','org-fiction','student-a','course-a',20,256000,12800,100,'renewal-source-a1','admin-a','虚构续费一',9999),
                    ('renewal-a2','org-fiction','student-a','course-a',30,384000,12800,200,'renewal-source-a2','admin-a','虚构续费二',9999),
                    ('renewal-b1','org-fiction','student-b','course-b',10,198000,19800,300,'renewal-source-b1','admin-a','虚构续费三',9999),
                    ('renewal-next','org-fiction','student-a','course-a',5,64000,12800,2678400,'renewal-source-next','admin-a','下月续费',9999);
            """)
        result = self.store.admin_monthly_report(ADMIN_TOKEN, '1970-01')
        self.assertEqual(('1970-01-01', '1970-01-31'), (result['month_start'], result['month_end']))
        self.assertEqual((1, 2, 3, 60, 838000), tuple(result['overall'][key] for key in (
            'new_students', 'renewal_students', 'renewal_events', 'renewal_units', 'renewal_amount_cents')))
        self.assertEqual(1, len(result['enrollments']))
        self.assertEqual(3, len(result['renewals']))
        self.assertEqual(['renewal-a1', 'renewal-a2', 'renewal-b1'], [row['id'] for row in result['renewals']])
        self.assertEqual('虚构甲班', result['enrollments'][0]['class_name'])
        self.assertFalse(result['details_truncated'])
        following = self.store.admin_monthly_report(ADMIN_TOKEN, '1970-02')
        self.assertEqual((1, 1, 1, 5, 64000), tuple(following['overall'].values()))
        historical = self.store.admin_monthly_report(ADMIN_TOKEN, '1969-12')
        self.assertEqual((0, 0, 0, 0, 0), tuple(historical['overall'].values()))
        self.assertTrue(historical['final_period'])
        self.assert_problem(403, 'admin_required', self.store.admin_monthly_report, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_monthly_report, DEVICE_TOKEN)
        for invalid in ('1970-13', '1970-1', 'bad'):
            self.assert_problem(422, 'invalid_month', self.store.admin_monthly_report, ADMIN_TOKEN, invalid)

    def test_monthly_detail_pages_and_payment_recovery_are_scoped(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        _, _, campus, other, reviewer = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO students(id,org_id,name,external_ref,active)
                SELECT 'receipt-'||n,'org-fiction','虚构学生'||n,'receipt-ref-'||n,TRUE
                FROM generate_series(1,1002) n;
                INSERT INTO enrollment_records(id,org_id,student_id,class_id,occurred_at,source_ref,actor_id,created_at)
                SELECT 'sale-'||n,'org-fiction','receipt-'||n,CASE WHEN n=1002 THEN 'class-b' ELSE 'class-a' END,
                    n,'ticket-'||n,'admin-a',1 FROM generate_series(1,1002) n;
                INSERT INTO enrollment_payments(enrollment_id,org_id,amount_cents,note,recorded_by,recorded_at)
                SELECT 'sale-'||n,'org-fiction',0,'虚构赠课','admin-a',1 FROM generate_series(1,1000) n""")
        client = TestClient(create_app(self.conninfo, lambda: self.store.clock(), allow_test_client=True))
        def headers(token):
            return {'Authorization': 'Bearer ' + token}
        def page(token=campus, **filters):
            return client.post('/v1/admin/reports/monthly/details',headers=headers(token),
                               json=dict(month='1970-01',kind='enrollment',**filters))
        monthly = client.get('/v1/admin/reports/monthly?month=1970-01&compact=true',headers=headers(campus)).json()
        self.assertEqual(20,len(monthly['enrollments']))
        self.assertEqual(1,monthly['receipts']['unrecorded_enrollment_amounts'])
        self.assertEqual(1001,page().json()['total'])
        self.assertEqual('sale-1001',page(page=51).json()['items'][0]['id'])
        self.assertEqual(1,page(query='TICKET-1001',missing=True).json()['total'])
        self.assertEqual('sale-1001',page(order='date').json()['items'][0]['id'])
        self.assertEqual(1,page(page=52).json()['page'])
        self.assertEqual(0,page(query='%').json()['total'])
        self.assertEqual(0,page(other,query='ticket-1001').json()['total'])
        self.assertEqual(403,page(USER_TOKEN).status_code)
        self.assertEqual(422,page(page=0).status_code)
        url='/v1/workbench/enrollment/sale-1001/payment'
        payment=dict(command_ref='fill-1001',amount_cents=12345,note='凭证核实',paid_on='1970-01-01')
        def check(token=campus):
            return client.post(url+'/check',headers=headers(token),json=payment)
        self.assertFalse(check().json()['found'])
        self.assertEqual(1,page(missing=True).json()['total'])
        self.assertFalse(client.put(url,headers=headers(campus),json=payment).json()['duplicate'])
        self.assertEqual('ticket-1001',check().json()['receipt']['source_ref'])
        self.assertTrue(client.put(url,headers=headers(campus),json=payment).json()['duplicate'])
        self.assertEqual(409,client.put(url,headers=headers(campus),json=dict(payment,amount_cents=999)).status_code)
        self.assertEqual(404,check(other).status_code)
        self.assertFalse(check(reviewer).json()['found'])
        self.assertEqual(0,page(missing=True).json()['total'])
        self.assertEqual(12345,page(order='amount').json()['items'][0]['amount_cents'])
        self.assertEqual(1,self.read("SELECT count(*) AS n FROM audit_log WHERE action='enrollment_payment_added'")['n'])
        self.store.admin_renewal(campus, self.renewal_data())
        details = self.store.admin_monthly_details(campus, '1970-01', 'renewal', query='renewal-source', order='date')
        self.assertEqual((1,256000),(details['total'], details['items'][0]['amount_cents']))
        self.assertEqual(0,self.store.admin_monthly_details(other, '1970-01', 'renewal')['total'])
        self.assert_problem(422, 'invalid_detail_filter', self.store.admin_monthly_details,
                            campus, '1970-01', 'renewal', 1, '', '', True)

    def test_http_admin_monthly_report_enforces_scope_and_month_validation(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        response = client.get('/v1/admin/reports/monthly', headers=admin)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual((0, 0, 0, 0, 0), tuple(response.json()['overall'].values()))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO enrollment_records VALUES('enroll-http','org-fiction','student-a','class-a',100,'enroll-http-source','admin-a',9999);
                INSERT INTO renewal_records(id,org_id,student_id,course_id,units_added,amount_cents,unit_price_cents,occurred_at,source_ref,actor_id,reason,created_at)
                    VALUES('renewal-http','org-fiction','student-a','course-a',25,320000,12800,100,'renewal-http-source','admin-a','虚构续费',9999);
            """)
        updated = client.get('/v1/admin/reports/monthly?month=1970-01', headers=admin)
        self.assertEqual((1, 1, 1, 25, 320000), tuple(updated.json()['overall'].values()))
        self.assertEqual('虚构学生甲', updated.json()['renewals'][0]['student_name'])
        self.assertEqual(403, client.get('/v1/admin/reports/monthly', headers=teacher).status_code)
        self.assertEqual(403, client.get('/v1/admin/reports/monthly', headers=device).status_code)
        self.assertEqual(401, client.get('/v1/admin/reports/monthly').status_code)
        for invalid in ('1970-13', '1970-1', 'bad'):
            self.assertEqual(422, client.get('/v1/admin/reports/monthly?month=' + invalid, headers=admin).status_code)
        self.assertEqual(200, client.get('/admin-monthly.js').status_code)

    @staticmethod
    def report_data(command='report-command', kind='weekly', period='1969-12-29'):
        return {'kind': kind, 'period_start': period, 'command_ref': command}

    def test_report_snapshots_keep_history_and_manual_duplicates(self):
        data = self.report_data()
        first = self.store.admin_generate_report(ADMIN_TOKEN, data)
        self.assertEqual((1, 'complete', False, False),
                         (first['run']['version'], first['run']['status'],
                          first['run']['final_period'], first['duplicate']))
        self.assertEqual(0, first['payload']['overall']['arrived_count'])
        duplicate = self.store.admin_generate_report(ADMIN_TOKEN, data)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(first['run']['id'], duplicate['run']['id'])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE attendance_records SET status='arrived' WHERE lesson_id='lesson-a'")
        old = self.store.admin_report_run(ADMIN_TOKEN, first['run']['id'])
        self.assertEqual(0, old['payload']['overall']['arrived_count'])
        second = self.store.admin_generate_report(ADMIN_TOKEN, self.report_data('report-command-2'))
        self.assertEqual((2, 1, 50.0), (second['run']['version'],
                         second['payload']['overall']['arrived_count'], second['payload']['overall']['rate_percent']))
        versions = self.store.admin_report_runs(ADMIN_TOKEN, 'weekly', '1969-12-29')['items']
        self.assertEqual([2, 1], [row['version'] for row in versions])
        self.assertEqual(0, self.store.admin_report_run(ADMIN_TOKEN, first['run']['id'])['payload']['overall']['arrived_count'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_report_generation_succeeded'")['n'])
        self.assert_problem(403, 'admin_required', self.store.admin_report_runs, USER_TOKEN, 'weekly', '1969-12-29')
        self.assert_problem(403, 'admin_required', self.store.admin_report_run, DEVICE_TOKEN, first['run']['id'])
        self.assert_problem(404, 'report_missing', self.store.admin_report_run, ADMIN_TOKEN, 'missing-report')
        self.assert_problem(422, 'report_period_future', self.store.admin_generate_report,
                            ADMIN_TOKEN, self.report_data('future-report', period='1970-01-05'))
        self.assert_problem(422, 'invalid_week', self.store.admin_generate_report,
                            ADMIN_TOKEN, self.report_data('bad-week', period='1970-01-01'))

    def test_monthly_snapshot_does_not_change_when_later_renewal_arrives(self):
        first = self.store.admin_generate_report(ADMIN_TOKEN,
            self.report_data('monthly-report-1', 'monthly', '1970-01'))
        self.assertEqual((1, 0, False), (first['run']['version'],
                         first['payload']['overall']['renewal_events'], first['run']['final_period']))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""INSERT INTO renewal_records
                (id,org_id,student_id,course_id,units_added,amount_cents,unit_price_cents,occurred_at,
                 source_ref,actor_id,reason,created_at) VALUES
                ('renewal-snapshot','org-fiction','student-a','course-a',8,102400,12800,100,
                 'renewal-snapshot-source','admin-a','虚构快照续费',1000)""")
        second = self.store.admin_generate_report(ADMIN_TOKEN,
            self.report_data('monthly-report-2', 'monthly', '1970-01'))
        self.assertEqual((2, 1, 102400), (second['run']['version'],
                         second['payload']['overall']['renewal_events'],
                         second['payload']['overall']['renewal_amount_cents']))
        old = self.store.admin_report_run(ADMIN_TOKEN, first['run']['id'])
        self.assertEqual((0, []), (old['payload']['overall']['renewal_events'], old['payload']['renewals']))

    def test_failed_report_is_persisted_and_retry_creates_a_new_version(self):
        data = self.report_data('report-failure')
        with patch.object(self.store, '_report_payload', side_effect=RuntimeError('secret-dsn-and-sql')):
            failed = self.store.admin_generate_report(ADMIN_TOKEN, data)
            duplicate = self.store.admin_generate_report(ADMIN_TOKEN, data)
        self.assertEqual(('failed', 'report_generation_failed', True),
                         (failed['run']['status'], failed['run']['error'], failed['retryable']))
        self.assertIsNone(failed['payload'])
        self.assertNotIn('secret', json.dumps(failed))
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(failed['run']['id'], duplicate['run']['id'])
        retried = self.store.admin_retry_report(ADMIN_TOKEN, failed['run']['id'], {'command_ref': 'report-retry'})
        self.assertEqual((2, 'complete', False), (retried['run']['version'],
                         retried['run']['status'], retried['retryable']))
        old = self.store.admin_report_run(ADMIN_TOKEN, failed['run']['id'])
        self.assertEqual(('failed', 'report_generation_failed', None),
                         (old['run']['status'], old['run']['error'], old['payload']))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_report_generation_failed'")['n'])
        self.assert_problem(409, 'report_retry_conflict', self.store.admin_retry_report,
                            ADMIN_TOKEN, retried['run']['id'], {'command_ref': 'retry-complete'})
        self.assert_problem(404, 'report_missing', self.store.admin_retry_report,
                            ADMIN_TOKEN, 'missing-report', {'command_ref': 'retry-missing'})

    def test_report_worker_only_generates_completed_periods_and_is_repeatable(self):
        from management.runtime_reports import due_periods, run_due_reports
        self.assertEqual((('weekly', '1969-12-22'), ('monthly', '1969-12')), due_periods(1000))
        first = run_due_reports(self.store)
        self.assertEqual((2, 0, 0), (first['generated'], first['failed'], first['skipped']))
        self.assertEqual({('weekly', '1969-12-22'), ('monthly', '1969-12')},
                         {(row['kind'], row['period_start']) for row in first['results']})
        second = run_due_reports(self.store)
        self.assertEqual((0, 0, 2), (second['generated'], second['failed'], second['skipped']))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM report_runs')['n'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM report_runs WHERE period_start IN ('1969-12-29','1970-01')")['n'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM audit_log WHERE action='report_generation_succeeded'")['n'])
        self.assertTrue(all(row['requested_by'] is None for row in
                            self.store.admin_report_runs(ADMIN_TOKEN, 'weekly', '1969-12-22')['items']))

    def test_report_worker_retries_latest_failure_without_overwriting_it(self):
        from management.runtime_reports import run_due_reports
        with patch.object(self.store, '_report_payload', side_effect=RuntimeError('fictional failure')):
            failed = run_due_reports(self.store)
        self.assertEqual((0, 2, 0), (failed['generated'], failed['failed'], failed['skipped']))
        succeeded = run_due_reports(self.store)
        self.assertEqual((2, 0, 0), (succeeded['generated'], succeeded['failed'], succeeded['skipped']))
        self.assertEqual({2}, {row['version'] for row in succeeded['results']})
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM report_runs WHERE status='failed'")['n'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM report_runs WHERE status='complete'")['n'])

    def test_report_generation_concurrent_commands_and_idempotent_retry(self):
        data = self.report_data('concurrent-same')
        with ThreadPoolExecutor(max_workers=2) as pool:
            same = list(pool.map(lambda _: self.store.admin_generate_report(ADMIN_TOKEN, data), range(2)))
        self.assertEqual(1, len({row['run']['id'] for row in same}))
        self.assertEqual({False, True}, {row['duplicate'] for row in same})
        with ThreadPoolExecutor(max_workers=2) as pool:
            commands = [self.report_data('concurrent-a'), self.report_data('concurrent-b')]
            distinct = list(pool.map(lambda item: self.store.admin_generate_report(ADMIN_TOKEN, item), commands))
        self.assertEqual({2, 3}, {row['run']['version'] for row in distinct})
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM report_runs')['n'])

    def test_http_report_snapshot_routes_enforce_validation_scope_and_receipts(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        created = client.post('/v1/admin/report-runs', json=self.report_data(), headers=admin)
        self.assertEqual(201, created.status_code, created.text)
        run_id = created.json()['run']['id']
        duplicate = client.post('/v1/admin/report-runs', json=self.report_data(), headers=admin)
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertEqual(run_id, duplicate.json()['run']['id'])
        listed = client.get('/v1/admin/report-runs?kind=weekly&period_start=1969-12-29', headers=admin)
        self.assertEqual(200, listed.status_code, listed.text)
        self.assertEqual([run_id], [row['id'] for row in listed.json()['items']])
        detail = client.get('/v1/admin/report-runs/' + run_id, headers=admin)
        self.assertEqual(200, detail.status_code, detail.text)
        self.assertEqual('complete', detail.json()['run']['status'])
        self.assertEqual(403, client.post('/v1/admin/report-runs', json=self.report_data('teacher-report'), headers=teacher).status_code)
        self.assertEqual(403, client.get('/v1/admin/report-runs/' + run_id, headers=teacher).status_code)
        self.assertEqual(404, client.get('/v1/admin/report-runs/missing-report', headers=admin).status_code)
        self.assertEqual(409, client.post('/v1/admin/report-runs/' + run_id + '/retry',
                                         json={'command_ref': 'http-retry-complete'}, headers=admin).status_code)
        self.assertEqual(422, client.post('/v1/admin/report-runs',
            json=self.report_data('http-bad-kind', 'daily', '1970-01'), headers=admin).status_code)
        self.assertEqual(422, client.post('/v1/admin/report-runs',
            json=self.report_data('http-bad-week', period='1970-01-01'), headers=admin).status_code)
        other_token = 'wxu_' + 'o' * 43
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""INSERT INTO organizations VALUES('org-other','other',1);
                INSERT INTO users VALUES('admin-other','org-other','fiction-admin-other','虚构其他管理员',TRUE,1,FALSE);
                INSERT INTO roles VALUES('org-other','admin-other','admin');""")
            connection.execute("INSERT INTO auth_sessions VALUES('session-other','org-other','admin-other',%s,1,100000,NULL)",
                               (token_digest(other_token),))
        other = {'Authorization': 'Bearer ' + other_token}
        self.assertEqual(404, client.get('/v1/admin/report-runs/' + run_id, headers=other).status_code)
        self.assertEqual([], client.get('/v1/admin/report-runs?kind=weekly&period_start=1969-12-29',
                                       headers=other).json()['items'])

    @staticmethod
    def enrollment_data(command='enrollment-command', source='enrollment-source', **changes):
        data = dict(class_id='class-a', name='虚构新生', external_ref='fiction-new',
                    opening_units=12, occurred_at=100, source_ref=source,
                    reason='虚构新生入班', command_ref=command, grade='五年级', contact='010-00000000')
        data.update(changes)
        return data

    def enrollment_fixture(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO campuses VALUES('enrollment-campus','org-fiction','虚构纳新校区');
                UPDATE classes SET campus_id='enrollment-campus' WHERE id='class-a';
                INSERT INTO teacher_campuses VALUES('org-fiction','teacher-a','enrollment-campus');
                INSERT INTO users VALUES('enrollment-admin','org-fiction','enrollment-admin','虚构校区管理员',TRUE,1,FALSE);
                INSERT INTO organization_staff_access VALUES('org-fiction','enrollment-admin','campus_admin','enrollment-campus');
            """)
            db.execute("""INSERT INTO auth_sessions VALUES
                ('enrollment-session','org-fiction','enrollment-admin',%s,1,100000,NULL)""",
                (token_digest(ENROLLMENT_TOKEN),))
        return self.enrollment_data(recommended_teacher_id='teacher-a', trial_teacher_id='teacher-a')

    def test_entry_preview_and_receipt_use_same_rosters_and_scope(self):
        data = self.enrollment_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO class_schedule_templates VALUES
                ('weekly','org-fiction','class-a',6,1,'2026-11-07','14:00','15:30',90,0,'2026-11-07','teacher-a');
                UPDATE class_schedule_templates SET automatic_charge_units=1 WHERE id='weekly';
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at,schedule_id) VALUES
                ('underway','org-fiction','class-a',900,1100,'scheduled',1,'weekly'),
                ('manual','org-fiction','class-a',1200,1300,'scheduled',1,NULL),
                ('auto','org-fiction','class-a',1500,1600,'scheduled',1,'weekly'),
                ('unpriced','org-fiction','class-a',1700,1800,'scheduled',1,'weekly'),
                ('inactive','org-fiction','class-a',1900,2000,'cancelled',1,'weekly');
                INSERT INTO lesson_charge_rules VALUES ('org-fiction','auto',1,1,1);
                INSERT INTO lesson_teachers VALUES ('org-fiction','auto','teacher-a','虚构教师甲')""")
        preview = self.store.enrollment_preview(ENROLLMENT_TOKEN,'class-a')
        self.assertEqual(['started','manual',None,'no_charge_rule','cancelled'],
                         [r['reason'] for r in preview['lesson_details']])
        self.assertEqual('虚构教师甲',preview['lesson_details'][2]['teacher_names'])
        self.assert_problem(404, 'class_missing', self.store.enrollment_preview, ENROLLMENT_TOKEN, 'class-b')
        self.assert_problem(403, 'campus_admin_required', self.store.enrollment_preview, USER_TOKEN, 'class-a')
        self.assertEqual(0,self.read('SELECT count(*) AS n FROM enrollment_records')['n'])
        result = self.store.admin_create_student(ENROLLMENT_TOKEN,data)
        self.assertEqual(preview['lesson_details'],result['lesson_details'])
        self.assertEqual(1,result['lesson_count'])
        self.assertEqual(['auto'],self.read('SELECT array_agg(lesson_id) AS ids FROM attendance_records WHERE student_id=%s',
                                           (result['student_id'],))['ids'])
        self.assertTrue(self.store.admin_create_student(ENROLLMENT_TOKEN,data)['duplicate'])

    def test_admin_enrollment_commits_student_opening_ledger_and_monthly_record(self):
        result = self.store.admin_create_student(ENROLLMENT_TOKEN, self.enrollment_fixture())
        self.assertEqual((False, 12, 12, 1, '虚构甲班', False),
                         tuple(result[key] for key in ('duplicate', 'opening_units', 'balance_units',
                               'balance_revision', 'class_name', 'lesson_rosters_changed')))
        student = self.read("SELECT name,external_ref,active FROM students WHERE id=%s", (result['student_id'],))
        self.assertEqual(('虚构新生', 'fiction-new', True), tuple(student.values()))
        self.assertEqual('class-a', self.read("SELECT class_id FROM student_class_enrollments WHERE student_id=%s AND left_at IS NULL",
                                             (result['student_id'],))['class_id'])
        self.assertEqual((12, 1), tuple(self.read("SELECT units,revision FROM student_balances WHERE student_id=%s",
                                                  (result['student_id'],)).values()))
        self.assertEqual((12, 'manual_review', 'enrollment-source'), tuple(self.read(
            "SELECT units,source,review_ref FROM opening_balances WHERE student_id=%s",
            (result['student_id'],)).values()))
        ledger = self.read("SELECT kind,previous_units,units_delta,units,revision,actor_type,actor_id FROM balance_ledger WHERE id=%s",
                           (result['ledger_id'],))
        self.assertEqual(('opening', 0, 12, 12, 1, 'user', 'enrollment-admin'), tuple(ledger.values()))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM enrollment_records WHERE student_id=%s",
                                      (result['student_id'],))['n'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM lesson_students WHERE student_id=%s",
                                      (result['student_id'],))['n'])
        report = self.store.admin_monthly_report(ADMIN_TOKEN, '1970-01')
        self.assertEqual((1, 0, 0, 0, 0), tuple(report['overall'].values()))
        self.assertEqual('虚构新生', report['enrollments'][0]['student_name'])

    def test_admin_enrollment_concurrent_retry_and_unique_conflicts(self):
        data = self.enrollment_fixture()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.admin_create_student(ENROLLMENT_TOKEN, data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in results))
        self.assertEqual(1, sum(result['duplicate'] for result in results))
        self.assertEqual(results[0]['student_id'], results[1]['student_id'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM students')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM enrollment_records')['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, opening_units=13))
        self.assert_problem(409, 'external_ref_conflict', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, command_ref='other-command', source_ref='other-source'))
        self.assert_problem(409, 'source_ref_conflict', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, command_ref='third-command', external_ref='fiction-third'))
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM students')['n'])

    def test_admin_enrollment_scope_validation_and_rollback(self):
        data = self.enrollment_fixture()
        self.assert_problem(403, 'campus_admin_required', self.store.admin_create_student,
                            USER_TOKEN, self.enrollment_data())
        self.assert_problem(403, 'campus_admin_required', self.store.admin_create_student, ADMIN_TOKEN, data)
        self.assert_problem(403, 'campus_admin_required', self.store.admin_create_student, DEVICE_TOKEN, data)
        self.assert_problem(404, 'class_missing', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, class_id='missing'))
        self.assert_problem(422, 'invalid_student', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, name='   '))
        self.assert_problem(422, 'invalid_source_ref', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, source_ref='   '))
        self.assert_problem(409, 'enrollment_clock', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, occurred_at=1121))
        self.assert_problem(409, 'external_ref_conflict', self.store.admin_create_student,
                            ENROLLMENT_TOKEN, dict(data, external_ref='fiction-a'))
        with patch.object(self.store, '_audit', side_effect=RuntimeError('deliberate')):
            with self.assertRaisesRegex(RuntimeError, 'deliberate'):
                self.store.admin_create_student(ENROLLMENT_TOKEN, data)
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM students')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM student_balances')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM enrollment_records')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_http_admin_enrollment_enforces_scope_validation_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        data = dict(self.enrollment_fixture(),amount_cents=300000)
        admin = {'Authorization': 'Bearer ' + ENROLLMENT_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        created = client.post('/v1/admin/students', headers=admin, json=data)
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(('虚构新生', 12, 1), tuple(created.json()[key] for key in (
            'name', 'balance_units', 'balance_revision')))
        duplicate = client.post('/v1/admin/students', headers=admin, json=data)
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(created.json()['student_id'], duplicate.json()['student_id'])
        self.assertEqual(403, client.post('/v1/admin/students', headers=teacher,
                                         json=self.enrollment_data(amount_cents=100,command='denied-teacher')).status_code)
        self.assertEqual(403, client.post('/v1/admin/students', headers=device,
                                         json=self.enrollment_data(amount_cents=100,command='denied-device')).status_code)
        self.assertEqual(401, client.post('/v1/admin/students', json=self.enrollment_data(amount_cents=100)).status_code)
        self.assertEqual(422, client.post('/v1/admin/students', headers=admin,
                                         json=self.enrollment_data(command='negative', opening_units=-1_000_001)).status_code)
        self.assertEqual(422, client.post('/v1/admin/students', headers=admin,
                                         json=self.enrollment_data(command='extra', unexpected=True)).status_code)
        self.assertEqual(404, client.post('/v1/admin/students', headers=admin,
                                         json=dict(data, command_ref='missing-class', class_id='missing')).status_code)
        self.assertEqual(409, client.post('/v1/admin/students', headers=admin,
                                         json=dict(data, command_ref='same-external', source_ref='new-source')).status_code)
        self.assertEqual(200, client.get('/admin-enrollment.js').status_code)
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM students')['n'])

    def test_reviewer_registration_requires_campus_and_preserves_actor_and_scope(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        north, south, campus_admin, _, reviewer = self.permission_fixture()
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        reviewer_headers = {'Authorization':'Bearer ' + reviewer}
        admin_headers = {'Authorization':'Bearer ' + campus_admin}
        reviewer_id = self.read("SELECT id FROM users WHERE login='fee-reviewer'")['id']
        path = '/v1/workbench/registration-options?kind=renewal'
        self.assertEqual(403, client.get(path, headers=admin_headers).status_code)
        self.assertEqual(403, client.get('/v1/admin/students', headers=reviewer_headers).status_code)
        self.assertEqual({north,south}, {item['id'] for item in client.get(path, headers=reviewer_headers).json()['campuses']})
        options = client.get(path+'&campus_id='+north, headers=reviewer_headers)
        self.assertEqual(200, options.status_code, options.text)
        self.assertEqual(['class-a'], [item['id'] for item in options.json()['classes']])
        self.assertEqual(['student-a'], [item['id'] for item in options.json()['students']])
        self.assertEqual(['teacher-a'], [item['id'] for item in options.json()['teachers']])
        enrollment = self.enrollment_data(recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a',amount_cents=300000)
        self.assertEqual(422, client.post('/v1/admin/students',headers=reviewer_headers,json=enrollment).status_code)
        wrong = client.post('/v1/admin/students',headers=reviewer_headers,json=dict(enrollment,campus_id=south))
        self.assertEqual(404, wrong.status_code, wrong.text)
        created = client.post('/v1/admin/students',headers=reviewer_headers,json=dict(enrollment,campus_id=north))
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(reviewer_id, self.read('SELECT actor_id FROM enrollment_records WHERE id=%s',
                                               (created.json()['enrollment_id'],))['actor_id'])
        self.assert_problem(403,'independent_review',self.store.decide_enrollment_bonus,reviewer,
                            created.json()['enrollment_id'],dict(action='excluded',note='self'))
        data = self.renewal_data(student_id=created.json()['student_id'])
        self.assertEqual(422, client.post('/v1/admin/renewals',headers=reviewer_headers,json=data).status_code)
        self.assertEqual(404, client.post('/v1/admin/renewals',headers=reviewer_headers,
                                          json=dict(data,campus_id=south)).status_code)
        renewed = client.post('/v1/admin/renewals',headers=reviewer_headers,json=dict(data,campus_id=north))
        self.assertEqual(201, renewed.status_code, renewed.text)
        self.assertEqual(32, renewed.json()['balance_units'])
        self.assertEqual((reviewer_id,north), tuple(self.read('SELECT actor_id,campus_id FROM renewal_records WHERE id=%s',
                                                              (renewed.json()['renewal_id'],)).values()))
        retry = client.post('/v1/admin/renewals',headers=reviewer_headers,json=dict(data,campus_id=north))
        self.assertEqual(200, retry.status_code, retry.text)
        self.assertTrue(retry.json()['duplicate'])

    def test_admin_future_roster_preview_and_sync_preserve_charge_rules_and_history(self):
        created = self.store.admin_create_student(ENROLLMENT_TOKEN, self.enrollment_fixture())
        student_id = created['student_id']
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO students(id,org_id,name,external_ref,active)
                    VALUES('student-aux','org-fiction','虚构辅助学生','fiction-aux',TRUE);
                INSERT INTO student_class_enrollments VALUES
                    ('enrollment-aux','org-fiction','student-aux','class-a',0,NULL,0);
                INSERT INTO opening_balances VALUES
                    ('org-fiction','student-aux',10,'manual_review','fiction-aux-review');
                INSERT INTO student_balances VALUES('org-fiction','student-aux',10,1,1);
                INSERT INTO balance_ledger VALUES
                    ('ledger-aux','org-fiction','student-aux','opening','opening-aux',0,10,10,0,1,'system',NULL,'虚构期初',1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                    ('roster-ready','org-fiction','class-a',1100,1200,'scheduled',1),
                    ('roster-empty','org-fiction','class-a',1200,1300,'scheduled',1),
                    ('roster-mixed','org-fiction','class-a',1300,1400,'scheduled',1),
                    ('roster-present','org-fiction','class-a',1400,1500,'scheduled',1),
                    ('roster-started','org-fiction','class-a',1000,1100,'scheduled',1),
                    ('roster-cancelled','org-fiction','class-a',1500,1600,'cancelled',1),
                    ('roster-other-class','org-fiction','class-b',1100,1200,'scheduled',1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-a','roster-ready','student-a',TRUE,2),
                    ('org-fiction','class-a','roster-mixed','student-a',TRUE,1),
                    ('org-fiction','class-a','roster-mixed','student-aux',TRUE,2),
                    ('org-fiction','class-a','roster-present','student-a',TRUE,3),
                    ('org-fiction','class-b','roster-other-class','student-b',TRUE,1);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','roster-ready','student-a','missing',0,NULL,1),
                    ('org-fiction','roster-mixed','student-a','missing',0,NULL,1),
                    ('org-fiction','roster-mixed','student-aux','missing',0,NULL,1),
                    ('org-fiction','roster-present','student-a','missing',0,NULL,1),
                    ('org-fiction','roster-other-class','student-b','missing',0,NULL,1);
            """)
            connection.execute("""INSERT INTO lesson_students VALUES
                ('org-fiction','class-a','roster-present',%s,TRUE,3)""", (student_id,))
            connection.execute("""INSERT INTO attendance_records VALUES
                ('org-fiction','roster-present',%s,'missing',0,NULL,1)""", (student_id,))
        preview = self.store.admin_future_lessons(ADMIN_TOKEN, student_id)
        self.assertEqual(['roster-ready'], [row['lesson_id'] for row in preview['ready_lessons']])
        self.assertEqual(2, preview['ready_lessons'][0]['charge_units'])
        self.assertEqual(['roster-empty', 'roster-mixed'],
                         [row['lesson_id'] for row in preview['skipped_lessons']])
        self.assertEqual(['no_charge_rule', 'mixed_charge_rule'],
                         [row['reason'] for row in preview['skipped_lessons']])
        self.assertEqual([1, 2], preview['skipped_lessons'][1]['observed_charge_units'])
        self.assertEqual(['roster-present'],
                         [row['lesson_id'] for row in preview['already_present_lessons']])
        categorized = {row['lesson_id'] for key in
                       ('ready_lessons', 'skipped_lessons', 'already_present_lessons')
                       for row in preview[key]}
        self.assertFalse({'roster-started', 'roster-cancelled', 'roster-other-class'} & categorized)
        result = self.store.admin_sync_future_lessons(
            ADMIN_TOKEN, student_id, {'command_ref': 'roster-sync-command'})
        self.assertEqual((False, 1, 2, 1, True, False, False, True),
                         tuple(result[key] for key in ('duplicate', 'synced_count', 'skipped_count',
                               'already_present_count', 'lesson_rosters_changed', 'balance_changed',
                               'history_changed', 'audited')))
        roster = self.read('''SELECT class_id,expected,charge_units FROM lesson_students
            WHERE lesson_id='roster-ready' AND student_id=%s''', (student_id,))
        self.assertEqual(('class-a', True, 2), tuple(roster.values()))
        attendance = self.read('''SELECT status,revision,last_event_id,updated_at FROM attendance_records
            WHERE lesson_id='roster-ready' AND student_id=%s''', (student_id,))
        self.assertEqual(('missing', 0, None, 1000), tuple(attendance.values()))
        self.assertEqual(3, self.read("SELECT charge_units FROM lesson_students WHERE lesson_id='roster-present' AND student_id=%s",
                                      (student_id,))['charge_units'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM lesson_students WHERE student_id=%s AND lesson_id IN ('roster-empty','roster-mixed')",
                                      (student_id,))['n'])
        self.assertEqual((12, 1), tuple(self.read(
            'SELECT units,revision FROM student_balances WHERE student_id=%s', (student_id,)).values()))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM balance_ledger WHERE student_id=%s',
                                      (student_id,))['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_student_future_rosters_synced'")['n'])
        report = self.store.admin_monthly_report(ADMIN_TOKEN, '1970-01')
        self.assertEqual((1, 0, 0, 0, 0), tuple(report['overall'].values()))

    def test_admin_future_roster_concurrent_retry_never_duplicates_membership(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO students(id,org_id,name,external_ref,active)
                    VALUES('student-aux','org-fiction','虚构辅助学生','fiction-aux',TRUE);
                INSERT INTO student_class_enrollments VALUES
                    ('enrollment-aux','org-fiction','student-aux','class-a',0,NULL,0);
                INSERT INTO student_balances VALUES('org-fiction','student-aux',10,1,1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES('roster-future','org-fiction','class-a',1100,1200,'scheduled',1);
                INSERT INTO lesson_students VALUES('org-fiction','class-a','roster-future','student-aux',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','roster-future','student-aux','missing',0,NULL,1);
            """)
        data = {'command_ref': 'roster-concurrent-command'}
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.admin_sync_future_lessons(
                ADMIN_TOKEN, 'student-a', data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in results))
        self.assertEqual(1, sum(result['duplicate'] for result in results))
        self.assertEqual({1}, {result['synced_count'] for result in results})
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM lesson_students WHERE lesson_id='roster-future'")['n'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM attendance_records WHERE lesson_id='roster-future'")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM api_commands")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_student_future_rosters_synced'")['n'])
        again = self.store.admin_sync_future_lessons(
            ADMIN_TOKEN, 'student-a', {'command_ref': 'roster-new-check-command'})
        self.assertEqual((0, 1, False), (again['synced_count'], again['already_present_count'],
                                        again['lesson_rosters_changed']))
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM lesson_students WHERE lesson_id='roster-future'")['n'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_student_future_rosters_synced'")['n'])
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM attendance_events")['n'])

    def test_admin_future_roster_scope_missing_and_inactive_student(self):
        data = {'command_ref': 'roster-scope-command'}
        for function in (self.store.admin_future_lessons, self.store.admin_sync_future_lessons):
            args = ('student-a',) if function == self.store.admin_future_lessons else ('student-a', data)
            self.assert_problem(403, 'admin_required', function, USER_TOKEN, *args)
            self.assert_problem(403, 'admin_required', function, DEVICE_TOKEN, *args)
            missing_args = ('missing',) if function == self.store.admin_future_lessons else ('missing', data)
            self.assert_problem(404, 'student_missing', function, ADMIN_TOKEN, *missing_args)
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE students SET active=FALSE WHERE id='student-a'")
        self.assert_problem(409, 'student_inactive', self.store.admin_future_lessons,
                            ADMIN_TOKEN, 'student-a')
        self.assert_problem(409, 'student_inactive', self.store.admin_sync_future_lessons,
                            ADMIN_TOKEN, 'student-a', data)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM api_commands')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM audit_log')['n'])

    def test_http_admin_future_roster_enforces_validation_scope_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO students(id,org_id,name,external_ref,active)
                    VALUES('student-aux','org-fiction','虚构辅助学生','fiction-aux',TRUE);
                INSERT INTO student_class_enrollments VALUES
                    ('enrollment-aux','org-fiction','student-aux','class-a',0,NULL,0);
                INSERT INTO student_balances VALUES('org-fiction','student-aux',10,1,1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES('roster-http','org-fiction','class-a',1100,1200,'scheduled',1);
                INSERT INTO lesson_students VALUES('org-fiction','class-a','roster-http','student-aux',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','roster-http','student-aux','missing',0,NULL,1);
            """)
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        path = '/v1/admin/students/student-a/future-lessons'
        preview = client.get(path, headers=admin)
        self.assertEqual(200, preview.status_code, preview.text)
        self.assertEqual(['roster-http'], [row['lesson_id'] for row in preview.json()['ready_lessons']])
        self.assertEqual(403, client.get(path, headers=teacher).status_code)
        self.assertEqual(403, client.get(path, headers=device).status_code)
        self.assertEqual(401, client.get(path).status_code)
        created = client.post(path, headers=admin, json={'command_ref': 'roster-http-command'})
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(1, created.json()['synced_count'])
        duplicate = client.post(path, headers=admin, json={'command_ref': 'roster-http-command'})
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(1, duplicate.json()['synced_count'])
        self.assertEqual(422, client.post(path, headers=admin, json={
            'command_ref': 'roster-http-extra', 'unexpected': True}).status_code)
        self.assertEqual(403, client.post(path, headers=teacher,
                                         json={'command_ref': 'roster-http-teacher'}).status_code)
        self.assertEqual(403, client.post(path, headers=device,
                                         json={'command_ref': 'roster-http-device'}).status_code)
        self.assertEqual(404, client.post('/v1/admin/students/missing/future-lessons', headers=admin,
                                         json={'command_ref': 'roster-http-missing'}).status_code)
        self.assertEqual(200, client.get('/admin-roster-sync.js').status_code)
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM lesson_students WHERE lesson_id='roster-http'")['n'])
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))

    @staticmethod
    def charge_rule_data(command='charge-rule-command', units=2, revision=0):
        return {'charge_units': units, 'expected_revision': revision, 'command_ref': command}

    def test_admin_charge_rule_resolves_empty_and_mixed_then_roster_sync_uses_rule(self):
        created = self.store.admin_create_student(ENROLLMENT_TOKEN, self.enrollment_fixture())
        student_id = created['student_id']
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO students(id,org_id,name,external_ref,active)
                    VALUES('student-aux','org-fiction','虚构辅助学生','fiction-aux',TRUE);
                INSERT INTO student_class_enrollments VALUES
                    ('enrollment-aux','org-fiction','student-aux','class-a',0,NULL,0);
                INSERT INTO student_balances VALUES('org-fiction','student-aux',10,1,1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                    ('rule-empty','org-fiction','class-a',1100,1200,'scheduled',1),
                    ('rule-mixed','org-fiction','class-a',1200,1300,'scheduled',1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-a','rule-mixed','student-a',TRUE,1),
                    ('org-fiction','class-a','rule-mixed','student-aux',TRUE,2);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','rule-mixed','student-a','missing',0,NULL,1),
                    ('org-fiction','rule-mixed','student-aux','missing',0,NULL,1);
            """)
        before = self.store.admin_future_lessons(ADMIN_TOKEN, student_id)
        self.assertEqual(['rule-empty', 'rule-mixed'],
                         [row['lesson_id'] for row in before['skipped_lessons']])
        empty = self.store.admin_set_lesson_charge_rule(
            ADMIN_TOKEN, 'rule-empty', self.charge_rule_data('rule-empty-command', 2))
        mixed = self.store.admin_set_lesson_charge_rule(
            ADMIN_TOKEN, 'rule-mixed', self.charge_rule_data('rule-mixed-command', 3))
        self.assertEqual((1, 0, [], False, False),
                         tuple(empty[key] for key in ('charge_rule_revision', 'roster_students_updated',
                               'previous_charge_units', 'balance_changed', 'history_changed')))
        self.assertEqual((1, 2, [1, 2]),
                         tuple(mixed[key] for key in ('charge_rule_revision', 'roster_students_updated',
                               'previous_charge_units')))
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM lesson_students WHERE lesson_id='rule-mixed' AND charge_units=3")['n'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM attendance_records WHERE lesson_id='rule-mixed' AND status='missing' AND revision=0")['n'])
        preview = self.store.admin_future_lessons(ADMIN_TOKEN, student_id)
        self.assertEqual(['rule-empty', 'rule-mixed'],
                         [row['lesson_id'] for row in preview['ready_lessons']])
        self.assertEqual([2, 3], [row['charge_units'] for row in preview['ready_lessons']])
        self.assertEqual([1, 1], [row['charge_rule_revision'] for row in preview['ready_lessons']])
        self.assertEqual(0, preview['skipped_count'])
        synced = self.store.admin_sync_future_lessons(
            ADMIN_TOKEN, student_id, {'command_ref': 'rule-resolved-sync'})
        self.assertEqual(2, synced['synced_count'])
        rows = [self.read('SELECT charge_units FROM lesson_students WHERE lesson_id=%s AND student_id=%s',
                          (lesson_id, student_id))['charge_units']
                for lesson_id in ('rule-empty', 'rule-mixed')]
        self.assertEqual([2, 3], rows)
        self.assertEqual((12, 1), tuple(self.read(
            'SELECT units,revision FROM student_balances WHERE student_id=%s', (student_id,)).values()))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM balance_ledger WHERE student_id=%s',
                                      (student_id,))['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_lesson_charge_rule_changed'")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_student_future_rosters_synced'")['n'])

    def test_admin_charge_rule_concurrent_retry_and_stale_revision_are_safe(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES('rule-concurrent','org-fiction','class-a',1100,1200,'scheduled',1)")
        data = self.charge_rule_data('rule-concurrent-command', 2)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.admin_set_lesson_charge_rule(
                ADMIN_TOKEN, 'rule-concurrent', data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in results))
        self.assertEqual(1, sum(result['duplicate'] for result in results))
        self.assertEqual({1}, {result['charge_rule_revision'] for result in results})
        self.assertEqual((2, 1), tuple(self.read(
            "SELECT charge_units,revision FROM lesson_charge_rules WHERE lesson_id='rule-concurrent'").values()))
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-concurrent', self.charge_rule_data('rule-concurrent-command', 3))
        self.assert_problem(409, 'charge_rule_changed', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-concurrent', self.charge_rule_data('rule-stale-command', 3, 0))
        changed = self.store.admin_set_lesson_charge_rule(
            ADMIN_TOKEN, 'rule-concurrent', self.charge_rule_data('rule-new-command', 3, 1))
        self.assertEqual((3, 2), (changed['charge_units'], changed['charge_rule_revision']))
        self.assertEqual((3, 2), tuple(self.read(
            "SELECT charge_units,revision FROM lesson_charge_rules WHERE lesson_id='rule-concurrent'").values()))
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_lesson_charge_rule_changed'")['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_admin_charge_rule_scope_state_and_attendance_guards(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO students(id,org_id,name,external_ref,active)
                    VALUES('student-aux','org-fiction','虚构辅助学生','fiction-aux',TRUE);
                INSERT INTO student_class_enrollments VALUES
                    ('enrollment-aux','org-fiction','student-aux','class-a',0,NULL,0);
                INSERT INTO student_balances VALUES('org-fiction','student-aux',10,1,1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                    ('rule-consistent','org-fiction','class-a',1100,1200,'scheduled',1),
                    ('rule-history','org-fiction','class-a',1200,1300,'scheduled',1),
                    ('rule-cancelled','org-fiction','class-a',1300,1400,'cancelled',1),
                    ('rule-empty-scope','org-fiction','class-a',1400,1500,'scheduled',1),
                    ('rule-past','org-fiction','class-a',900,950,'scheduled',1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-a','rule-consistent','student-a',TRUE,1),
                    ('org-fiction','class-a','rule-history','student-a',TRUE,1),
                    ('org-fiction','class-a','rule-history','student-aux',TRUE,2);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','rule-consistent','student-a','missing',0,NULL,1),
                    ('org-fiction','rule-history','student-a','arrived',1,NULL,1),
                    ('org-fiction','rule-history','student-aux','missing',0,NULL,1);
            """)
        self.assert_problem(403, 'admin_required', self.store.admin_set_lesson_charge_rule,
                            USER_TOKEN, 'rule-empty-scope', self.charge_rule_data())
        self.assert_problem(403, 'admin_required', self.store.admin_set_lesson_charge_rule,
                            DEVICE_TOKEN, 'rule-empty-scope', self.charge_rule_data())
        self.assert_problem(404, 'lesson_missing', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'missing', self.charge_rule_data())
        self.assert_problem(409, 'lesson_not_editable', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-past', self.charge_rule_data())
        self.assert_problem(409, 'lesson_not_editable', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-cancelled', self.charge_rule_data())
        self.assert_problem(409, 'charge_rule_consistent', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-consistent', self.charge_rule_data())
        self.assert_problem(409, 'attendance_conflict', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-history', self.charge_rule_data())
        self.assert_problem(422, 'invalid_charge_rule', self.store.admin_set_lesson_charge_rule,
                            ADMIN_TOKEN, 'rule-empty-scope', self.charge_rule_data(units=0))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM lesson_charge_rules')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM audit_log')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_http_admin_charge_rule_enforces_validation_scope_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES('rule-http','org-fiction','class-a',1100,1200,'scheduled',1)")
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        path = '/v1/admin/lessons/rule-http/charge-rule'
        created = client.post(path, headers=admin, json=self.charge_rule_data('rule-http-command', 2))
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual((2, 1, 0), tuple(created.json()[key] for key in (
            'charge_units', 'charge_rule_revision', 'roster_students_updated')))
        duplicate = client.post(path, headers=admin, json=self.charge_rule_data('rule-http-command', 2))
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(1, duplicate.json()['charge_rule_revision'])
        self.assertEqual(403, client.post(path, headers=teacher,
                                         json=self.charge_rule_data('rule-http-teacher')).status_code)
        self.assertEqual(403, client.post(path, headers=device,
                                         json=self.charge_rule_data('rule-http-device')).status_code)
        self.assertEqual(401, client.post(path, json=self.charge_rule_data('rule-http-unauthorized')).status_code)
        self.assertEqual(422, client.post(path, headers=admin,
                                         json=self.charge_rule_data('rule-http-zero', 0)).status_code)
        extra = self.charge_rule_data('rule-http-extra')
        extra['unexpected'] = True
        self.assertEqual(422, client.post(path, headers=admin, json=extra).status_code)
        self.assertEqual(409, client.post(path, headers=admin,
                                         json=self.charge_rule_data('rule-http-stale', 3, 0)).status_code)
        self.assertEqual(404, client.post('/v1/admin/lessons/missing/charge-rule', headers=admin,
                                         json=self.charge_rule_data('rule-http-missing')).status_code)
        self.assertEqual((2, 1), tuple(self.read(
            "SELECT charge_units,revision FROM lesson_charge_rules WHERE lesson_id='rule-http'").values()))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_lesson_charge_rule_changed'")['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    @staticmethod
    def lesson_data(command='lesson-command', **changes):
        data = dict(class_id='class-a', teacher_id='teacher-a', starts_at=1100,
                    ends_at=1200, charge_units=2, command_ref=command)
        data.update(changes)
        return data

    def test_admin_lesson_create_commits_rule_teacher_roster_and_visible_schedule(self):
        result = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data())
        self.assertEqual((False, '虚构甲班', '虚构教师甲', 2, 1, 1, False, False),
                         tuple(result[key] for key in ('duplicate', 'class_name', 'teacher_name',
                               'charge_units', 'charge_rule_revision', 'roster_count',
                               'balance_changed', 'history_changed')))
        lesson_id = result['lesson_id']
        self.assertEqual(('class-a', 1100, 1200, 'scheduled'), tuple(self.read(
            'SELECT class_id,starts_at,ends_at,state FROM lessons WHERE id=%s', (lesson_id,)).values()))
        self.assertEqual((2, 1), tuple(self.read(
            'SELECT charge_units,revision FROM lesson_charge_rules WHERE lesson_id=%s', (lesson_id,)).values()))
        self.assertEqual(('teacher-a', '虚构教师甲'), tuple(self.read(
            'SELECT user_id,teacher_name FROM lesson_teachers WHERE lesson_id=%s', (lesson_id,)).values()))
        self.assertEqual(('student-a', True, 2), tuple(self.read(
            'SELECT student_id,expected,charge_units FROM lesson_students WHERE lesson_id=%s', (lesson_id,)).values()))
        self.assertEqual(('missing', 0, None), tuple(self.read(
            'SELECT status,revision,last_event_id FROM attendance_records WHERE lesson_id=%s', (lesson_id,)).values()))
        admin_day = self.store.admin_lessons(ADMIN_TOKEN, '1970-01-01')
        created = next(row for row in admin_day['items'] if row['id'] == lesson_id)
        self.assertEqual(('虚构教师甲', 2, 1, 1, 0, 1),
                         tuple(created[key] for key in ('teacher_names', 'charge_units',
                               'charge_rule_revision', 'expected_count', 'arrived_count', 'missing_count')))
        teacher_day = self.store.teacher_lessons(USER_TOKEN, '1970-01-01')
        self.assertIn(lesson_id, [row['id'] for row in teacher_day['items']])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO classes VALUES('class-empty','org-fiction','虚构空班','course-a',1);
                INSERT INTO teacher_classes VALUES('org-fiction','teacher-a','class-empty');
            """)
        empty = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'lesson-empty-command', class_id='class-empty', starts_at=1200, ends_at=1300))
        self.assertEqual((0, 0, 1), (empty['roster_count'], empty['attendance_created'],
                                    empty['charge_rule_revision']))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM lesson_charge_rules WHERE lesson_id=%s',
                                      (empty['lesson_id'],))['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM lesson_students WHERE lesson_id=%s',
                                      (empty['lesson_id'],))['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))

    def test_admin_lesson_concurrent_retry_and_time_conflict_never_duplicate(self):
        data = self.lesson_data()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.admin_create_lesson(ADMIN_TOKEN, data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in results))
        self.assertEqual(1, sum(result['duplicate'] for result in results))
        self.assertEqual(1, len({result['lesson_id'] for result in results}))
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM lessons')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM lesson_charge_rules')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM api_commands')['n'])
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(charge_units=3))
        self.assert_problem(409, 'lesson_time_conflict', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data('lesson-conflict-command'))
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM lessons')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_lesson_created'")['n'])

    def test_admin_lesson_scope_teacher_and_time_validation(self):
        self.assert_problem(403, 'admin_required', self.store.admin_teachers, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_teachers, DEVICE_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_lessons, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_lessons, DEVICE_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_create_lesson,
                            USER_TOKEN, self.lesson_data())
        self.assert_problem(403, 'admin_required', self.store.admin_create_lesson,
                            DEVICE_TOKEN, self.lesson_data())
        teachers = self.store.admin_teachers(ADMIN_TOKEN)['items']
        self.assertEqual({'teacher-a', 'teacher-b'}, {row['id'] for row in teachers})
        self.assertEqual(['class-a'], next(row for row in teachers if row['id'] == 'teacher-a')['class_ids'])
        self.assert_problem(422, 'invalid_date', self.store.admin_lessons, ADMIN_TOKEN, 'bad')
        self.assert_problem(404, 'class_missing', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(class_id='missing'))
        self.assert_problem(409, 'teacher_scope', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(teacher_id='teacher-b'))
        self.assert_problem(409, 'lesson_clock', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(starts_at=1000))
        self.assert_problem(422, 'invalid_lesson_time', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(ends_at=1100))
        self.assert_problem(422, 'invalid_lesson_time', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(ends_at=1100 + 12 * 3600 + 1))
        self.assert_problem(422, 'invalid_charge_rule', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data(charge_units=0))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE users SET active=FALSE WHERE id='teacher-a'")
        self.assert_problem(409, 'teacher_scope', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data())
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM lessons')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM api_commands')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM audit_log')['n'])

    def test_http_admin_lesson_schedule_enforces_scope_validation_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        teachers = client.get('/v1/admin/teachers', headers=admin)
        self.assertEqual(200, teachers.status_code, teachers.text)
        self.assertEqual({'teacher-a', 'teacher-b'}, {row['id'] for row in teachers.json()['items']})
        self.assertEqual(403, client.get('/v1/admin/teachers', headers=teacher).status_code)
        self.assertEqual(200, client.get('/v1/admin/lessons?date=1970-01-01', headers=admin).status_code)
        self.assertEqual(422, client.get('/v1/admin/lessons?date=bad', headers=admin).status_code)
        self.assertEqual(403, client.get('/v1/admin/lessons', headers=device).status_code)
        created = client.post('/v1/admin/lessons', headers=admin, json=self.lesson_data())
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(1, created.json()['roster_count'])
        duplicate = client.post('/v1/admin/lessons', headers=admin, json=self.lesson_data())
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(created.json()['lesson_id'], duplicate.json()['lesson_id'])
        self.assertEqual(403, client.post('/v1/admin/lessons', headers=teacher,
                                         json=self.lesson_data('lesson-http-teacher')).status_code)
        self.assertEqual(403, client.post('/v1/admin/lessons', headers=device,
                                         json=self.lesson_data('lesson-http-device')).status_code)
        self.assertEqual(401, client.post('/v1/admin/lessons', json=self.lesson_data()).status_code)
        self.assertEqual(422, client.post('/v1/admin/lessons', headers=admin,
                                         json=self.lesson_data('lesson-http-zero', charge_units=0)).status_code)
        extra = self.lesson_data('lesson-http-extra')
        extra['unexpected'] = True
        self.assertEqual(422, client.post('/v1/admin/lessons', headers=admin, json=extra).status_code)
        self.assertEqual(200, client.get('/admin-schedule.js').status_code)
        teacher_day = client.get('/v1/teacher/lessons?date=1970-01-01', headers=teacher)
        self.assertIn(created.json()['lesson_id'], [row['id'] for row in teacher_day.json()['items']])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM lessons')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    @staticmethod
    def renewal_data(command='renewal-command', source='renewal-source', **changes):
        data = dict(student_id='student-a', course_id='course-a', units_added=20,
                    amount_cents=256000, unit_price_cents=12800, occurred_at=100,
                    source_ref=source, reason='虚构续费入账', command_ref=command, followup_teacher_id='teacher-a')
        data.update(changes)
        return data

    def test_admin_renewal_commits_balance_ledger_audit_and_parent_tasks(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO wechat_identities VALUES
                    ('org-fiction','fiction-open-a',NULL,1),
                    ('org-fiction','fiction-open-b',NULL,1),
                    ('org-fiction','fiction-open-old',NULL,1);
                INSERT INTO parent_student_bindings VALUES
                    ('binding-a','org-fiction','fiction-open-a','student-a',1,NULL),
                    ('binding-b','org-fiction','fiction-open-b','student-a',1,NULL),
                    ('binding-old','org-fiction','fiction-open-old','student-a',1,2);
            """)
        result = self.store.admin_renewal(ADMIN_TOKEN, self.renewal_data())
        self.assertEqual((False, 10, 30, 2, 2, 'pending', False),
                         tuple(result[key] for key in ('duplicate', 'previous_balance_units',
                               'balance_units', 'balance_revision', 'notification_tasks',
                               'notification_status', 'wechat_sending_enabled')))
        self.assertEqual((30, 2), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        ledger = self.read("SELECT kind,source_event_id,previous_units,units_delta,units,revision FROM balance_ledger WHERE id=%s",
                           (result['ledger_id'],))
        self.assertEqual(('renewal', result['renewal_id'], 10, 20, 30, 2),
                         tuple(ledger[key] for key in ('kind', 'source_event_id', 'previous_units',
                               'units_delta', 'units', 'revision')))
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM notification_outbox WHERE kind='renewal'")['n'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM notification_outbox WHERE binding_id='binding-old'")['n'])
        self.assertEqual('30', self.read("SELECT payload->>'balance_units' AS units FROM notification_outbox WHERE binding_id='binding-a'")['units'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_renewal_recorded'")['n'])
        students = self.store.admin_students(ADMIN_TOKEN)['items']
        self.assertEqual(30, next(row for row in students if row['id'] == 'student-a')['balance_units'])
        report = self.store.admin_monthly_report(ADMIN_TOKEN, '1970-01')
        self.assertEqual((1, 1, 20), tuple(report['overall'][key] for key in (
            'renewal_students', 'renewal_events', 'renewal_units')))

    def test_admin_renewal_concurrent_retry_and_source_conflict_never_double_credit(self):
        data = self.renewal_data()
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(lambda _: self.store.admin_renewal(ADMIN_TOKEN, data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in results))
        self.assertEqual(1, sum(result['duplicate'] for result in results))
        self.assertEqual(results[0]['renewal_id'], results[1]['renewal_id'])
        self.assertEqual(30, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data(units_added=21))
        self.assert_problem(409, 'source_ref_conflict', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data(command='renewal-other-command'))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM renewal_records')['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_admin_renewal_scope_limits_and_failure_roll_back_everything(self):
        self.assert_problem(403, 'admin_required', self.store.admin_students, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_students, DEVICE_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_renewal, USER_TOKEN, self.renewal_data())
        self.assert_problem(403, 'admin_required', self.store.admin_renewal, DEVICE_TOKEN, self.renewal_data())
        self.assert_problem(404, 'student_missing', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data(student_id='missing'))
        self.assert_problem(422, 'invalid_source_ref', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data(source='   '))
        self.assert_problem(409, 'renewal_clock', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data(occurred_at=1121))
        self.assert_problem(409, 'balance_limit', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data(units_added=10_000_000))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE students SET active=FALSE WHERE id='student-a'")
        self.assert_problem(409, 'student_inactive', self.store.admin_renewal,
                            ADMIN_TOKEN, self.renewal_data())
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE students SET active=TRUE WHERE id='student-a'")
        with patch.object(self.store, '_audit', side_effect=RuntimeError('deliberate')):
            with self.assertRaisesRegex(RuntimeError, 'deliberate'):
                self.store.admin_renewal(ADMIN_TOKEN, self.renewal_data())
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM renewal_records')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM notification_outbox')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM api_commands')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_http_admin_renewal_enforces_scope_validation_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        listed = client.get('/v1/admin/students', headers=admin)
        self.assertEqual(200, listed.status_code, listed.text)
        self.assertEqual({'student-a', 'student-b'}, {row['id'] for row in listed.json()['items']})
        self.assertEqual(403, client.get('/v1/admin/students', headers=teacher).status_code)
        self.assertEqual(403, client.get('/v1/admin/students', headers=device).status_code)
        self.assertEqual(401, client.get('/v1/admin/students').status_code)
        created = client.post('/v1/admin/renewals', headers=admin, json=self.renewal_data())
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual((10, 30, 2), tuple(created.json()[key] for key in (
            'previous_balance_units', 'balance_units', 'balance_revision')))
        duplicate = client.post('/v1/admin/renewals', headers=admin, json=self.renewal_data())
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(403, client.post('/v1/admin/renewals', headers=teacher,
                                         json=self.renewal_data(command='denied-teacher')).status_code)
        self.assertEqual(403, client.post('/v1/admin/renewals', headers=device,
                                         json=self.renewal_data(command='denied-device')).status_code)
        self.assertEqual(401, client.post('/v1/admin/renewals', json=self.renewal_data()).status_code)
        self.assertEqual(422, client.post('/v1/admin/renewals', headers=admin,
                                         json=self.renewal_data(command='bad-units', units_added=0)).status_code)
        self.assertEqual(422, client.post('/v1/admin/renewals', headers=admin,
                                         json=self.renewal_data(command='extra', unexpected=True)).status_code)
        self.assertEqual(409, client.post('/v1/admin/renewals', headers=admin,
                                         json=self.renewal_data(command='same-source')).status_code)
        self.assertEqual(404, client.post('/v1/admin/renewals', headers=admin,
                                         json=self.renewal_data(command='missing', student_id='missing')).status_code)
        self.assertEqual(200, client.get('/admin-renewal.js').status_code)
        self.assertEqual(30, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_http_teacher_list_is_scoped_and_web_makeup_routes_are_removed(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        other = {'Authorization': 'Bearer ' + OTHER_USER_TOKEN}
        listed = client.get('/v1/teacher/lessons?date=1970-01-01', headers=teacher)
        self.assertEqual(200, listed.status_code, listed.text)
        self.assertEqual(['lesson-a'], [row['id'] for row in listed.json()['items']])
        self.assertEqual(422, client.get('/v1/teacher/lessons?date=not-a-date', headers=teacher).status_code)
        for role, token in (('teacher', USER_TOKEN), ('admin', ADMIN_TOKEN)):
            response = client.post(f'/v1/{role}/lessons/lesson-a/makeup',
                                   headers={'Authorization': 'Bearer ' + token}, json=correction())
            self.assertEqual(404, response.status_code, response.text)
        denied = client.post('/v1/teacher/lessons/lesson-a/leave', headers=other,
                             json=correction('http-other-scope'))
        self.assertEqual(403, denied.status_code, denied.text)
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_http_teacher_leave_is_idempotent_and_does_not_debit(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        path = '/v1/teacher/lessons/lesson-a/leave'
        created = client.post(path, headers=teacher, json=correction('http-leave'))
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(('leave', 10, 1),
                         (created.json()['status'], created.json()['balance_units'], created.json()['balance_revision']))
        self.assertEqual(200, client.post(path, headers=teacher, json=correction('http-leave')).status_code)
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_teacher_makeup_debits_once_and_duplicate_is_safe(self):
        result = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction())
        self.assertEqual(('arrived', 9, 2), (result['status'], result['balance_units'], result['balance_revision']))
        duplicate = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction())
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_teacher_leave_changes_attendance_without_debit(self):
        result = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'leave', correction())
        self.assertEqual(('leave', 10, 1), (result['status'], result['balance_units'], result['balance_revision']))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual('leave', self.read("SELECT status FROM attendance_records WHERE lesson_id='lesson-a'")['status'])

    def test_lesson_roster_and_leave_work_before_opening_balance_is_reviewed(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO students(id,org_id,name,external_ref,active)
                VALUES('student-pending','org-fiction','Fiction pending','pending',TRUE);
                INSERT INTO student_class_enrollments VALUES('enrollment-pending','org-fiction',
                    'student-pending','class-a',0,NULL,0);
                INSERT INTO lesson_students VALUES('org-fiction','class-a','lesson-a','student-pending',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','lesson-a','student-pending','missing',0,NULL,1)""")
        for details in (self.store.teacher_lesson(USER_TOKEN, 'lesson-a'),
                        self.store.admin_lesson(ADMIN_TOKEN, 'lesson-a')):
            self.assertEqual(2, len(details['students']))
            pending = next(student for student in details['students'] if student['student_id'] == 'student-pending')
            self.assertEqual((True, 'missing', None),
                             tuple(pending[key] for key in ('expected', 'status', 'balance_units')))
        makeup = dict(correction('unreviewed-makeup'), student_id='student-pending')
        self.assert_problem(409, 'balance_unreviewed', self.store.teacher_correction,
                            USER_TOKEN, 'lesson-a', 'makeup', makeup)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        leave = self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'leave',
                                              dict(correction(), student_id='student-pending'))
        self.assertEqual(('leave', None, None),
                         (leave['status'], leave['balance_units'], leave['balance_revision']))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_teacher_cannot_read_or_change_another_teachers_lesson(self):
        self.assert_problem(403, 'lesson_scope', self.store.teacher_lesson, USER_TOKEN, 'lesson-b')
        self.assert_problem(403, 'lesson_scope', self.store.teacher_correction,
                            USER_TOKEN, 'lesson-b', 'makeup', dict(correction(), student_id='student-b'))
        self.assert_problem(403, 'account_admin_required', self.store.owner_adjust_balance,
                            USER_TOKEN, 'student-b', dict(units=8, reason='虚构越权', expected_revision=1, command_ref='balance-outside'))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    def test_administrator_balance_adjustment_is_optimistic_and_idempotent(self):
        with psycopg.connect(self.conninfo, row_factory=dict_row) as db:
            self.provision_management_fixture(db)
        data = dict(units=12, reason='虚构余额校正', expected_revision=1, command_ref='balance-1')
        result = self.store.owner_adjust_balance(ORGANIZATION_ADMIN_TOKEN, 'student-a', data)
        self.assertEqual((12, 2, False), (result['units'], result['revision'], result['duplicate']))
        duplicate = self.store.owner_adjust_balance(ORGANIZATION_ADMIN_TOKEN, 'student-a', data)
        self.assertTrue(duplicate['duplicate'])
        self.assert_problem(409, 'balance_changed', self.store.owner_adjust_balance,
                            ORGANIZATION_ADMIN_TOKEN, 'student-a', dict(data, command_ref='balance-stale'))
        self.assertEqual(12, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_failure_after_balance_update_rolls_back_everything(self):
        with patch.object(self.store, '_audit', side_effect=RuntimeError('deliberate')):
            with self.assertRaisesRegex(RuntimeError, 'deliberate'):
                self.store.tablet_checkin(DEVICE_TOKEN, checkin())
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual('missing', self.read("SELECT status FROM attendance_records WHERE lesson_id='lesson-a'")['status'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_duplicate_is_rejected_after_scope_is_revoked(self):
        self.store.tablet_checkin(DEVICE_TOKEN, checkin())
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("DELETE FROM device_classes WHERE device_id='device-a' AND class_id='class-a'")
        self.assert_problem(403, 'checkin_scope', self.store.tablet_checkin, DEVICE_TOKEN, checkin())

    def test_logout_revokes_session(self):
        self.assertEqual('teacher-a', self.store.me(USER_TOKEN)['id'])
        self.assertTrue(self.store.logout(USER_TOKEN)['logged_out'])
        self.assert_problem(401, 'unauthorized', self.store.me, USER_TOKEN)

    def test_runtime_login_admin_pages_and_http_activation(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        with psycopg.connect(self.conninfo) as connection:
            connection.execute('INSERT INTO user_credentials VALUES(%s,%s,%s,%s)',
                               ('org-fiction', 'admin-a', password_hash('Fictional admin password 2026!'), 1))
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        login = dict(organization='fiction', login='fiction-admin-a', password='Fictional admin password 2026!')
        self.assertEqual(401, client.post('/v1/auth/login', json=dict(login, password='wrong')).status_code)
        response = client.post('/v1/auth/login', json=login)
        self.assertEqual(200, response.status_code, response.text)
        admin = {'Authorization': 'Bearer ' + response.json()['access_token']}
        self.assertEqual(['admin'], client.get('/v1/me', headers=admin).json()['roles'])
        self.assertEqual(200, client.get('/runtime').status_code)
        self.assertIn("script-src 'self'", client.get('/runtime').headers['content-security-policy'])
        self.assertEqual(2, len(client.get('/v1/admin/classes', headers=admin).json()['items']))
        issued = client.post('/v1/admin/devices', headers=admin, json=dict(name='网页开通平板', class_ids=['class-a'], command_ref='http-enroll'))
        self.assertEqual(201, issued.status_code, issued.text)
        activated = client.post('/v1/tablet/activate', json={'activation_code': issued.json()['activation_code']})
        self.assertEqual(200, activated.status_code, activated.text)
        device = {'Authorization': 'Bearer ' + activated.json()['access_token']}
        self.assertEqual(200, client.get('/v1/tablet/bootstrap', headers=device).status_code)
        devices = client.get('/v1/admin/devices', headers=admin).json()['items']
        self.assertTrue(next(row for row in devices if row['id'] == issued.json()['device_id'])['active'])

    def test_admin_issues_scoped_one_time_activation_and_tablet_can_bootstrap(self):
        data = dict(name='虚构新平板', class_ids=['class-a'], command_ref='enroll-1')
        self.assert_problem(403, 'admin_required', self.store.admin_create_device, USER_TOKEN, data)
        issued = self.store.admin_create_device(ADMIN_TOKEN, data)
        self.assertTrue(issued['activation_required'])
        self.assert_problem(401, 'unauthorized', self.store.tablet_bootstrap, issued['activation_code'])
        activated = self.store.activate_tablet(issued['activation_code'])
        self.assertEqual(issued['device_id'], activated['device_id'])
        bootstrap = self.store.tablet_bootstrap(activated['access_token'])
        self.assertEqual(['class-a'], [row['id'] for row in bootstrap['classes']])
        self.assertEqual(['lesson-a'], [row['id'] for row in bootstrap['lessons']])
        self.assert_problem(401, 'invalid_activation', self.store.activate_tablet, issued['activation_code'])
        self.assertNotIn(issued['activation_code'], json.dumps(self.read("SELECT detail FROM audit_log WHERE action='device_enrollment_issued'"), ensure_ascii=False))

    def test_device_enrollment_duplicate_does_not_reveal_or_retain_one_time_code(self):
        data = dict(name='虚构新平板', class_ids=['class-a'], command_ref='enroll-duplicate')
        first = self.store.admin_create_device(ADMIN_TOKEN, data)
        second = self.store.admin_create_device(ADMIN_TOKEN, data)
        self.assertTrue(second['duplicate'])
        self.assertIsNone(second['activation_code'])
        self.assertFalse(second['code_recoverable'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM devices')['n'])
        receipt = self.read("SELECT response FROM api_commands WHERE command_ref='enroll-duplicate'")
        self.assertNotIn('activation_code', receipt['response'])

    def test_tablet_campus_enrollment_follows_new_classes_and_scopes_all_tablet_operations(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        north, south, campus_admin, other_campus_admin, _ = self.permission_fixture()
        self.store.face_key = FACE_KEY
        self.store.admin_face_profile(ORGANIZATION_ADMIN_TOKEN, 'student-a', face_profile())
        self.store.admin_face_profile(ORGANIZATION_ADMIN_TOKEN, 'student-b', face_profile('outside-face'))
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        headers = {'Authorization': 'Bearer ' + campus_admin}
        route = '/v1/admin/devices'
        data = {'campus_id': north, 'command_ref': 'campus-device'}
        self.assertEqual(404, client.post(route, headers=headers, json=dict(data, campus_id=south)).status_code)
        self.assertEqual(422, client.post(route, headers=headers, json=dict(data, class_ids=['class-a'])).status_code)
        issued = client.post(route, headers=headers, json=data)
        self.assertEqual(201, issued.status_code, issued.text)
        result = issued.json()
        self.assertEqual('虚构北校区签到平板', result['name'])
        self.assertTrue(result['campus_wide'])
        token = self.store.activate_tablet(result['activation_code'])['access_token']
        self.assertEqual(['class-a'], [row['id'] for row in self.store.tablet_bootstrap(token)['classes']])
        self.assertEqual(['student-a'], [row['student_id'] for row in self.store.tablet_face_profiles(token)['items']])
        denied = dict(checkin('outside-campus'), lesson_id='lesson-b', student_id='student-b')
        self.assert_problem(403, 'checkin_scope', self.store.tablet_checkin, token, denied)
        self.assert_problem(403, 'checkin_scope', self.store.tablet_resolve_checkin, token, denied)

        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO classes(id,org_id,name,course_id,created_at,campus_id) VALUES('class-new','org-fiction','虚构新班','course-a',1000,%s)",
                       (north,))
            db.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at,campus_id)
                VALUES('lesson-new','org-fiction','class-new',1100,1200,'scheduled',1000,%s),
                      ('lesson-outside-campus','org-fiction','class-a',1300,1400,'scheduled',1000,%s)""", (north, south))
        bootstrap = self.store.tablet_bootstrap(token)
        self.assertEqual({'class-a', 'class-new'}, {row['id'] for row in bootstrap['classes']})
        self.assertEqual(['lesson-a', 'lesson-new'], [row['id'] for row in bootstrap['lessons']])
        self.assertEqual(['class-a'], [row['id'] for row in self.store.tablet_bootstrap(DEVICE_TOKEN)['classes']])
        self.assertEqual('arrived', self.store.tablet_checkin(token, checkin('campus-checkin'))['status'])
        self.assertNotIn(result['device_id'], {row['id'] for row in self.store.admin_devices(other_campus_admin)['items']})

    def test_tablet_can_open_at_a_campus_without_classes(self):
        campus = self.store.admin_create_campus(ADMIN_TOKEN, '虚构未排课校区')['id']
        issued = self.store.admin_create_device(ADMIN_TOKEN, dict(campus_id=campus, command_ref='empty-campus'))
        token = self.store.activate_tablet(issued['activation_code'])['access_token']
        snapshot = self.store.tablet_bootstrap(token)
        self.assertEqual(([], []), (snapshot['classes'], snapshot['lessons']))

    def test_reissue_revokes_old_token_and_preserves_authorized_classes(self):
        data = {'command_ref': 'reissue-service'}
        self.assert_problem(403, 'admin_required', self.store.admin_reissue_device, USER_TOKEN, 'device-a', data)
        issued = self.store.admin_reissue_device(ADMIN_TOKEN, 'device-a', data)
        self.assertTrue(issued['previous_credentials_revoked'])
        self.assert_problem(401, 'unauthorized', self.store.tablet_bootstrap, DEVICE_TOKEN)
        activated = self.store.activate_tablet(issued['activation_code'])
        self.assertNotEqual('generation-a', activated['generation'])
        bootstrap = self.store.tablet_bootstrap(activated['access_token'])
        self.assertEqual(['class-a'], [row['id'] for row in bootstrap['classes']])
        self.assertEqual(['lesson-a'], [row['id'] for row in bootstrap['lessons']])
        duplicate = self.store.admin_reissue_device(ADMIN_TOKEN, 'device-a', data)
        self.assertTrue(duplicate['duplicate'])
        self.assertIsNone(duplicate['activation_code'])
        self.assertFalse(duplicate['code_recoverable'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM device_credentials WHERE device_id='device-a'")['n'])
        receipt = self.read("SELECT response FROM api_commands WHERE command_ref='reissue-service'")
        self.assertNotIn('activation_code', receipt['response'])
        audit = self.read("SELECT detail FROM audit_log WHERE action='device_enrollment_reissued'")
        self.assertNotIn(issued['activation_code'], json.dumps(audit['detail'], ensure_ascii=False))

    def test_disable_revokes_token_and_unused_code_then_disabled_device_can_reactivate(self):
        self.assert_problem(403, 'admin_required', self.store.admin_disable_device,
                            USER_TOKEN, 'device-a', {'command_ref': 'disable-denied'})
        pending = self.store.admin_reissue_device(ADMIN_TOKEN, 'device-a', {'command_ref': 'reissue-before-disable'})
        disabled = self.store.admin_disable_device(ADMIN_TOKEN, 'device-a', {'command_ref': 'disable-service'})
        self.assertFalse(disabled['active'])
        self.assertTrue(disabled['credentials_revoked'])
        self.assert_problem(401, 'unauthorized', self.store.tablet_bootstrap, DEVICE_TOKEN)
        self.assert_problem(401, 'invalid_activation', self.store.activate_tablet, pending['activation_code'])
        duplicate = self.store.admin_disable_device(ADMIN_TOKEN, 'device-a', {'command_ref': 'disable-service'})
        self.assertTrue(duplicate['duplicate'])
        reissued = self.store.admin_reissue_device(ADMIN_TOKEN, 'device-a', {'command_ref': 'reissue-disabled'})
        activated = self.store.activate_tablet(reissued['activation_code'])
        self.assertEqual('device-a', activated['device_id'])
        self.assertEqual(['class-a'], [row['id'] for row in self.store.tablet_bootstrap(activated['access_token'])['classes']])
        self.assertTrue(self.read("SELECT active FROM devices WHERE id='device-a'")['active'])

    def test_http_device_lifecycle_enforces_scope_and_idempotent_receipts(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        old_device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        path = '/v1/admin/devices/device-a/activation'
        self.assertEqual(403, client.post(path, headers=teacher, json={'command_ref': 'http-denied'}).status_code)
        self.assertEqual(403, client.post('/v1/admin/devices/device-a/disable', headers=teacher,
                                          json={'command_ref': 'http-disable-denied'}).status_code)
        issued = client.post(path, headers=admin, json={'command_ref': 'http-reissue'})
        self.assertEqual(200, issued.status_code, issued.text)
        self.assertEqual(401, client.get('/v1/tablet/bootstrap', headers=old_device).status_code)
        duplicate = client.post(path, headers=admin, json={'command_ref': 'http-reissue'})
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertIsNone(duplicate.json()['activation_code'])
        self.assertFalse(duplicate.json()['code_recoverable'])
        activated = client.post('/v1/tablet/activate', json={'activation_code': issued.json()['activation_code']})
        self.assertEqual(200, activated.status_code, activated.text)
        new_device = {'Authorization': 'Bearer ' + activated.json()['access_token']}
        self.assertEqual(200, client.get('/v1/tablet/bootstrap', headers=new_device).status_code)
        disabled = client.post('/v1/admin/devices/device-a/disable', headers=admin,
                               json={'command_ref': 'http-disable'})
        self.assertEqual(200, disabled.status_code, disabled.text)
        self.assertFalse(disabled.json()['active'])
        self.assertEqual(401, client.get('/v1/tablet/bootstrap', headers=new_device).status_code)
        repeated = client.post('/v1/admin/devices/device-a/disable', headers=admin,
                               json={'command_ref': 'http-disable'})
        self.assertEqual(200, repeated.status_code, repeated.text)
        self.assertTrue(repeated.json()['duplicate'])
        self.assertEqual(422, client.post(path, headers=admin,
                                          json={'command_ref': 'http-extra', 'unexpected': True}).status_code)
        self.assertEqual(404, client.post('/v1/admin/devices/missing/disable', headers=admin,
                                          json={'command_ref': 'http-missing'}).status_code)

    def test_expired_activation_cannot_issue_credentials(self):
        issued = self.store.admin_create_device(ADMIN_TOKEN, dict(name='虚构过期平板', class_ids=['class-a'], command_ref='enroll-expired'))
        self.store.clock = lambda: 2000
        self.assert_problem(410, 'activation_expired', self.store.activate_tablet, issued['activation_code'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM device_credentials WHERE device_id=%s", (issued['device_id'],))['n'])

    def test_http_routes_enforce_auth_validation_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        self.assertEqual(200, client.get('/health/ready').json() and 200)
        self.assertEqual(401, client.post('/v1/tablet/checkins', json=checkin()).status_code)
        response = client.post('/v1/tablet/checkins', json=checkin(), headers=device)
        self.assertEqual(201, response.status_code, response.text)
        self.assertEqual(200, client.post('/v1/tablet/checkins', json=checkin(), headers=device).status_code)
        self.assertEqual(403, client.post('/v1/tablet/checkins', json=checkin('wrong-kind'), headers=teacher).status_code)
        invalid = dict(checkin('invalid-extra'), unexpected=True)
        self.assertEqual(422, client.post('/v1/tablet/checkins', json=invalid, headers=device).status_code)
        lesson = client.get('/v1/teacher/lessons/lesson-a', headers=teacher)
        self.assertEqual(200, lesson.status_code, lesson.text)
        self.assertEqual('arrived', lesson.json()['students'][0]['status'])
        self.assertEqual(403, client.get('/v1/teacher/lessons/lesson-b', headers=teacher).status_code)

    @staticmethod
    def course_data(command='course-command', **changes):
        data = dict(name='虚构新课程', content='虚构课程内容与教学目标', unit_price_cents=16800,
                    reason='虚构课程资料已确认', command_ref=command)
        data.update(changes)
        return data

    def test_admin_course_create_edit_disable_is_idempotent_audited_and_scoped(self):
        data = self.course_data()
        self.assert_problem(403, 'admin_required', self.store.admin_courses, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_create_course, DEVICE_TOKEN, data)
        with ThreadPoolExecutor(max_workers=2) as pool:
            created = list(pool.map(lambda _: self.store.admin_create_course(ADMIN_TOKEN, data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in created))
        self.assertEqual(1, sum(result['duplicate'] for result in created))
        course_id = created[0]['course_id']
        self.assertEqual(created[0]['course_id'], created[1]['course_id'])
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_create_course,
                            ADMIN_TOKEN, self.course_data(name='不同内容'))
        self.assert_problem(409, 'course_name_conflict', self.store.admin_create_course,
                            ADMIN_TOKEN, self.course_data('course-other-command'))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("INSERT INTO organizations VALUES('org-other','other',1)")
            connection.execute("INSERT INTO courses VALUES('course-other','org-other','其他机构课程','其他内容',100,TRUE,1)")
        update = dict(self.course_data('course-edit-command', name='虚构新课程调价',
                                      content='虚构更新后的课程内容', unit_price_cents=18888,
                                      reason='虚构调价并停用'), active=False)
        edited = self.store.admin_update_course(ADMIN_TOKEN, course_id, update)
        self.assertEqual((16800, 18888, True, False, False), tuple(edited[key] for key in (
            'previous_unit_price_cents', 'unit_price_cents', 'previous_active', 'active',
            'historical_renewals_changed')))
        self.assertTrue(self.store.admin_update_course(ADMIN_TOKEN, course_id, update)['duplicate'])
        self.assert_problem(404, 'course_missing', self.store.admin_update_course,
                            ADMIN_TOKEN, 'course-other', dict(update, command_ref='cross-org-course'))
        listed = self.store.admin_courses(ADMIN_TOKEN)['items']
        self.assertEqual(3, len(listed))
        current = next(row for row in listed if row['id'] == course_id)
        self.assertEqual(('虚构新课程调价', 18888, False, 0), tuple(current[key] for key in (
            'name', 'unit_price_cents', 'active', 'class_count')))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_course_created'")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_course_updated'")['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_admin_course_validation_and_inactive_business_boundaries(self):
        for changes in ({'name': '   '}, {'content': '  '}, {'unit_price_cents': -1},
                        {'unit_price_cents': True}, {'unit_price_cents': 100000001}, {'reason': ' '}):
            with self.subTest(changes=changes):
                self.assert_problem(422, 'invalid_course' if 'name' in changes or 'content' in changes else
                                    'invalid_course_reason' if 'reason' in changes else 'invalid_course_price',
                                    self.store.admin_create_course, ADMIN_TOKEN,
                                    self.course_data('invalid-' + str(len(changes)) + str(list(changes)), **changes))
        renewal = self.store.admin_renewal(ADMIN_TOKEN, self.renewal_data())
        self.assertEqual(12800, renewal['unit_price_cents'])
        update = dict(self.course_data('course-a-disable', name='虚构课程', content='虚构课程内容',
                                      unit_price_cents=13800, reason='虚构停用课程'), active=False)
        self.store.admin_update_course(ADMIN_TOKEN, 'course-a', update)
        snapshot = self.read("SELECT amount_cents,unit_price_cents FROM renewal_records WHERE id=%s",
                             (renewal['renewal_id'],))
        self.assertEqual((256000, 12800), tuple(snapshot.values()))
        self.assert_problem(409, 'course_scope', self.store.admin_renewal, ADMIN_TOKEN,
                            self.renewal_data('renewal-inactive', 'renewal-inactive-source'))
        self.assert_problem(404, 'course_missing', self.store.admin_create_class, ADMIN_TOKEN,
                            self.class_data('class-inactive-course'))
        self.assert_problem(409, 'course_inactive', self.store.admin_create_lesson, ADMIN_TOKEN,
                            self.lesson_data('lesson-inactive-course'))
        self.assertEqual(30, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM renewal_records')['n'])
        # Existing class metadata may still be corrected without reactivating the course.
        corrected = self.store.admin_update_class(ADMIN_TOKEN, 'class-a', dict(
            self.class_data('class-inactive-name', name='虚构甲班更名'), expected_version=0))
        self.assertEqual('虚构甲班更名', corrected['name'])

    def test_http_admin_course_contract_permissions_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        self.assertEqual(200, client.get('/v1/admin/courses', headers=admin).status_code)
        self.assertEqual(403, client.get('/v1/admin/courses', headers=teacher).status_code)
        self.assertEqual(401, client.get('/v1/admin/courses').status_code)
        created = client.post('/v1/admin/courses', headers=admin, json=self.course_data())
        self.assertEqual(201, created.status_code, created.text)
        repeated = client.post('/v1/admin/courses', headers=admin, json=self.course_data())
        self.assertEqual(200, repeated.status_code, repeated.text)
        self.assertEqual(created.json()['course_id'], repeated.json()['course_id'])
        course_id = created.json()['course_id']
        update = dict(self.course_data('course-http-edit', unit_price_cents=18888), active=False)
        edited = client.put('/v1/admin/courses/' + course_id, headers=admin, json=update)
        self.assertEqual(200, edited.status_code, edited.text)
        self.assertEqual((18888, False), (edited.json()['unit_price_cents'], edited.json()['active']))
        for payload in (self.course_data('bad-price', unit_price_cents=-1),
                        self.course_data('bad-fraction', unit_price_cents=1.5),
                        self.course_data('bad-extra', unexpected=True),
                        self.course_data('bad-content', content='')):
            self.assertEqual(422, client.post('/v1/admin/courses', headers=admin, json=payload).status_code)
        self.assertEqual(403, client.put('/v1/admin/courses/' + course_id, headers=teacher,
                                        json=dict(update, command_ref='teacher-course-edit')).status_code)
        self.assertEqual(404, client.put('/v1/admin/courses/missing', headers=admin,
                                        json=dict(update, command_ref='missing-course-edit')).status_code)

    def test_managed_course_creation_requires_campus_admin_and_uses_shared_catalog(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        north, south, campus_admin, other_campus_admin, reviewer = self.permission_fixture()
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        route = '/v1/admin/courses'
        for token in (ORGANIZATION_ADMIN_TOKEN, ADMIN_TOKEN, USER_TOKEN, reviewer):
            result = client.post(route, headers={'Authorization': 'Bearer ' + token}, json=self.course_data())
            self.assertEqual((403, 'campus_admin_required'), (result.status_code, result.json()['error']['code']))
        for index, (campus, token) in enumerate(((north, campus_admin), (south, other_campus_admin))):
            data = self.course_data(f'campus-course-{index}', name=f'虚构校区课程{index}')
            created = client.post(route, headers={'Authorization': 'Bearer ' + token}, json=data)
            self.assertEqual(201, created.status_code, created.text)
            course_id = created.json()['course_id']
            self.assertTrue(created.json()['active'])
            self.assertIn(course_id, {item['id'] for item in self.store.admin_courses(other_campus_admin)['items']})
            audit = self.read("SELECT detail FROM audit_log WHERE action='admin_course_created' AND entity_id=%s",
                              (course_id,))
            self.assertEqual(campus, audit['detail']['campus_id'])
        self.assertEqual(200, client.get('/admin-directory.js').status_code)
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    @staticmethod
    def schedule_data(command='schedule-command', **changes):
        data = dict(class_id='class-a', weekday=1, interval_weeks=1, anchor_date='2026-11-02',
                    start_time='14:00', end_time='15:30', duration_minutes=90, end_day_offset=0,
                    effective_date='2026-11-02', teacher_id='teacher-a',
                    reason='虚构每周排课已确认', command_ref=command)
        data.update(changes)
        return data

    def test_admin_schedule_create_update_is_idempotent_audited_and_scoped(self):
        data = self.schedule_data()
        self.assert_problem(403, 'admin_required', self.store.admin_schedule_templates, USER_TOKEN)
        self.assert_problem(403, 'admin_required', self.store.admin_create_schedule_template, DEVICE_TOKEN, data)
        with ThreadPoolExecutor(max_workers=2) as pool:
            created = list(pool.map(lambda _: self.store.admin_create_schedule_template(ADMIN_TOKEN, data), range(2)))
        self.assertEqual(1, sum(not result['duplicate'] for result in created))
        self.assertEqual(1, sum(result['duplicate'] for result in created))
        schedule_id = created[0]['schedule_id']
        self.assertEqual(created[0]['schedule_id'], created[1]['schedule_id'])
        self.assertEqual((1, '2026-11-02', 90, 0, False), tuple(created[0][key] for key in (
            'weekday', 'anchor_date', 'duration_minutes', 'linked_lesson_count', 'existing_lessons_changed')))
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_create_schedule_template,
                            ADMIN_TOKEN, self.schedule_data(start_time='16:00', end_time='17:30'))
        self.assert_problem(409, 'schedule_conflict', self.store.admin_create_schedule_template,
                            ADMIN_TOKEN, self.schedule_data('schedule-duplicate'))
        update = self.schedule_data('schedule-update', start_time='16:00', end_time='17:00',
                                    duration_minutes=60, effective_date='2026-11-09', reason='虚构调整固定时段')
        update.pop('class_id')
        edited = self.store.admin_update_schedule_template(ADMIN_TOKEN, schedule_id, update)
        self.assertEqual(('14:00', '16:00', '17:00', 60, False),
                         (edited['previous']['start_time'], edited['start_time'], edited['end_time'],
                          edited['duration_minutes'], edited['existing_lessons_changed']))
        self.assertTrue(self.store.admin_update_schedule_template(ADMIN_TOKEN, schedule_id, update)['duplicate'])
        self.assert_problem(404, 'schedule_missing', self.store.admin_update_schedule_template,
                            ADMIN_TOKEN, 'schedule-other-org', dict(update, command_ref='schedule-cross-org'))
        listed = self.store.admin_schedule_templates(ADMIN_TOKEN)['items']
        self.assertEqual(1, len(listed))
        self.assertEqual(('虚构甲班', '虚构课程', '虚构教师甲', '16:00', 0), tuple(listed[0][key] for key in (
            'class_name', 'course_name', 'teacher_name', 'start_time', 'linked_lesson_count')))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_schedule_template_created'")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_schedule_template_updated'")['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    def test_admin_schedule_validation_course_teacher_and_handover_boundaries(self):
        cases = [
            ({'weekday': 0}, 'invalid_schedule'), ({'weekday': True}, 'invalid_schedule'),
            ({'interval_weeks': 3}, 'invalid_schedule'), ({'end_day_offset': 2}, 'invalid_schedule'),
            ({'anchor_date': '2026-02-30'}, 'invalid_schedule_date'),
            ({'effective_date': '2026-11-2'}, 'invalid_schedule_date'),
            ({'start_time': '9:00'}, 'invalid_schedule_time'), ({'end_time': '24:00'}, 'invalid_schedule_time'),
            ({'anchor_date': '2026-11-03', 'weekday': 1}, 'schedule_anchor_weekday'),
            ({'duration_minutes': 60}, 'schedule_duration_mismatch'),
            ({'start_time': '23:00', 'end_time': '00:30', 'duration_minutes': 90}, 'schedule_duration_mismatch'),
            ({'start_time': '00:00', 'end_time': '00:00', 'duration_minutes': 1440}, 'schedule_duration_mismatch'),
            ({'reason': '  '}, 'invalid_schedule_reason')]
        for index, (changes, code) in enumerate(cases):
            with self.subTest(changes=changes):
                self.assert_problem(422, code, self.store.admin_create_schedule_template, ADMIN_TOKEN,
                                    self.schedule_data('invalid-schedule-' + str(index), **changes))
        self.assert_problem(404, 'class_missing', self.store.admin_create_schedule_template,
                            ADMIN_TOKEN, self.schedule_data('schedule-missing-class', class_id='class-other'))
        self.assert_problem(409, 'teacher_scope', self.store.admin_create_schedule_template,
                            ADMIN_TOKEN, self.schedule_data('schedule-unauthorized', teacher_id='teacher-b'))
        self.store.admin_update_course(ADMIN_TOKEN, 'course-a', dict(
            self.course_data('schedule-course-disable', name='虚构课程', content='虚构课程内容'), active=False))
        self.assert_problem(409, 'course_inactive', self.store.admin_create_schedule_template,
                            ADMIN_TOKEN, self.schedule_data('schedule-inactive-course'))

    def test_schedule_supports_cross_day_and_alternating_teachers_without_rewriting_lessons(self):
        self.store.admin_set_class_teacher(ADMIN_TOKEN, 'class-a', dict(
            teacher_ids=['teacher-a', 'teacher-b'], expected_version=0,
            reason='虚构双教师隔周轮课授权', command_ref='schedule-two-teacher-auth'))
        first = self.store.admin_create_schedule_template(ADMIN_TOKEN, self.schedule_data(
            'schedule-alternate-a', weekday=6, interval_weeks=2, anchor_date='2026-11-07'))
        second = self.store.admin_create_schedule_template(ADMIN_TOKEN, self.schedule_data(
            'schedule-alternate-b', weekday=6, interval_weeks=2, anchor_date='2026-11-14', teacher_id='teacher-b'))
        cross_day = self.store.admin_create_schedule_template(ADMIN_TOKEN, self.schedule_data(
            'schedule-cross-day', weekday=5, anchor_date='2026-11-06', effective_date='2026-11-06',
            start_time='23:00', end_time='00:30', end_day_offset=1))
        self.assertEqual(('teacher-a', '2026-11-07'), (first['teacher_id'], first['anchor_date']))
        self.assertEqual(('teacher-b', '2026-11-14'), (second['teacher_id'], second['anchor_date']))
        self.assertEqual((90, 1), (cross_day['duration_minutes'], cross_day['end_day_offset']))
        lesson = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'schedule-linked-lesson', schedule_id=first['schedule_id']))
        update = self.schedule_data('schedule-after-lesson', weekday=6, interval_weeks=2,
                                    anchor_date='2026-11-07', start_time='16:00', end_time='17:30',
                                    effective_date='2026-12-01', reason='虚构下月调整')
        update.pop('class_id')
        edited = self.store.admin_update_schedule_template(ADMIN_TOKEN, first['schedule_id'], update)
        self.assertEqual((1, False, False), (edited['linked_lesson_count'], edited['existing_lessons_changed'],
                                             edited['balance_changed']))
        self.assertEqual((1100, 1200, 'teacher-a'), tuple(self.read(
            'SELECT starts_at,ends_at,user_id FROM lessons JOIN lesson_teachers ON lessons.org_id=lesson_teachers.org_id AND lessons.id=lesson_teachers.lesson_id WHERE lessons.id=%s',
            (lesson['lesson_id'],)).values()))
        self.assert_problem(409, 'schedule_in_use', self.store.admin_delete_schedule_template,
                            ADMIN_TOKEN, first['schedule_id'], dict(reason='虚构删除已引用模板', command_ref='delete-linked'))
        self.assert_problem(409, 'schedule_teacher_conflict', self.store.admin_set_class_teacher,
                            ADMIN_TOKEN, 'class-a', dict(teacher_ids=['teacher-b'], expected_version=1,
                            reason='虚构绕过模板交接', command_ref='schedule-handover-conflict'))
        deleted = self.store.admin_delete_schedule_template(ADMIN_TOKEN, cross_day['schedule_id'],
            dict(reason='虚构删除未使用模板', command_ref='delete-unused-schedule'))
        self.assertTrue(deleted['deleted'])
        repeated = self.store.admin_delete_schedule_template(ADMIN_TOKEN, cross_day['schedule_id'],
            dict(reason='虚构删除未使用模板', command_ref='delete-unused-schedule'))
        self.assertTrue(repeated['duplicate'])
        self.assert_problem(422, 'invalid_schedule_reason', self.store.admin_delete_schedule_template,
                            ADMIN_TOKEN, second['schedule_id'], dict(reason=' ', command_ref='delete-blank-reason'))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM class_schedule_templates')['n'])

    def test_http_admin_schedule_contract_validation_permissions_and_duplicate_status(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        self.assertEqual(200, client.get('/v1/admin/schedule-templates', headers=admin).status_code)
        self.assertEqual(403, client.get('/v1/admin/schedule-templates', headers=teacher).status_code)
        self.assertEqual(401, client.get('/v1/admin/schedule-templates').status_code)
        created = client.post('/v1/admin/schedule-templates', headers=admin, json=self.schedule_data())
        self.assertEqual(201, created.status_code, created.text)
        repeated = client.post('/v1/admin/schedule-templates', headers=admin, json=self.schedule_data())
        self.assertEqual(200, repeated.status_code, repeated.text)
        self.assertEqual(created.json()['schedule_id'], repeated.json()['schedule_id'])
        schedule_id = created.json()['schedule_id']
        update = self.schedule_data('schedule-http-update', start_time='16:00', end_time='17:00', duration_minutes=60)
        update.pop('class_id')
        edited = client.put('/v1/admin/schedule-templates/' + schedule_id, headers=admin, json=update)
        self.assertEqual(200, edited.status_code, edited.text)
        self.assertEqual('16:00', edited.json()['start_time'])
        for payload in (self.schedule_data('schedule-http-extra', unexpected=True),
                        self.schedule_data('schedule-http-time', start_time='bad'),
                        self.schedule_data('schedule-http-duration', duration_minutes=721),
                        self.schedule_data('schedule-http-bool', weekday=True)):
            self.assertEqual(422, client.post('/v1/admin/schedule-templates', headers=admin, json=payload).status_code)
        self.assertEqual(422, client.put('/v1/admin/schedule-templates/' + schedule_id, headers=admin,
                                        json=dict(update, class_id='class-b')).status_code)
        self.assertEqual(403, client.put('/v1/admin/schedule-templates/' + schedule_id, headers=teacher,
                                        json=dict(update, command_ref='schedule-http-forbidden')).status_code)
        self.assertEqual(404, client.put('/v1/admin/schedule-templates/missing', headers=admin,
                                        json=dict(update, command_ref='schedule-http-missing')).status_code)
        self.assertEqual(409, client.post('/v1/admin/schedule-templates', headers=admin,
                                         json=self.schedule_data('schedule-http-conflict', start_time='16:00',
                                                                 end_time='17:00', duration_minutes=60)).status_code)
        deleted = client.post('/v1/admin/schedule-templates/' + schedule_id + '/delete', headers=admin,
                              json=dict(reason='虚构网页删除模板', command_ref='schedule-http-delete'))
        self.assertEqual(200, deleted.status_code, deleted.text)
        self.assertTrue(deleted.json()['deleted'])
        self.assertEqual(200, client.post('/v1/admin/schedule-templates/' + schedule_id + '/delete', headers=admin,
                                         json=dict(reason='虚构网页删除模板', command_ref='schedule-http-delete')).status_code)
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM api_commands')['n'])

    @staticmethod
    def class_data(command='class-command', **changes):
        data = dict(name='虚构新班', course_id='course-a', reason='虚构建班原因', command_ref=command)
        data.update(changes)
        return data

    @staticmethod
    def student_update_data(command='student-update-command', **changes):
        data = dict(class_ids=['class-b'], name='虚构学生甲', external_ref='fiction-a', active=True,
                    expected_version=0, reason='虚构转班核对', command_ref=command)
        data.update(changes)
        return data

    def test_class_preview_detects_future_conflicts_without_writing(self):
        schedule = dict(teacher_id='teacher-a', second_teacher_id='teacher-b', mode='alternating',
                        first_date='1970-01-10',start_time='09:00',end_time='10:30',interval_weeks=1)
        data = self.class_data(schedule=schedule)
        preview = self.store.preview_class_schedule
        self.assert_problem(403,'admin_required',preview,USER_TOKEN,data)
        items = preview(ADMIN_TOKEN,data)['items']
        self.assertEqual(['1970-01-10','1970-01-17','1970-01-24','1970-01-31'],[r['date'] for r in items])
        self.assertNotEqual(items[0]['teachers'],items[1]['teachers'])
        self.assertEqual(items[0]['teachers'],items[2]['teachers'])
        joint = dict(data,schedule=dict(schedule,mode='joint',interval_weeks=2))
        self.assertEqual([2,2],[len(r['teachers']) for r in preview(ADMIN_TOKEN,joint)['items']])
        self.assertEqual(0,self.read('SELECT count(*) n FROM class_schedule_templates')['n'])
        future = dict(schedule,first_date='1970-01-24',mode='single')
        future.pop('second_teacher_id')
        self.store.admin_create_class(ADMIN_TOKEN,self.class_data('later',schedule=future,name='另一个班'))
        self.assertEqual([False,False,True,False],[bool(r['conflicts']) for r in preview(ADMIN_TOKEN,data)['items']])
        self.assert_problem(409,'teacher_time_conflict',self.store.admin_create_class,ADMIN_TOKEN,data)
        self.assertEqual(1,self.read('SELECT count(*) n FROM class_schedule_templates')['n'])

    def test_owner_overview_excludes_other_roles_and_separates_months(self):
        north,south,campus,other,reviewer = self.permission_fixture()
        overview = self.store.owner_campus_overview
        for token in (USER_TOKEN,campus,reviewer):
            self.assert_problem(403,'owner_required',overview,token)
        self.store.admin_renewal(campus,self.renewal_data())
        result = overview(ADMIN_TOKEN)
        self.assertEqual(('1970-01','1969-12'),(result['month'],result['previous']))
        self.assertEqual(4,len(result['items']))
        current = next(r for r in result['items'] if r['id']==north and r['current_period'])
        self.assertEqual(256000,current['renewed'])
        self.assertEqual(256000,sum(r['renewed'] for r in result['items']))
        self.assertEqual(self.store.admin_monthly_report(campus)['overall']['renewal_amount_cents'],current['renewed'])

    def test_low_hours_followups_scoped_and_retried(self):
        north,south,campus,other,_ = self.permission_fixture()
        follow = self.store.low_hours_followups
        item = follow(USER_TOKEN,'teacher')['items'][0]
        self.assertEqual('student-a',item['student_id'])
        data = dict(student_id='student-a',class_id='class-a',teacher_id='teacher-a',
                    balance_revision=item['balance_revision'],state='callback',next_date='1970-01-01',
                    note='下次回访',command_ref='low-first')
        self.assert_problem(403,'teacher_required',follow,campus,'teacher')
        self.assert_problem(404,'followup_scope',follow,other,'campus',data)
        self.assert_problem(422,'followup_teacher',follow,USER_TOKEN,'teacher',dict(data,teacher_id='teacher-b'))
        self.assert_problem(422,'followup_date',follow,USER_TOKEN,'teacher',dict(data,next_date='1969-12-31'))
        saved = follow(USER_TOKEN,'teacher',data)
        self.assertTrue(follow(USER_TOKEN,'teacher',data)['duplicate'])
        self.assertTrue(follow(USER_TOKEN,'teacher')['items'][0]['history'][0]['due'])
        self.assertEqual('下次回访', follow(campus,'campus')['items'][0]['history'][0]['note'])
        self.assert_problem(409,'followup_changed',follow,campus,'campus',dict(data,command_ref='stale'))
        follow(campus,'campus',dict(data,command_ref='later',state='declined',next_date=None,previous_id=saved['id']))
        hist = follow(USER_TOKEN,'teacher')['items'][0]['history']
        self.assertEqual(['declined','callback'],[r['state'] for r in hist])
        self.assertFalse(any(r['due'] for r in hist))
        self.assertEqual(10,self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_renewal_closes_followup_and_preserves_history(self):
        follow = self.store.low_hours_followups
        data = dict(student_id='student-a',class_id='class-a',teacher_id='teacher-a',balance_revision=1,
                    state='callback',next_date='1970-01-01',command_ref='before-renew')
        follow(USER_TOKEN,'teacher',data)
        renewed = self.store.admin_renewal(ADMIN_TOKEN,self.renewal_data())
        self.assertEqual([],follow(USER_TOKEN,'teacher')['items'])
        self.assert_problem(409,'followup_balance',follow,USER_TOKEN,'teacher',dict(data,command_ref='outdated'))
        self.assertEqual(renewed['renewal_id'],self.read('SELECT renewal_id FROM low_hours_followups')['renewal_id'])
        self.store.regular_charge_units = 100
        entry = follow(USER_TOKEN,'teacher')['items'][0]['history'][0]
        self.assertFalse(entry['due'])
        self.assertTrue(entry['closed_at'])

    def test_new_class_schedules_lessons_and_reschedule_does_not_recreate_original_slot(self):
        data = self.class_data(schedule={'teacher_id': 'teacher-a', 'first_date': '1970-01-03',
                                         'start_time': '09:00', 'end_time': '10:30', 'interval_weeks': 1})
        invalid = dict(data, schedule=dict(data['schedule'], end_time='08:00'))
        self.assert_problem(422, 'invalid_class_schedule', self.store.admin_create_class, ADMIN_TOKEN, invalid)
        class_id = self.store.admin_create_class(ADMIN_TOKEN, data)['class_id']
        self.assertTrue(self.store.admin_create_class(ADMIN_TOKEN, data)['duplicate'])
        first, = self.store.teacher_lessons(USER_TOKEN, '1970-01-03')['items']
        following, = self.store.teacher_lessons(USER_TOKEN, '1970-01-10')['items']
        self.assertEqual(class_id, first['class_id'])
        new_start = int(datetime.fromisoformat('1970-01-04T09:00:00+08:00').timestamp())
        self.store.admin_reschedule_lesson(ADMIN_TOKEN, first['id'],
                                           self.reschedule_data(starts_at=new_start, ends_at=new_start + 5400))
        self.store.extend_regular_schedule()
        self.assertEqual([], self.store.teacher_lessons(USER_TOKEN, '1970-01-03')['items'])
        self.assertEqual([first['id']], [row['id'] for row in self.store.teacher_lessons(USER_TOKEN, '1970-01-04')['items']])
        self.assertEqual([following['id']], [row['id'] for row in self.store.teacher_lessons(USER_TOKEN, '1970-01-10')['items']])
        self.assertEqual(1, len(self.store.teacher_lessons(USER_TOKEN, '1970-01-17')['items']))
        self.assertEqual([], self.store.teacher_lessons(OTHER_USER_TOKEN, '1970-01-17')['items'])

    def test_joint_class_shares_attendance_and_pays_each_teacher_the_full_rate(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        _, _, admin, _, _ = self.permission_fixture()
        data = self.class_data(schedule=dict(teacher_id='teacher-a', second_teacher_id='teacher-b',
                               mode='joint', first_date='1970-01-24', start_time='09:00', end_time='10:30'))
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        headers = {'Authorization': 'Bearer ' + admin}
        rejected = client.post('/v1/admin/classes', headers=headers, json=data)
        self.assertEqual(403, rejected.status_code, rejected.text)
        duplicate_teacher = dict(data, schedule=dict(data['schedule'], second_teacher_id='teacher-a'))
        rejected = client.post('/v1/admin/classes', headers=headers, json=duplicate_teacher)
        self.assertEqual(422, rejected.status_code, rejected.text)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE teacher_campuses SET campus_id=(SELECT campus_id FROM teacher_campuses "
                       "WHERE user_id='teacher-a') WHERE user_id='teacher-b'")
            db.execute("UPDATE auth_sessions SET expires_at=4000000")
        response = client.post('/v1/admin/classes', headers=headers, json=data)
        self.assertEqual(201, response.status_code, response.text)
        created = response.json()
        self.assertEqual(['teacher-a', 'teacher-b'], created['teacher_ids'])
        self.assertTrue(client.post('/v1/admin/classes', headers=headers, json=data).json()['duplicate'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO student_class_enrollments VALUES "
                       "('joint-roster','org-fiction','student-a',%s,1000,NULL,0)", (created['class_id'],))
            db.execute("INSERT INTO course_teaching_fee_rates VALUES('org-fiction','course-a',1,1,625)")
        # After the initial window, let the second teacher's own calendar generate the next class.
        second, = self.store.teacher_lessons(OTHER_USER_TOKEN, '1970-02-07')['items']
        first, = self.store.teacher_lessons(USER_TOKEN, '1970-02-07')['items']
        self.assertEqual((first['id'], 1), (second['id'], second['expected_count']))
        lesson_id = first['id']
        self.assertEqual('student-a', self.store.teacher_lesson(OTHER_USER_TOKEN, lesson_id)['students'][0]['student_id'])
        self.store.clock = lambda: first['ends_at'] + 1
        applied = self.store.teacher_correction(OTHER_USER_TOKEN, lesson_id, 'makeup', correction('joint-sign-in'))
        self.assertEqual(9, applied['balance_units'])
        self.assert_problem(409, 'attendance_conflict', self.store.teacher_correction,
                            USER_TOKEN, lesson_id, 'makeup', correction('joint-duplicate'))
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        for token in (USER_TOKEN, OTHER_USER_TOKEN):
            fees = self.store.teaching_fees(token, 'week')
            paid, = fees['items'][0]['lessons']
            self.assertEqual((lesson_id, 625, 625), (paid['id'], paid['total_cents'], fees['total_cents']))
        self.assertEqual(1250, self.store.teaching_fees(admin, 'week', administrator=True)['total_cents'])
        self.assertEqual(1, self.store.admin_weekly_report(admin)['overall']['arrived_count'])

        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO lesson_teacher_fee_overrides
                (org_id,lesson_id,user_id,rate_cents,reason,set_by,updated_at)
                VALUES('org-fiction',%s,'teacher-a',300,'One lesson rate','teacher-b',%s)""",
                (lesson_id, self.store.clock()))
        for period in ('week', 'month'):
            for token, rate in ((USER_TOKEN, 300), (OTHER_USER_TOKEN, 625)):
                fees = self.store.teaching_fees(token, period)
                paid, = (row for row in fees['items'][0]['lessons'] if row['id'] == lesson_id)
                self.assertEqual((rate, rate, 1), (paid['rate_cents'], paid['total_cents'], paid['arrived_count']))
        self.assertEqual(925, self.store.teaching_fees(admin, 'week', administrator=True)['total_cents'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_alternating_class_has_one_teacher_per_week_and_full_fee_for_that_teacher(self):
        data = self.class_data(schedule=dict(teacher_id='teacher-a', second_teacher_id='teacher-b',
                               mode='alternating', first_date='1970-01-10', start_time='09:00',
                               end_time='10:30', interval_weeks=1))
        created = self.store.admin_create_class(ADMIN_TOKEN, data)
        self.assertEqual(2, len(created['schedule_ids']))
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO student_class_enrollments VALUES "
                       "('rotation-roster','org-fiction','student-a',%s,1000,NULL,0)", (created['class_id'],))
            db.execute("UPDATE auth_sessions SET expires_at=4000000")
        for day, teacher, other in (('1970-01-24', USER_TOKEN, OTHER_USER_TOKEN),
                                    ('1970-01-31', OTHER_USER_TOKEN, USER_TOKEN)):
            lesson, = self.store.teacher_lessons(teacher, day)['items']
            self.assertEqual(created['class_id'], lesson['class_id'])
            self.assertEqual([], self.store.teacher_lessons(other, day)['items'])
            self.assert_problem(403, 'lesson_scope', self.store.teacher_lesson, other, lesson['id'])
            self.store.clock = lambda: lesson['ends_at'] + 1
            self.store.teacher_correction(teacher, lesson['id'], 'makeup', correction('rotation-sign-in-' + day))
            self.assertEqual(300, self.store.teaching_fees(teacher, 'week')['total_cents'])
            self.assertEqual(0, self.store.teaching_fees(other, 'week')['total_cents'])

    def test_joint_class_keeps_second_teacher_when_handing_over_or_substituting(self):
        created = self.store.admin_create_class(ADMIN_TOKEN, self.class_data(schedule=dict(
            teacher_id='teacher-a', second_teacher_id='teacher-b', mode='joint',
            first_date='1970-01-10', start_time='09:00', end_time='10:30', interval_weeks=1)))
        handover = dict(teacher_ids=['teacher-a'], expected_version=0,
                        reason='虚构任课复核', command_ref='joint-teacher-handover')
        self.assert_problem(409, 'schedule_teacher_conflict', self.store.admin_set_class_teacher,
                            ADMIN_TOKEN, created['class_id'], handover)
        self.store.admin_set_class_teacher(ADMIN_TOKEN, created['class_id'],
                                           dict(handover, teacher_ids=['teacher-a', 'teacher-b']))
        lesson, = self.store.admin_lessons(ADMIN_TOKEN, '1970-01-10')['items']
        self.assertEqual({'teacher-a', 'teacher-b'}, set(lesson['original_teacher_ids']))
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO users VALUES
                ('teacher-c','org-fiction','fiction-teacher-c','虚构代课教师',TRUE,1,FALSE);
                INSERT INTO roles VALUES('org-fiction','teacher-c','teacher');""")
        substitution = dict(teacher_id='teacher-c', replaced_teacher_id='teacher-a', expected_version=0,
                            reason='虚构临时代课', command_ref='joint-substitution')
        substituted = self.store.admin_substitute_lesson(ADMIN_TOKEN, lesson['id'], substitution)
        for primary in ('teacher-c', 'teacher-a'):
            if primary == 'teacher-a':
                self.store.admin_substitute_lesson(ADMIN_TOKEN, lesson['id'], dict(
                    substitution, teacher_id=None, expected_version=substituted['version'],
                    command_ref='joint-substitution-restored'))
            actual = self.read('''SELECT array_agg(user_id ORDER BY user_id) AS ids
                FROM effective_lesson_teachers WHERE lesson_id=%s''', (lesson['id'],))
            self.assertEqual(sorted([primary, 'teacher-b']), actual['ids'])

    def test_joint_substitute_can_change_slot_restore_and_reject_stale_choices(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("""UPDATE lessons SET starts_at=2000,ends_at=7400 WHERE id='lesson-a';
                INSERT INTO lesson_teachers VALUES ('org-fiction','lesson-a','teacher-b','虚构教师乙',TRUE);
                INSERT INTO teacher_classes VALUES ('org-fiction','teacher-b','class-a');
                INSERT INTO users VALUES ('teacher-c','org-fiction','fiction-teacher-c','虚构教师丙',TRUE,1,FALSE);
                INSERT INTO roles VALUES('org-fiction','teacher-c','teacher');""")
        data = dict(teacher_id='teacher-c',replaced_teacher_id='teacher-b',expected_version=0,
                    reason='共同授课老师请假',command_ref='replace-co')
        change = self.store.admin_substitute_lesson
        args = (ADMIN_TOKEN,'lesson-a')
        self.assert_problem(409,'replacement_required',change,*args,dict(data,replaced_teacher_id=None))
        self.assert_problem(409,'replacement_changed',change,*args,dict(data,replaced_teacher_id='wrong'))
        first = change(*args,data)
        self.assertEqual('teacher-b',first['replaced_teacher_id'])
        handover = dict(teacher_ids=['teacher-a'], expected_version=0,
                        reason='保留单节代课安排', command_ref='handover-after-substitution')
        self.assert_problem(409,'handover_substitute_conflict',self.store.admin_set_class_teacher,
                            ADMIN_TOKEN,'class-a',handover)
        retained = self.store.admin_set_class_teacher(ADMIN_TOKEN,'class-a',
                                                       dict(handover,teacher_ids=['teacher-a','teacher-b']))
        self.assertEqual(['lesson-a'],retained['retained_substitution_lesson_ids'])
        self.assertTrue(change(*args,data)['duplicate'])
        self.assertEqual('student-a',self.store.teacher_lesson(USER_TOKEN,'lesson-a')['students'][0]['student_id'])
        self.assert_problem(403,'lesson_scope',self.store.teacher_lesson,OTHER_USER_TOKEN,'lesson-a')
        self.assert_problem(409,'lesson_changed',change,*args,dict(data,command_ref='stale-slot'))
        next_slot = dict(data,replaced_teacher_id='teacher-a',command_ref='switch-slot',expected_version=1)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=3000,ends_at=8000 WHERE id='lesson-b'")
        self.assert_problem(409,'teacher_time_conflict',change,*args,next_slot)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=7400,ends_at=9800 WHERE id='lesson-b'")
        self.assertEqual('teacher-a',change(*args,next_slot)['replaced_teacher_id'])
        self.assert_problem(403,'lesson_scope',self.store.teacher_lesson,USER_TOKEN,'lesson-a')
        change(*args,dict(data,teacher_id=None,replaced_teacher_id=None,expected_version=2,command_ref='restore-both'))
        self.assertEqual(['teacher-a','teacher-b'],self.read("""SELECT array_agg(user_id ORDER BY user_id) AS ids
            FROM effective_lesson_teachers WHERE lesson_id='lesson-a'""")['ids'])

    def test_cross_campus_replaces_second_teacher_only_and_pays_actual_pair(self):
        north,_,host,other,reviewer = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("""UPDATE lessons SET starts_at=2000,ends_at=7400 WHERE id='lesson-a';
                INSERT INTO users VALUES ('teacher-c','org-fiction','fiction-teacher-c','虚构教师丙',TRUE,1,FALSE);
                INSERT INTO roles VALUES ('org-fiction','teacher-c','teacher');
                INSERT INTO lesson_teachers VALUES ('org-fiction','lesson-a','teacher-c','虚构教师丙',TRUE);
                INSERT INTO teacher_classes VALUES ('org-fiction','teacher-c','class-a');""")
            db.execute("INSERT INTO teacher_campuses VALUES('org-fiction','teacher-c',%s)",(north,))
        data = dict(teacher_id='teacher-b',replaced_teacher_id='teacher-c',expected_version=0,
                    reason='跨校区代课',command_ref='cross-second')
        requested = self.store.request_cross_campus_lesson(host,'lesson-a',data)
        review = self.store.cross_campus_lesson_requests(other)['items'][0]
        self.assertEqual('虚构教师丙',review['replaced_teacher_name'])
        self.assert_problem(403,'lesson_scope',self.store.teacher_lesson,OTHER_USER_TOKEN,'lesson-a')
        self.store.decide_cross_campus_lesson(other,requested['id'],dict(action='approved',reason='已确认'))
        self.assertTrue(self.store.cross_campus_lesson_requests(host)['items'][0]['decider_name'])
        item = next(x for x in self.store.admin_lessons(host,'1970-01-01')['items'] if x['id']=='lesson-a')
        self.assertEqual('teacher-c',item['replaced_teacher_id'])
        self.assertEqual(['teacher-a','teacher-c'],[t['id'] for t in item['original_teachers']])
        self.store.clock = lambda:7500
        self.store.teacher_correction(OTHER_USER_TOKEN,'lesson-a','makeup',correction('second-checkin'))
        rows = self.store.staff_performance(reviewer,'week','1970-01-01')['items']
        self.assertEqual({'teacher-a':300,'teacher-b':300},
                         {r['id']:l['total_cents'] for r in rows for l in r['lessons'] if l['id']=='lesson-a'})

    def test_shared_teaching_upgrade_keeps_existing_lesson_assignments(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("""DROP VIEW effective_lesson_teachers;
                ALTER TABLE lesson_substitutions DROP COLUMN replaced_teacher_id;
                ALTER TABLE cross_campus_lesson_requests DROP COLUMN replaced_teacher_id;
                DELETE FROM schema_migrations WHERE version='runtime-select-substitute-v1';
                ALTER TABLE classes DROP COLUMN joint_teaching;
                ALTER TABLE class_schedule_templates DROP COLUMN co_teacher_id;
                ALTER TABLE lesson_teachers DROP COLUMN is_co_teacher;
                DELETE FROM schema_migrations WHERE version='runtime-shared-teaching-v1';""")
            db.execute("""CREATE VIEW effective_lesson_teachers AS SELECT lt.org_id,lt.lesson_id,lt.user_id,
                FALSE AS is_substitute FROM lesson_teachers lt
                WHERE NOT EXISTS (SELECT 1 FROM lesson_substitutions s
                                  WHERE s.org_id=lt.org_id AND s.lesson_id=lt.lesson_id)
                UNION ALL SELECT org_id,lesson_id,user_id,TRUE FROM lesson_substitutions;
                INSERT INTO lesson_substitutions VALUES('org-fiction','lesson-a','teacher-b');""")
            before = db.execute('SELECT * FROM effective_lesson_teachers ORDER BY lesson_id,user_id').fetchall()
            runtime_schema.upgrade_staff_schema(db)
            runtime_schema.upgrade_staff_schema(db)
            self.assertEqual('ready', runtime_schema.runtime_readiness(db)['status'])
            self.assertEqual(before, db.execute(
                'SELECT * FROM effective_lesson_teachers ORDER BY lesson_id,user_id').fetchall())

    def test_existing_joint_class_creates_manual_lessons_and_template_with_both_teachers(self):
        created = self.store.admin_create_class(ADMIN_TOKEN, self.class_data())
        class_id = created['class_id']
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE classes SET joint_teaching=TRUE WHERE id=%s', (class_id,))
            db.execute("""INSERT INTO student_class_enrollments VALUES
                ('manual-joint-roster','org-fiction','student-a',%s,1000,NULL,0)""", (class_id,))
            db.execute("INSERT INTO course_teaching_fee_rates VALUES('org-fiction','course-a',1,1,100)")
        self.store.admin_set_class_teacher(ADMIN_TOKEN, class_id, dict(
            teacher_ids=['teacher-a','teacher-b'], expected_version=0, reason='虚构共同任课',
            command_ref='manual-joint-teachers'))
        template = self.store.admin_create_schedule_template(ADMIN_TOKEN,
            self.schedule_data('manual-joint-template', class_id=class_id, teacher_id='teacher-b'))
        start = int(datetime.fromisoformat('1970-01-02T09:00:00+08:00').timestamp())
        first = self.store.admin_create_lesson(ADMIN_TOKEN, dict(
            class_id=class_id, teacher_id='teacher-a', starts_at=start, ends_at=start+5400,
            charge_units=1, command_ref='manual-joint-lesson'))
        following = self.store.admin_create_lesson(ADMIN_TOKEN, dict(
            class_id=class_id, teacher_id='teacher-b', schedule_id=template['schedule_id'],
            starts_at=start+86400, ends_at=start+86400+5400, charge_units=1, command_ref='manual-joint-linked'))
        for lesson in (first, following):
            self.assertEqual(1, lesson['roster_count'])
            for token in (USER_TOKEN, OTHER_USER_TOKEN):
                self.assertEqual('student-a', self.store.teacher_lesson(token, lesson['lesson_id'])['students'][0]['student_id'])
        self.store.clock = lambda: first['ends_at'] + 1
        self.store.teacher_correction(USER_TOKEN, first['lesson_id'], 'makeup', correction('manual-joint-arrived'))
        for token in (USER_TOKEN, OTHER_USER_TOKEN):
            result = self.store.teaching_fees(token, 'week')
            self.assertEqual(100, result['total_cents'])

    def test_admin_class_create_edit_is_scoped_versioned_and_idempotent(self):
        data = self.class_data()
        self.assert_problem(403, 'admin_required', self.store.admin_create_class, USER_TOKEN, data)
        created = self.store.admin_create_class(ADMIN_TOKEN, data)
        self.assertEqual((False, 0, 0, []), (created['duplicate'], created['version'],
                                             created['student_count'], created['teacher_ids']))
        duplicate = self.store.admin_create_class(ADMIN_TOKEN, data)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(created['class_id'], duplicate['class_id'])
        update = dict(self.class_data('class-edit-command', name='虚构新班更名'),
                      expected_version=0)
        edited = self.store.admin_update_class(ADMIN_TOKEN, created['class_id'], update)
        self.assertEqual(('虚构新班更名', 1, False, False), tuple(edited[key] for key in (
            'name', 'version', 'balance_changed', 'history_changed')))
        self.assertTrue(self.store.admin_update_class(ADMIN_TOKEN, created['class_id'], update)['duplicate'])
        stale = dict(update, command_ref='class-edit-stale')
        self.assert_problem(409, 'class_changed', self.store.admin_update_class,
                            ADMIN_TOKEN, created['class_id'], stale)
        self.assert_problem(409, 'class_name_conflict', self.store.admin_update_class,
                            ADMIN_TOKEN, created['class_id'], dict(update, command_ref='class-edit-duplicate-name',
                                                                  name='虚构甲班', expected_version=1))
        listed = next(row for row in self.store.admin_classes(ADMIN_TOKEN)['items']
                      if row['id'] == created['class_id'])
        self.assertEqual(('虚构新班更名', '虚构课程', 1, 0, 0), tuple(listed[key] for key in (
            'name', 'course_name', 'version', 'student_count', 'active_student_count')))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_class_created'")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_class_updated'")['n'])

    def test_student_transfer_preserves_history_and_rebuilds_only_pristine_future_rosters(self):
        self.store.tablet_checkin(DEVICE_TOKEN, checkin())
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at) VALUES
                    ('transfer-old','org-fiction','class-a',1100,1200,'scheduled',1),
                    ('transfer-processed','org-fiction','class-a',1200,1300,'scheduled',1),
                    ('transfer-new','org-fiction','class-b',1100,1200,'scheduled',1),
                    ('transfer-empty','org-fiction','class-b',1200,1300,'scheduled',1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-a','transfer-old','student-a',TRUE,1),
                    ('org-fiction','class-a','transfer-processed','student-a',TRUE,1),
                    ('org-fiction','class-b','transfer-new','student-b',TRUE,3);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','transfer-old','student-a','missing',0,NULL,1),
                    ('org-fiction','transfer-processed','student-a','leave',1,NULL,1),
                    ('org-fiction','transfer-new','student-b','missing',0,NULL,1);
                INSERT INTO lesson_charge_rules VALUES('org-fiction','transfer-empty',2,1,1);
                INSERT INTO enrollment_records VALUES
                    ('enroll-history','org-fiction','student-a','class-a',100,'enroll-history-ref','admin-a',1);
            """)
        data = self.student_update_data()
        result = self.store.admin_update_student(ADMIN_TOKEN, 'student-a', data)
        self.assertEqual((False, ['class-a'], ['class-b'], 1, 1, 2, 1, False, False),
                         tuple(result[key] for key in ('duplicate', 'previous_class_ids', 'class_ids',
                               'version', 'removed_future_count', 'added_future_count',
                               'retained_processed_count', 'balance_changed', 'history_changed')))
        self.assertEqual(['transfer-old'], result['removed_future_lesson_ids'])
        self.assertEqual(['transfer-processed'], result['retained_processed_lesson_ids'])
        self.assertEqual({'transfer-new', 'transfer-empty'},
                         {row['lesson_id'] for row in result['added_future_lessons']})
        self.assertEqual(3, next(row['charge_units'] for row in result['added_future_lessons']
                                 if row['lesson_id'] == 'transfer-new'))
        self.assertEqual(2, next(row['charge_units'] for row in result['added_future_lessons']
                                 if row['lesson_id'] == 'transfer-empty'))
        self.assertEqual('class-b', self.read(
            "SELECT class_id FROM student_class_enrollments WHERE student_id='student-a' AND left_at IS NULL")['class_id'])
        self.assertIsNotNone(self.read(
            "SELECT left_at FROM student_class_enrollments WHERE student_id='student-a' AND class_id='class-a'")['left_at'])
        self.assertEqual('class-a', self.read(
            "SELECT class_id FROM lesson_students WHERE lesson_id='lesson-a' AND student_id='student-a'")['class_id'])
        self.assertEqual('class-a', self.read(
            "SELECT class_id FROM lesson_students WHERE lesson_id='transfer-processed' AND student_id='student-a'")['class_id'])
        self.assertEqual('class-a', self.read(
            "SELECT class_id FROM enrollment_records WHERE id='enroll-history'")['class_id'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM lesson_students WHERE lesson_id='transfer-old'")['n'])
        self.assertEqual(('arrived', 1), tuple(self.read(
            "SELECT status,revision FROM attendance_records WHERE lesson_id='lesson-a' AND student_id='student-a'").values()))
        self.assertEqual((9, 2), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        duplicate = self.store.admin_update_student(ADMIN_TOKEN, 'student-a', data)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(result['added_future_count'], duplicate['added_future_count'])
        self.assert_problem(409, 'student_changed', self.store.admin_update_student,
                            ADMIN_TOKEN, 'student-a', self.student_update_data('student-transfer-stale'))
        self.assertEqual(3, self.read("SELECT count(*) AS n FROM lesson_students WHERE student_id='student-a' AND lesson_id LIKE 'transfer-%%'")['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_student_updated'")['n'])

    def test_student_deactivate_and_reactivate_update_future_roster_without_balance_changes(self):
        lesson = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('deactivate-lesson'))
        disabled = self.store.admin_update_student(ADMIN_TOKEN, 'student-a', self.student_update_data(
            'student-disable', class_ids=['class-a'], active=False, reason='虚构停用学籍'))
        self.assertEqual((False, 1, 0, 1), (disabled['active'], disabled['removed_future_count'],
                                            disabled['added_future_count'], disabled['version']))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM lesson_students WHERE lesson_id=%s',
                                      (lesson['lesson_id'],))['n'])
        self.assertEqual('missing', self.read(
            "SELECT status FROM attendance_records WHERE lesson_id='lesson-a' AND student_id='student-a'")['status'])
        restored = self.store.admin_update_student(ADMIN_TOKEN, 'student-a', self.student_update_data(
            'student-reactivate', class_ids=['class-a'], active=True, expected_version=1, reason='虚构恢复学籍'))
        self.assertEqual((True, 1, 2), (restored['active'], restored['added_future_count'], restored['version']))
        roster = self.read('SELECT charge_units,expected FROM lesson_students WHERE lesson_id=%s AND student_id=%s',
                           (lesson['lesson_id'], 'student-a'))
        self.assertEqual((2, True), tuple(roster.values()))
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    def handover_fixture(self):
        north, _, campus, other, reviewer = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE teacher_campuses SET campus_id=%s WHERE user_id='teacher-b'", (north,))
            db.execute("UPDATE auth_sessions SET expires_at=4000000")
            db.execute("UPDATE lessons SET starts_at=60000,ends_at=65400 WHERE id='lesson-a'")
        item = next(row for row in self.store.admin_classes(campus)['items'] if row['id']=='class-a')
        return campus, other, reviewer, dict(outgoing_id='teacher-a',incoming_id='teacher-b',
                                              effective_date='1970-01-02',expected_version=item['version'])

    def test_handover_activation_cancel_and_conflict(self):
        campus, other, reviewer, data = self.handover_fixture()
        call = self.store.class_handover
        self.assert_problem(404,'campus_scope',call,other,'class-a',data,'preview')
        self.assert_problem(403,'admin_required',call,reviewer,'class-a',data,'preview')
        plan = call(campus,'class-a',data,'preview')
        self.assertIn('lesson-a',plan['changed'])
        payload = dict(data,preview_key=plan['preview_key'],command_ref='job1',reason='调岗')
        job = call(campus,'class-a',payload,'submit')
        self.assertTrue(call(campus,'class-a',payload,'submit')['duplicate'])
        self.assertEqual('pending',job['status'])
        from tests.runtime_permission_checks import ADMIN
        self.assertEqual('待接手班级',self.store.account_handoff(ADMIN,'teacher-b')['handovers'][0]['kind'])
        self.assertEqual(job['handover_id'],self.store.admin_classes(campus)['items'][0]['handover']['id'])
        self.assertEqual('teacher-a',self.read("SELECT user_id FROM lesson_teachers WHERE lesson_id='lesson-a'")['user_id'])
        cancel = dict(handover_id=job['handover_id'],reason='撤销',command_ref='cancel')
        self.assertEqual('cancelled',call(campus,'class-a',cancel,'cancel')['status'])
        call(campus,'class-a',dict(payload,command_ref='job2'),'submit')
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=60000,ends_at=65400 WHERE id='lesson-b'")
        self.store.clock = lambda: 57601
        self.store.extend_regular_schedule()
        self.assertEqual('blocked',self.read("SELECT status FROM class_handovers WHERE status<>'cancelled'")['status'])
        self.assertEqual('teacher-a',self.read("SELECT user_id FROM lesson_teachers WHERE lesson_id='lesson-a'")['user_id'])

    def test_handover_retains_changed_attendance_and_rejects_stale_preview(self):
        campus, _, _, data = self.handover_fixture()
        call = self.store.class_handover
        plan = call(campus,'class-a',data,'preview')
        payload = dict(data,preview_key=plan['preview_key'],command_ref='job1',reason='调岗')
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE attendance_records SET revision=1 WHERE lesson_id='lesson-a'")
        self.assert_problem(409,'handover_changed',call,campus,'class-a',payload,'submit')
        updated = call(campus,'class-a',data,'preview')
        self.assertEqual('已有考勤处理',updated['items'][0]['retain_reason'])
        call(campus,'class-a',dict(payload,preview_key=updated['preview_key']),'submit')
        self.store.clock = lambda: 57601
        self.store.extend_regular_schedule()
        self.assertEqual('teacher-b',self.read("SELECT user_id FROM teacher_classes WHERE class_id='class-a'")['user_id'])
        self.assertTrue(self.read("SELECT handover_retained FROM lesson_teachers WHERE lesson_id='lesson-a'")['handover_retained'])
        self.assertIn('lesson-a',[l['id'] for l in self.store.teacher_lessons(USER_TOKEN,'1970-01-02')['items']])
        from tests.runtime_permission_checks import ADMIN
        impact = self.store.account_handoff(ADMIN,'teacher-a')
        self.assertEqual('交接保留课次',impact['handovers'][0]['kind'])
        self.assert_problem(409,'teaching_handoff_required',self.store.admin_set_account_status,ADMIN,'teacher-a',
                            self.account_status_data(expected_version=impact['version']))

    def test_handover_joint_replaces_one_teacher_and_template(self):
        campus, _, _, data = self.handover_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO users VALUES ('teacher-c','org-fiction','fiction-teacher-c','虚构教师丙',TRUE,1,FALSE);
                INSERT INTO roles VALUES ('org-fiction','teacher-c','teacher');
                INSERT INTO teacher_campuses SELECT org_id,'teacher-c',campus_id FROM teacher_campuses WHERE user_id='teacher-a'""")
        key = self.store.admin_create_class(campus,self.class_data(schedule=dict(
            teacher_id='teacher-a', second_teacher_id='teacher-b', mode='joint',
            first_date='1970-01-10',start_time='09:00',end_time='10:30',interval_weeks=1)))['class_id']
        data = dict(data,outgoing_id='teacher-b',incoming_id='teacher-c',effective_date='1970-01-01',expected_version=0)
        plan = self.store.class_handover(campus,key,data,'preview')
        self.assertTrue(plan['changed'])
        self.assertEqual(1,len(plan['templates']))
        payload = dict(data,preview_key=plan['preview_key'],command_ref='joint',reason='调岗')
        self.assertEqual('applied',self.store.class_handover(campus,key,payload,'submit')['status'])
        self.assertEqual('teacher-c',self.read("SELECT co_teacher_id FROM class_schedule_templates WHERE class_id=%s",(key,))['co_teacher_id'])
        row, = self.store.admin_lessons(campus,'1970-01-10')['items']
        self.assertEqual({'teacher-a','teacher-c'},set(row['original_teacher_ids']))

    def test_substitute_fee_requires_owner_and_cleared_before_replacement(self):
        from tests.runtime_permission_checks import PASSWORD
        campus, _, _, _ = self.handover_fixture()
        sub = dict(teacher_id='teacher-b',expected_version=0,reason='代课',command_ref='sub')
        version = self.store.admin_substitute_lesson(campus,'lesson-a',sub)['version']
        payload = dict(sub,expected_version=version,command_ref='fee',rate_cents=325)
        fee = self.store.set_substitute_fee
        self.assert_problem(403,'owner_required',fee,campus,'lesson-a',payload)
        self._upgrade_owner_duties_from_legacy()
        owner = self.store.login('', 'fiction-admin-a', PASSWORD, 'owner')['access_token']
        self.assert_problem(409,'lesson_changed',fee,owner,'lesson-a',dict(payload,teacher_id='teacher-a'))
        result = fee(owner,'lesson-a',payload)
        self.assertTrue(fee(owner,'lesson-a',payload)['duplicate'])
        lesson, = self.store.admin_lessons(owner,'1970-01-02')['items']
        self.assertEqual(325,lesson['substitute_rate_cents'])
        with self.store.connect() as db:
            db.execute("UPDATE attendance_records SET status='arrived' WHERE lesson_id='lesson-a'")
            report = self.store._teaching_fee_data(db,'org-fiction',66000,'month','1970-01-02')
            paid, = [row for teacher in report['items'] for row in teacher['lessons'] if row['id']=='lesson-a']
            self.assertEqual('teacher-b',paid['user_id'])
            self.assertGreater(paid['arrived_count'],0)
            self.assertEqual(325*paid['arrived_count'],paid['total_cents'])
            db.rollback()
        self.assertTrue(lesson['substitute_name'])
        restore = dict(sub,teacher_id=None,expected_version=result['version'],command_ref='restore')
        self.assert_problem(409,'substitute_fee_locked',self.store.admin_substitute_lesson,campus,'lesson-a',restore)
        clear = fee(owner,'lesson-a',dict(payload,rate_cents=None,expected_version=result['version'],command_ref='clear'))
        self.store.admin_substitute_lesson(campus,'lesson-a',dict(restore,expected_version=clear['version']))
        self.assertEqual(0,self.read('SELECT count(*) AS n FROM lesson_teacher_fee_overrides')['n'])

    def test_class_teacher_handover_only_updates_pristine_future_lessons(self):
        pristine = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('handover-pristine'))
        processed = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'handover-processed', starts_at=1200, ends_at=1300))
        self.store.teacher_correction(USER_TOKEN, processed['lesson_id'], 'leave', correction('handover-leave'))
        data = dict(teacher_ids=['teacher-b'], expected_version=0,
                    reason='虚构任课交接', command_ref='handover-command')
        result = self.store.admin_set_class_teacher(ADMIN_TOKEN, 'class-a', data)
        self.assertEqual((False, ['teacher-a'], 'teacher-b', 1, 1, 1),
                         tuple(result[key] for key in ('duplicate', 'previous_teacher_ids', 'teacher_id',
                               'future_lessons_updated', 'processed_future_lessons_retained', 'version')))
        self.assertEqual([pristine['lesson_id']], result['updated_future_lesson_ids'])
        self.assertEqual([processed['lesson_id']], result['retained_processed_lesson_ids'])
        self.assertEqual('teacher-a', self.read(
            "SELECT user_id FROM lesson_teachers WHERE lesson_id='lesson-a'")['user_id'])
        self.assertEqual('teacher-b', self.read('SELECT user_id FROM lesson_teachers WHERE lesson_id=%s',
                                                (pristine['lesson_id'],))['user_id'])
        self.assertEqual('teacher-a', self.read('SELECT user_id FROM lesson_teachers WHERE lesson_id=%s',
                                                (processed['lesson_id'],))['user_id'])
        self.assertTrue(self.store.admin_set_class_teacher(ADMIN_TOKEN, 'class-a', data)['duplicate'])
        self.assert_problem(409, 'class_changed', self.store.admin_set_class_teacher,
                            ADMIN_TOKEN, 'class-a', dict(data, command_ref='handover-stale'))
        self.assertEqual(['teacher-b'], self.read(
            "SELECT array_agg(user_id) AS ids FROM teacher_classes WHERE class_id='class-a'")['ids'])
        self.assertEqual('leave', self.read('SELECT status FROM attendance_records WHERE lesson_id=%s',
                                            (processed['lesson_id'],))['status'])
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM balance_ledger WHERE kind<>\'opening\'')['n'])

    def test_http_admin_directory_routes_enforce_scope_validation_and_versions(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        created = client.post('/v1/admin/classes', headers=admin, json=self.class_data('http-class-create'))
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(200, client.post('/v1/admin/classes', headers=admin,
                                         json=self.class_data('http-class-create')).status_code)
        class_id = created.json()['class_id']
        edited = client.put('/v1/admin/classes/' + class_id, headers=admin,
                            json=dict(self.class_data('http-class-edit', name='虚构网页班级'), expected_version=0))
        self.assertEqual(200, edited.status_code, edited.text)
        self.assertEqual(1, edited.json()['version'])
        assigned = client.put('/v1/admin/classes/' + class_id + '/teacher', headers=admin,
                              json=dict(teacher_ids=['teacher-a'], expected_version=1,
                                        reason='虚构网页授权', command_ref='http-class-teacher'))
        self.assertEqual(200, assigned.status_code, assigned.text)
        self.assertEqual('teacher-a', assigned.json()['teacher_id'])
        transferred = client.put('/v1/admin/students/student-a', headers=admin,
                                 json=self.student_update_data('http-student-update', class_ids=[class_id]))
        self.assertEqual(200, transferred.status_code, transferred.text)
        self.assertEqual((class_id, 1), (transferred.json()['class_id'], transferred.json()['version']))
        self.assertEqual(403, client.put('/v1/admin/students/student-a', headers=teacher,
                                         json=self.student_update_data('http-student-denied')).status_code)
        self.assertEqual(403, client.post('/v1/admin/classes', headers=device,
                                         json=self.class_data('http-class-denied')).status_code)
        self.assertEqual(401, client.post('/v1/admin/classes', json=self.class_data('http-class-anonymous')).status_code)
        self.assertEqual(422, client.post('/v1/admin/classes', headers=admin,
                                         json=dict(self.class_data('http-class-extra'), unexpected=True)).status_code)
        self.assertEqual(409, client.put('/v1/admin/classes/' + class_id, headers=admin,
                                         json=dict(self.class_data('http-class-stale'), expected_version=0)).status_code)
        self.assertEqual('class-a', self.read(
            "SELECT class_id FROM lesson_students WHERE lesson_id='lesson-a' AND student_id='student-a'")['class_id'])
        self.assertEqual((10, 1), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(200, client.get('/admin-directory.js').status_code)

    def test_admin_face_profile_is_encrypted_scoped_replaceable_and_idempotent(self):
        self.store.face_key = FACE_KEY
        data = face_profile()
        self.assert_problem(403, 'admin_required', self.store.admin_face_profile,
                            USER_TOKEN, 'student-a', data)
        first = self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', data)
        self.assertEqual((3, 0, False), (first['sample_count'], first['replaced_profiles'], first['duplicate']))
        duplicate = self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', data)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(first['profile_id'], duplicate['profile_id'])
        stored = self.read("SELECT descriptor_ciphertext FROM face_profiles WHERE student_id='student-a'")
        self.assertNotIn(b'descriptors', bytes(stored['descriptor_ciphertext']))
        replacement = self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile('face-profile-2'))
        self.assertEqual(1, replacement['replaced_profiles'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM face_profiles WHERE student_id='student-a'")['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM face_profiles WHERE student_id='student-a' AND active=TRUE")['n'])
        student = next(row for row in self.store.admin_students(ADMIN_TOKEN)['items'] if row['id'] == 'student-a')
        self.assertTrue(student['face_registered'])
        self.assertEqual('sface-int8bq-v1', student['face_model_version'])

    def test_tablet_face_profiles_decrypt_only_authorized_active_profiles(self):
        self.store.face_key = FACE_KEY
        first = self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-b', face_profile('face-profile-outside'))
        audits = self.read('SELECT count(*) AS n FROM audit_log')['n']
        result = self.store.tablet_face_profiles(DEVICE_TOKEN)
        self.assertEqual(('org-fiction', 'device-a', 'generation-a', 2),
                         (result['org_id'], result['device_id'], result['generation'], result['protocol']))
        self.assertEqual(['student-a'], [row['student_id'] for row in result['items']])
        item = result['items'][0]
        self.assertEqual({'profile_id', 'student_id', 'model_version', 'descriptors'}, set(item))
        self.assertEqual(first['profile_id'], item['profile_id'])
        self.assertEqual(face_frames(), item['descriptors'])
        self.assertNotIn('descriptor_ciphertext', item)
        self.assertNotIn('consent_ref', item)
        self.assertEqual(audits, self.read('SELECT count(*) AS n FROM audit_log')['n'])
        replacement = self.store.admin_face_profile(
            ADMIN_TOKEN, 'student-a', face_profile('face-profile-2', face_frames(1)))
        refreshed = self.store.tablet_face_profiles(DEVICE_TOKEN)
        self.assertEqual(1, len(refreshed['items']))
        self.assertEqual(replacement['profile_id'], refreshed['items'][0]['profile_id'])
        self.assertEqual(face_frames(1), refreshed['items'][0]['descriptors'])
        self.assert_problem(403, 'device_required', self.store.tablet_face_profiles, USER_TOKEN)

    def test_http_paused_web_face_preserves_tablet_profile_access(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True, face_key=FACE_KEY))
        path = '/v1/tablet/face-profiles'
        self.assertEqual(401, client.get(path).status_code)
        self.assertEqual(403, client.get(path, headers={'Authorization': 'Bearer ' + USER_TOKEN}).status_code)
        empty = client.get(path, headers={'Authorization': 'Bearer ' + DEVICE_TOKEN})
        self.assertEqual(200, empty.status_code, empty.text)
        self.assertEqual([], empty.json()['items'])
        self.store.face_key = FACE_KEY
        created = self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile('tablet-http-face'))
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        self.assertIs(client.get('/v1/me', headers=teacher).json()['web_face_enabled'], False)
        blocked = client.put('/v1/admin/students/student-a/face-profile', headers=admin,
                             json=face_profile('blocked-face', face_frames(1)))
        self.assertEqual((403, 'web_face_paused'), (blocked.status_code, blocked.json()['error']['code']))
        blocked = client.post('/v1/teacher/lessons/lesson-a/face-checkin', headers=teacher, json=face_checkin())
        self.assertEqual((403, 'web_face_paused'), (blocked.status_code, blocked.json()['error']['code']))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        downloaded = client.get(path, headers={'Authorization': 'Bearer ' + DEVICE_TOKEN})
        self.assertEqual(200, downloaded.status_code, downloaded.text)
        self.assertEqual(created['profile_id'], downloaded.json()['items'][0]['profile_id'])
        self.assertEqual(face_frames(), downloaded.json()['items'][0]['descriptors'])

    def test_tablet_face_profiles_empty_without_key_and_existing_profile_requires_key(self):
        self.assertEqual([], self.store.tablet_face_profiles(DEVICE_TOKEN)['items'])
        self.store.face_key = FACE_KEY
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        self.store.face_key = None
        self.assert_problem(503, 'face_not_configured', self.store.tablet_face_profiles, DEVICE_TOKEN)

    def test_tablet_face_profiles_corrupt_ciphertext_never_returns_partial_items(self):
        self.store.face_key = FACE_KEY
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE face_profiles SET descriptor_ciphertext=%s WHERE student_id='student-a'",
                               (b'corrupted',))
        self.assert_problem(409, 'face_profile_invalid', self.store.tablet_face_profiles, DEVICE_TOKEN)

    def test_teacher_face_checkin_uses_shared_attendance_and_debits_once(self):
        self.store.face_key = FACE_KEY
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        result = self.store.teacher_face_checkin(USER_TOKEN, 'lesson-a', face_checkin())
        self.assertEqual(('student-a', '虚构学生甲', 'arrived', 1, 2, 9),
                         (result['student_id'], result['student_name'], result['status'],
                          result['attendance_revision'], result['balance_revision'], result['balance_units']))
        duplicate = self.store.teacher_face_checkin(USER_TOKEN, 'lesson-a', face_checkin())
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(result['event_id'], duplicate['event_id'])
        self.assertEqual('web_face_checkin', self.read("SELECT kind FROM attendance_events WHERE lesson_id='lesson-a'")['kind'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assert_problem(403, 'lesson_scope', self.store.teacher_face_checkin,
                            OTHER_USER_TOKEN, 'lesson-a', face_checkin('web-face-outside'))
        self.assert_problem(403, 'user_required', self.store.teacher_face_checkin,
                            DEVICE_TOKEN, 'lesson-a', face_checkin('web-face-device'))

    def test_face_unknown_future_and_cancelled_lessons_do_not_change_attendance(self):
        self.store.face_key = FACE_KEY
        self.assert_problem(409, 'face_profile_missing', self.store.teacher_face_checkin,
                            USER_TOKEN, 'lesson-a', face_checkin('web-face-no-profiles'))
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        self.assert_problem(409, 'face_not_recognized', self.store.teacher_face_checkin,
                            USER_TOKEN, 'lesson-a', face_checkin('web-face-unknown', face_frames(1)))
        self.store.clock = lambda: 100 - 30 * 60 - 1
        self.assert_problem(409, 'future_checkin', self.store.teacher_face_checkin,
                            USER_TOKEN, 'lesson-a', face_checkin('web-face-future'))
        self.store.clock = lambda: 1000
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE lessons SET state='cancelled' WHERE id='lesson-a'")
        self.assert_problem(409, 'lesson_unavailable', self.store.teacher_face_checkin,
                            USER_TOKEN, 'lesson-a', face_checkin('web-face-cancelled'))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_teacher_checkin_and_enrollment_open_thirty_minutes_before_the_regular_lesson(self):
        starts = int(datetime.fromisoformat('2026-12-12T08:30:00+08:00').timestamp())
        midnight = int(datetime.fromisoformat('2026-12-13T00:00:00+08:00').timestamp())
        opens = starts - 1800
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE lessons SET starts_at=%s,ends_at=%s WHERE id='lesson-a'", (starts, starts + 5400))
            connection.execute('UPDATE auth_sessions SET expires_at=%s', (midnight + 3600,))
        self.store.face_key = FACE_KEY
        profile = dict(face_profile(), student_id='student-a', identity_confirmed=True)
        self.store.clock = lambda: opens - 1
        lesson = self.store.teacher_lesson(USER_TOKEN, 'lesson-a')['lesson']
        self.assertEqual((opens, midnight), (lesson['checkin_opens_at'], lesson['checkin_closes_at']))
        self.assert_problem(409, 'future_checkin', self.store.teacher_face_profile, USER_TOKEN, 'lesson-a', profile)
        self.assert_problem(409, 'future_checkin', self.store.teacher_face_checkin, USER_TOKEN, 'lesson-a', face_checkin())
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.store.clock = lambda: opens
        self.assertEqual('student-a', self.store.teacher_face_profile(USER_TOKEN, 'lesson-a', profile)['student_id'])
        result = self.store.teacher_face_checkin(USER_TOKEN, 'lesson-a', face_checkin())
        self.assertEqual(('arrived', 9), (result['status'], result['balance_units']))
        self.store.clock = lambda: midnight
        self.assert_problem(409, 'lesson_day', self.store.teacher_face_checkin, USER_TOKEN,
                            'lesson-a', face_checkin('face-next-day'))

    def test_flexible_web_face_checkin_retains_its_configured_window(self):
        self.store.face_key = FACE_KEY
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("INSERT INTO lesson_flexible_checkins VALUES ('org-fiction','lesson-a')")
        self.store.clock = lambda: 99
        lesson = self.store.teacher_lesson(USER_TOKEN, 'lesson-a')['lesson']
        self.assertEqual((100, 200), (lesson['checkin_opens_at'], lesson['checkin_closes_at']))
        self.assert_problem(409, 'checkin_window_closed', self.store.teacher_face_checkin, USER_TOKEN,
                            'lesson-a', face_checkin('flexible-too-early'))
        self.store.clock = lambda: 200
        self.assert_problem(409, 'checkin_window_closed', self.store.teacher_face_checkin, USER_TOKEN,
                            'lesson-a', face_checkin('flexible-too-late'))
        self.store.clock = lambda: 100
        self.assertEqual('arrived', self.store.teacher_face_checkin(USER_TOKEN, 'lesson-a', face_checkin())['status'])

    def test_face_checkin_cannot_sign_in_another_registered_student(self):
        self.store.face_key = FACE_KEY
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO students(id,org_id,name,external_ref,active) VALUES('student-c','org-fiction','虚构学生丙','fiction-c',TRUE);
                INSERT INTO student_class_enrollments(id,org_id,student_id,class_id,joined_at,created_at) VALUES('enrollment-c','org-fiction','student-c','class-a',0,0);
                INSERT INTO opening_balances VALUES('org-fiction','student-c',10,'manual_review','fiction-review-c');
                INSERT INTO student_balances VALUES('org-fiction','student-c',10,1,1);
                INSERT INTO lesson_students VALUES('org-fiction','class-a','lesson-a','student-c',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','lesson-a','student-c','missing',0,NULL,1);
            """)
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-c', face_profile('face-profile-c', face_frames(1)))
        self.assert_problem(409, 'face_not_recognized', self.store.teacher_face_checkin,
                            USER_TOKEN, 'lesson-a', face_checkin('web-face-other-student', face_frames(1)))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        result = self.store.teacher_face_checkin(USER_TOKEN, 'lesson-a', face_checkin('web-face-selected'))
        self.assertEqual('student-a', result['student_id'])
        self.assertEqual(('missing', 10), tuple(self.read("""SELECT a.status,b.units FROM attendance_records a
            JOIN student_balances b ON b.org_id=a.org_id AND b.student_id=a.student_id
            WHERE a.student_id='student-c'""").values()))

    def test_teacher_face_enrollment_is_scoped_requires_consent_and_leaves_attendance_open(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True,
                                       face_key=FACE_KEY, web_face_enabled=True))
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        other = {'Authorization': 'Bearer ' + OTHER_USER_TOKEN}
        path = '/v1/teacher/lessons/lesson-a/face-profile'
        payload = dict(face_profile('classroom-enrollment'), student_id='student-a', identity_confirmed=True)
        self.assertFalse(client.get('/v1/teacher/lessons/lesson-a', headers=teacher).json()['students'][0]['face_registered'])
        self.assertEqual(403, client.put(path, headers=other, json=payload).status_code)
        self.assertEqual(404, client.put(path, headers=teacher, json=dict(payload, student_id='student-b')).status_code)
        self.assertEqual(422, client.put(path, headers=teacher, json=dict(payload, identity_confirmed=False)).status_code)
        self.assertEqual(422, client.put(path, headers=teacher, json=dict(payload, consent_ref=' ')).status_code)
        result = client.put(path, headers=teacher, json=payload)
        self.assertEqual(201, result.status_code, result.text)
        self.assertEqual(200, client.put(path, headers=teacher, json=payload).status_code)
        conflict = client.put(path, headers=teacher, json=dict(payload, command_ref='replace-existing'))
        self.assertEqual(409, conflict.status_code)
        self.assertEqual('face_profile_exists', conflict.json()['error']['code'])
        entry = client.get('/v1/teacher/lessons/lesson-a', headers=teacher).json()['students'][0]
        self.assertTrue(entry['face_registered'])
        self.assertEqual(('missing', 10), (entry['status'], entry['balance_units']))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='teacher_face_profile_saved'")['n'])
        result = client.post('/v1/teacher/lessons/lesson-a/face-checkin', headers=teacher, json=face_checkin())
        self.assertEqual(201, result.status_code, result.text)
        self.assertEqual(('student-a', 9), (result.json()['student_id'], result.json()['balance_units']))

    def test_roster_face_enrollment_is_pilot_scoped_and_requires_no_lesson(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        class_id = self.store.admin_create_class(ADMIN_TOKEN, self.class_data())['class_id']
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO teacher_classes VALUES('org-fiction','teacher-a',%s)", (class_id,))
            db.execute("""INSERT INTO student_class_enrollments VALUES
                ('roster-face-test','org-fiction','student-a',%s,0,NULL,0)""", (class_id,))
        with patch.dict('os.environ', {'RUNTIME_ROSTER_FACE_CLASS_IDS': class_id}):
            app = create_app(self.conninfo, lambda: 1000, allow_test_client=True,
                             face_key=FACE_KEY, web_face_enabled=True)
        client = TestClient(app)
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        other = {'Authorization': 'Bearer ' + OTHER_USER_TOKEN}
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        path = '/v1/teacher/students/student-a/face-profile'
        roster = client.get('/v1/teacher/students', headers=teacher).json()
        self.assertEqual([class_id], [item['id'] for item in roster['classes'] if item['can_enroll_face']])
        self.assertFalse(next(item for item in roster['items'] if item['class_id']==class_id)['face_registered'])
        payload = dict(face_profile('roster-enrollment'), class_id=class_id, identity_confirmed=True)
        self.assertEqual(401, client.put(path, json=payload).status_code)
        self.assertEqual(403, client.put(path, headers=admin, json=payload).status_code)
        self.assertEqual(404, client.put(path, headers=other, json=payload).status_code)
        self.assertEqual(404, client.put(path.replace('student-a','student-b'), headers=teacher, json=payload).status_code)
        closed = client.put(path, headers=teacher, json=dict(payload, class_id='class-a'))
        self.assertEqual(403, closed.status_code)
        self.assertEqual('teacher_roster_face_closed', closed.json()['error']['code'])
        self.assertEqual(422, client.put(path, headers=teacher, json=dict(payload, identity_confirmed=False)).status_code)
        self.assertEqual(422, client.put(path, headers=teacher, json=dict(payload, consent_ref=' ')).status_code)
        saved = client.put(path, headers=teacher, json=payload)
        self.assertEqual(201, saved.status_code, saved.text)
        retry = client.put(path, headers=teacher, json=payload)
        self.assertEqual(200, retry.status_code)
        self.assertEqual(saved.json()['profile_id'], retry.json()['profile_id'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO teacher_classes VALUES('org-fiction','teacher-b',%s)", (class_id,))
        other_roster = client.get('/v1/teacher/students', headers=other).json()
        self.assertTrue(next(item for item in other_roster['items'] if item['class_id']==class_id)['face_registered'])
        conflict = client.put(path, headers=other, json=dict(payload, command_ref='another-teacher'))
        self.assertEqual(409, conflict.status_code)
        self.assertEqual('face_profile_exists', conflict.json()['error']['code'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM face_profiles')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM lessons WHERE class_id=%s', (class_id,))['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_teacher_temporary_transfer_moves_one_roster_and_supports_undo_and_tablet_resolution(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        north, _, _, _, _ = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=3000,ends_at=9000 WHERE id='lesson-a'")
            db.execute("UPDATE lessons SET starts_at=4500,ends_at=9900 WHERE id='lesson-b'")
            db.execute("UPDATE lesson_students SET charge_units=2 WHERE lesson_id='lesson-b'")
        client = TestClient(create_app(self.conninfo, lambda: self.store.clock(), allow_test_client=True))
        source = '/v1/teacher/lessons/lesson-a/students/student-a/temporary-transfer'
        owner = {'Authorization': 'Bearer ' + USER_TOKEN}
        other = {'Authorization': 'Bearer ' + OTHER_USER_TOKEN}
        choice = dict(target_lesson_id='lesson-b',command_ref='temporary-first')
        self.assertEqual(403, client.get(source+'-options?date=1970-01-01',headers=other).status_code)
        self.assertEqual(409, client.post(source,headers=owner,json=choice).status_code)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE classes SET campus_id=%s WHERE id='class-b'", (north,))
            db.execute("UPDATE lessons SET campus_id=%s WHERE id='lesson-b'", (north,))
        choices = client.get(source+'-options?date=1970-01-01',headers=owner)
        self.assertEqual(200,choices.status_code,choices.text)
        self.assertEqual(['lesson-b'],[item['id'] for item in choices.json()['items']])
        self.assertEqual('transfer_selection_changed',client.post(source,headers=owner,json=choice).json()['error']['code'])
        choice['selection_key'] = choices.json()['items'][0]['selection_key']
        first = client.post(source,headers=owner,json=choice)
        self.assertEqual(201,first.status_code,first.text)
        self.assertEqual(200,client.post(source,headers=owner,json=choice).status_code)
        source_student, = self.store.teacher_lesson(USER_TOKEN,'lesson-a')['students']
        self.assertEqual((False,'虚构乙班'),(source_student['expected'],source_student['temporary_transfer_to']))
        target_student = next(row for row in self.store.teacher_lesson(OTHER_USER_TOKEN,'lesson-b')['students']
                              if row['student_id']=='student-a')
        self.assertEqual(('虚构甲班',1),(target_student['temporary_transfer_from'],target_student['charge_units']))
        self.assertEqual((0,0),tuple(self.store.teacher_lessons(USER_TOKEN,'1970-01-01')['items'][0][key]
                                   for key in ('expected_count','leave_count')))
        self.assertEqual(10,self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assert_problem(409,'attendance_conflict',self.store.tablet_checkin,DEVICE_TOKEN,checkin())
        resolved=self.store.tablet_resolve_checkin(DEVICE_TOKEN,checkin())
        self.assertEqual(('leave',10),(resolved['status'],resolved['balance_units']))
        undo=dict(command_ref='undo-first',expected_target_id='lesson-b',expected_revision=source_student['attendance_revision'])
        self.assertEqual(409,client.post(source+'/undo',headers=owner,json=dict(undo,expected_target_id='other')).status_code)
        self.assertEqual(403,client.post(source+'/undo',headers=other,json=undo).status_code)
        cancelled=client.post(source+'/undo',headers=owner,json=undo)
        self.assertEqual(200,cancelled.status_code,cancelled.text)
        self.assertEqual(200,client.post(source+'/undo',headers=owner,json=undo).status_code)
        self.assertTrue(self.store.teacher_lesson(USER_TOKEN,'lesson-a')['students'][0]['expected'])
        self.assertFalse(any(row['student_id']=='student-a'
                            for row in self.store.teacher_lesson(OTHER_USER_TOKEN,'lesson-b')['students']))
        choice['selection_key'] = client.get(source+'-options?date=1970-01-01',headers=owner).json()['items'][0]['selection_key']
        self.assertEqual(201,client.post(source,headers=owner,json=dict(choice,command_ref='temporary-second')).status_code)
        self.store.clock=lambda:5000
        debit=self.store.teacher_correction(OTHER_USER_TOKEN,'lesson-b','makeup',correction('temporary-arrived'))
        self.assertEqual(9,debit['balance_units'])
        processed = client.post(source+'/undo',headers=owner,json=dict(command_ref='after-attendance',
                                expected_target_id='lesson-b',expected_revision=3))
        self.assertEqual('temporary_transfer_processed',processed.json()['error']['code'])
        self.assert_problem(409,'attendance_conflict',self.store.teacher_correction,
                            USER_TOKEN,'lesson-a','makeup',correction('duplicate-debit'))
        self.assertEqual('class-a',self.read("""SELECT class_id FROM student_class_enrollments
                         WHERE student_id='student-a' AND left_at IS NULL""")['class_id'])

    def test_attendance_fix_review_reverses_original_and_rejects_stale(self):
        north,_,campus,other,reviewer = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=500,ends_at=9000 WHERE id='lesson-a'")
        request = self.store.request_attendance_fix
        decide = self.store.decide_attendance_fix
        data = dict(lesson_id='lesson-a',student_id='student-a',expected_revision=0,from_status='missing',
                    reason='核对名单补签',command_ref='fix-one')
        ok = dict(action='approved',reason='复核确认')
        key = request(USER_TOKEN,data)['id']
        self.assertEqual(key,request(USER_TOKEN,data)['id'])
        self.assert_problem(409,'fix_pending',request,USER_TOKEN,dict(data,command_ref='again'))
        self.assertEqual([],self.store.attendance_fixes(other,staff=True)['items'])
        self.assertTrue(self.store.attendance_fixes(campus,staff=True)['items'][0]['can_decide'])
        self.assert_problem(404,'fix_missing',decide,other,key,ok)
        self.assert_problem(403,'campus_admin_required',decide,USER_TOKEN,key,ok)
        self.assertEqual('approved',decide(campus,key,ok)['status'])
        self.assertTrue(decide(campus,key,ok)['duplicate'])
        def balance():
            return self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units']
        self.assertEqual(9,balance())
        undo = request(USER_TOKEN,dict(data,expected_revision=1,from_status='arrived',command_ref='fix-two'))
        decide(campus,undo['id'],ok)
        self.assertEqual(10,balance())
        self.assertTrue(decide(campus,undo['id'],ok)['duplicate'])
        stale = request(USER_TOKEN,dict(data,expected_revision=2,command_ref='fix-three'))
        self.store.teacher_correction(USER_TOKEN,'lesson-a','leave',dict(student_id='student-a',expected_revision=2,
                                        reason='请假',event_ref='leave-same-lesson'))
        self.assert_problem(409,'fix_changed',decide,campus,stale['id'],ok)
        decide(campus,stale['id'],dict(action='rejected',reason='已请假'))
        left = request(USER_TOKEN,dict(data,expected_revision=3,from_status='leave',command_ref='fix-four'))
        decide(campus,left['id'],ok)
        self.assertEqual(9,balance())
        self.assertEqual(4,len(self.store.attendance_fixes(USER_TOKEN,staff=False)['items']))

    def test_transfer_capacity_upgrade_and_campus_edit(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        north, _, campus, other, _ = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("ALTER TABLE classes DROP COLUMN transfer_capacity")
            db.execute("DELETE FROM schema_migrations WHERE version='runtime-transfer-capacity-v1'")
            self.assertEqual('schema_incomplete',runtime_schema.runtime_readiness(db)['status'])
            runtime_schema.upgrade_staff_schema(db)
            runtime_schema.upgrade_staff_schema(db)
            self.assertEqual('ready',runtime_schema.runtime_readiness(db)['status'])
        self.assertIsNone(self.store.admin_classes(campus)['items'][0]['transfer_capacity'])
        client = TestClient(create_app(self.conninfo,self.store.clock,allow_test_client=True))
        path = '/v1/admin/classes'
        headers = {'Authorization':'Bearer '+campus}
        data = self.class_data(campus_id=north)
        for invalid in (0,-1,2.5,True,2147483648):
            self.assertEqual(422,client.post(path,headers=headers,json=dict(data,transfer_capacity=invalid)).status_code)
        created = client.post(path,headers=headers,json=dict(data,transfer_capacity=12))
        self.assertEqual(201,created.status_code,created.text)
        self.assertEqual(12,created.json()['transfer_capacity'])
        path += '/'+created.json()['class_id']
        change = self.class_data('rename-only',expected_version=0)
        for token,status in ((other,404),(USER_TOKEN,403)):
            self.assertEqual(status,client.put(path,headers={'Authorization':'Bearer '+token},json=change).status_code)
        self.assertEqual(12,client.put(path,headers=headers,json=change).json()['transfer_capacity'])
        change.update(transfer_capacity=8,command_ref='set-limit',expected_version=1)
        self.assertEqual(8,client.put(path,headers=headers,json=change).json()['transfer_capacity'])
        self.assertTrue(client.put(path,headers=headers,json=change).json()['duplicate'])
        change.update(command_ref='remove-limit',transfer_capacity=None)
        self.assertEqual(409,client.put(path,headers=headers,json=change).status_code)
        change.update(expected_version=2)
        cleared = client.put(path,headers=headers,json=change).json()
        self.assertEqual((8,None),(cleared['previous_transfer_capacity'],cleared['transfer_capacity']))

    def test_transfer_capacity_last_seat_race_replacement_and_return(self):
        from threading import Barrier
        north, _, campus, *_ = self.permission_fixture()
        third = self.store.admin_create_class(campus,self.class_data(transfer_capacity=1))['class_id']
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE classes SET transfer_capacity=1,campus_id=%s",(north,))
            db.execute("UPDATE lessons SET campus_id=%s,starts_at=4000,ends_at=9000",(north,))
            for lid,start in [('last-seat',10000),('second-slot',16000)]:
                db.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at,campus_id)
                    VALUES(%s,'org-fiction',%s,%s,%s,'scheduled',1,%s)""",(lid,third,start,start+3600,north))
        args = [(USER_TOKEN,'lesson-a','student-a'),(OTHER_USER_TOKEN,'lesson-b','student-b')]
        def option(who,target):
            items = self.store.teacher_temporary_transfer_options(*who,'1970-01-01')['items']
            return next(x for x in items if x['id']==target)
        move = self.store.teacher_temporary_transfer
        gate = Barrier(2,timeout=15)
        def compete(who):
            seat = option(who,'last-seat')
            self.assertEqual((0,1,1),(seat['expected_count'],seat['transfer_capacity'],seat['remaining_seats']))
            request = dict(target_lesson_id='last-seat',selection_key=seat['selection_key'],command_ref='race-'+who[2])
            gate.wait()
            try:
                move(*who,request)
            except Problem as error:
                self.assertEqual((409,'transfer_capacity_full'),(error.status,error.code))
                return False
            self.assertTrue(move(*who,request)['duplicate'])
            return True
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(compete,args))
        self.assertEqual(1,sum(results))
        winner,loser = args[results.index(True)],args[results.index(False)]
        full = option(loser,'last-seat')
        self.assertEqual((1,0,None),(full['expected_count'],full['remaining_seats'],full['selection_key']))
        self.assertEqual(1,option(loser,'second-slot')['remaining_seats'])
        self.assertEqual(1,option(loser,winner[1])['remaining_seats'])
        move(*loser,dict(command_ref='vacated-seat',target_lesson_id=winner[1],
                         selection_key=option(loser,winner[1])['selection_key']))
        undo = dict(command_ref='return-full',expected_target_id='last-seat',expected_revision=1)
        self.assert_problem(409,'transfer_capacity_full',self.store.teacher_undo_temporary_transfer,*winner,undo)
        self.assert_problem(409,'transfer_capacity_full',move,*loser,dict(command_ref='replace-full',
            replace_target_id=winner[1],target_lesson_id='last-seat',selection_key='forged'))
        self.assertEqual(winner[1],self.read("SELECT target_lesson_id FROM lesson_student_temporary_transfers WHERE student_id=%s",
                                             (loser[2],))['target_lesson_id'])
        move(*winner,dict(command_ref='replace-success',replace_target_id='last-seat',target_lesson_id='second-slot',
                         selection_key=option(winner,'second-slot')['selection_key']))
        self.assertEqual(1,option(loser,'last-seat')['remaining_seats'])
        self.assertEqual(20,self.read("SELECT sum(units) AS n FROM student_balances")['n'])

    def test_transfer_replace_is_atomic(self):
        north, *_ = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE classes SET campus_id=%s WHERE id='class-b'",(north,))
            db.execute("UPDATE lessons SET campus_id=%s,starts_at=4000,ends_at=9000 WHERE id='lesson-b'",(north,))
            db.execute("""INSERT INTO lessons (id,org_id,class_id,starts_at,ends_at,state,created_at,campus_id)
                VALUES ('replace-c','org-fiction','class-b',10000,13000,'scheduled',100,%s)""",(north,))
        args = (USER_TOKEN,'lesson-a','student-a')
        move = self.store.teacher_temporary_transfer
        first = next(x for x in self.store.teacher_temporary_transfer_options(*args,'1970-01-01')['items']
                     if x['id']=='lesson-b')
        move(*args,dict(command_ref='first',target_lesson_id='lesson-b',selection_key=first['selection_key']))
        new = dict(command_ref='replace',target_lesson_id='replace-c',replace_target_id='lesson-b')
        self.assert_problem(409,'temporary_transfer_target',move,*args,dict(new,target_lesson_id='wrong'))
        self.assertEqual('lesson-b',self.read('SELECT target_lesson_id FROM lesson_student_temporary_transfers')['target_lesson_id'])
        def option():
            return next(x for x in self.store.teacher_temporary_transfer_options(*args,'1970-01-01')['items']
                        if x['id']=='replace-c')
        before = option()
        self.assertFalse(before['same_course'])
        self.assertFalse(before['time_conflict'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=11000 WHERE id='replace-c'")
        self.assert_problem(409,'transfer_selection_changed',move,*args,dict(new,selection_key=before['selection_key']))
        new['selection_key'] = option()['selection_key']
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at)
                VALUES('overlap','org-fiction','class-a',11500,12900,'scheduled',1);
                INSERT INTO lesson_students VALUES('org-fiction','class-a','overlap','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','overlap','student-a','missing',0,NULL,1)""")
        self.assertTrue(option()['time_conflict'])
        self.assert_problem(409,'student_time_conflict',move,*args,new)
        self.assertEqual('lesson-b',self.read('SELECT target_lesson_id FROM lesson_student_temporary_transfers')['target_lesson_id'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET ends_at=11000,starts_at=10100 WHERE id='overlap'")
        self.assertFalse(option()['time_conflict'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO course_account_links VALUES
                ('org-fiction',%s,'one-person','student-a',1,'admin-a'),
                ('org-fiction',%s,'one-person','student-b',1,'admin-a')""",(north,north))
            db.execute("UPDATE lessons SET ends_at=12000 WHERE id='lesson-b'")
        self.assertTrue(option()['time_conflict'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET ends_at=9000 WHERE id='lesson-b'")
        self.assertEqual('replace-c',move(*args,new)['target_lesson_id'])
        self.assertTrue(move(*args,new)['duplicate'])
        self.assert_problem(409,'temporary_transfer_processed',move,*args,dict(new,command_ref='stale'))
        self.assertEqual(10,self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_teacher_temporary_transfer_after_original_lesson_ends_can_select_tomorrow(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        north, _, _, _, _ = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=1200,ends_at=4800 WHERE id='lesson-a'")
            db.execute("UPDATE classes SET campus_id=%s WHERE id='class-b'", (north,))
            db.execute("UPDATE lessons SET starts_at=4500+86400,ends_at=9900+86400,campus_id=%s WHERE id='lesson-b'", (north,))

        self.store.clock = lambda: 5000
        client = TestClient(create_app(self.conninfo, lambda: self.store.clock(), allow_test_client=True))
        headers = {'Authorization': 'Bearer ' + USER_TOKEN}
        path = '/v1/teacher/lessons/lesson-a/students/student-a/temporary-transfer'
        target = dict(target_lesson_id='lesson-b',command_ref='transfer-next-day')
        self.assertEqual([], client.get(path+'-options?date=1970-01-01',headers=headers).json()['items'])
        options = client.get(path+'-options?date=1970-01-02',headers=headers)
        self.assertEqual(200,options.status_code,options.text)
        self.assertEqual(['lesson-b'],[item['id'] for item in options.json()['items']])
        target['selection_key'] = options.json()['items'][0]['selection_key']
        moved = client.post(path,headers=headers,json=target)
        self.assertEqual(201,moved.status_code,moved.text)
        self.assertEqual(10,self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        undo = client.post(path+'/undo',headers=headers,json=dict(command_ref='undo-next-day',
                            expected_target_id='lesson-b',expected_revision=1))
        self.assertEqual(200,undo.status_code,undo.text)
        self.store.clock = lambda: 9901+86400
        expired = client.post(path,headers=headers,json=dict(target,command_ref='expired-target'))
        self.assertEqual(409,expired.status_code,expired.text)
        self.assertEqual('temporary_transfer_target',expired.json()['error']['code'])

        self.store.clock = lambda: 5000
        self.store.teacher_correction(USER_TOKEN,'lesson-a','leave',dict(correction('source-leave'),expected_revision=2))
        conflict = client.post(path,headers=headers,json=dict(target,command_ref='already-processed'))
        self.assertEqual(409,conflict.status_code,conflict.text)
        self.assertEqual('attendance_conflict',conflict.json()['error']['code'])

    def test_multi_campus_administrator_selects_one_authorized_scope_at_a_time(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        from tests.runtime_permission_checks import PASSWORD

        north, south, _, _, _ = self.permission_fixture()
        client = TestClient(create_app(self.conninfo,lambda:1000,allow_test_client=True))
        login = '/v1/auth/login'
        staff = client.post(login,json={'login':'north-admin','password':PASSWORD}).json()['access_token']
        headers = {'Authorization':'Bearer '+staff}
        change = dict(login='north-admin',role='campus_admin',campus_id=north,
                      additional_campus_ids=[south],reason='第二个获授权的校区')
        denied = client.put('/v1/admin/staff-access',headers=headers,json=change)
        self.assertEqual(403,denied.status_code)
        owner = {'Authorization':'Bearer '+ORGANIZATION_ADMIN_TOKEN}
        granted = client.put('/v1/admin/staff-access',headers=owner,json=change)
        self.assertEqual(200,granted.status_code,granted.text)
        self.assertEqual(401,client.get('/v1/me',headers=headers).status_code)
        staff = client.post(login,json={'login':'north-admin','password':PASSWORD}).json()['access_token']
        headers = {'Authorization':'Bearer '+staff}
        identity = client.get('/v1/me',headers=headers).json()
        self.assertEqual(north,identity['campus_id'])
        self.assertEqual({north,south},{campus['id'] for campus in identity['campus_admin_choices']})
        for campus,expected in [(north,'class-a'),(south,'class-b')]:
            selected = dict(headers,**{'X-Workbench-Role':'campus_admin','X-Workbench-Campus':campus})
            self.assertEqual(campus,client.get('/v1/me',headers=selected).json()['campus_id'])
            self.assertEqual([expected],[item['id'] for item in client.get('/v1/admin/classes',headers=selected).json()['items']])
        forged = dict(headers,**{'X-Workbench-Role':'campus_admin','X-Workbench-Campus':'unknown'})
        self.assertEqual(403,client.get('/v1/admin/classes',headers=forged).status_code)
        self.assertEqual(403,client.get('/v1/me',headers=dict(headers,**{'X-Workbench-Campus':south})).status_code)
        removed = client.put('/v1/admin/staff-access',headers=owner,json=dict(change,additional_campus_ids=[]))
        self.assertEqual(200,removed.status_code)
        staff = client.post(login,json={'login':'north-admin','password':PASSWORD}).json()['access_token']
        revoked={'Authorization':'Bearer '+staff,'X-Workbench-Role':'campus_admin','X-Workbench-Campus':south}
        self.assertEqual(403,client.get('/v1/admin/classes',headers=revoked).status_code)

    def test_personal_profile_is_private_and_password_change_revokes_old_sessions(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        from tests.runtime_permission_checks import PASSWORD

        self.permission_fixture()
        clock = [int(datetime.fromisoformat('2026-12-01T16:00:00+08:00').timestamp())]
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(clock[0]+3600,))
        client = TestClient(create_app(self.conninfo,lambda:clock[0],allow_test_client=True))
        def bearer(token):
            return {'Authorization':'Bearer '+token}

        profile, password = '/v1/me/profile','/v1/me/password'
        teacher, other = bearer(USER_TOKEN), bearer(OTHER_USER_TOKEN)
        initial = client.get(profile,headers=teacher)
        self.assertEqual(200,initial.status_code)
        self.assertIsNone(initial.json()['birth_date'])
        self.assertEqual('虚构教师甲',initial.json()['registered_name'])
        self.assertEqual(401,client.get(profile).status_code)
        self.assertEqual(401,client.get(profile,headers=bearer(DEVICE_TOKEN)).status_code)
        details = dict(display_name='课堂昵称',birth_date='1996-02-29',revision=0)
        self.assertEqual(422,client.put(profile,headers=teacher,json=dict(details,birth_date='2100-01-01')).status_code)
        self.assertEqual(422,client.put(profile,headers=teacher,json=dict(details,user_id='teacher-b')).status_code)
        saved = client.put(profile,headers=teacher,json=details)
        self.assertEqual(200,saved.status_code,saved.text)
        self.assertEqual('1996-02-29',client.get(profile,headers=teacher).json()['birth_date'])
        self.assertIsNone(client.get(profile,headers=other).json()['birth_date'])
        me=client.get('/v1/me',headers=teacher).json()
        self.assertEqual('虚构教师甲',me['display_name'])
        self.assertEqual('课堂昵称',me['profile_display_name'])
        self.assertNotIn('birth_date',me)
        self.assertEqual(409,client.put(profile,headers=teacher,json=details).status_code)
        cleared = client.put(profile,headers=teacher,json=dict(details,birth_date=None,revision=1))
        self.assertIsNone(cleared.json()['birth_date'])

        login='/v1/auth/login'
        original=dict(login='fiction-teacher-a',password=PASSWORD)
        parallel=client.post(login,json=original).json()['access_token']
        wrong=dict(current_password='incorrect',new_password='Fiction-new-credential!')
        for _ in range(5):
            self.assertEqual(422,client.put(password,headers=teacher,json=wrong).status_code)
        correct=dict(wrong,current_password=PASSWORD)
        self.assertEqual(429,client.put(password,headers=teacher,json=correct).status_code)
        clock[0]+=301
        self.assertEqual(200,client.put(password,headers=teacher,json=correct).status_code)
        self.assertEqual(401,client.get(profile,headers=teacher).status_code)
        self.assertEqual(401,client.get(profile,headers=bearer(parallel)).status_code)
        self.assertEqual(401,client.post(login,json=original).status_code)
        new=client.post(login,json=dict(original,password=correct['new_password']))
        self.assertEqual(200,new.status_code,new.text)
        self.assertEqual('课堂昵称',client.get(profile,headers=bearer(new.json()['access_token'])).json()['display_name'])
        self.assertEqual(200,client.get(profile,headers=other).status_code)

    def test_wechat_attendance_pilot_binds_once_and_sends_only_confirmed_attendance(self):
        import re
        from urllib.parse import parse_qs, urlsplit
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        from management.runtime_wechat import PARENT_PATH, WechatGateway

        class FixtureWechat(WechatGateway):
            def _request(self, path, *, query=None, body=None):
                if path == '/sns/oauth2/access_token':
                    return {'openid': 'guardian-' + query['code']}
                if path == '/cgi-bin/stable_token':
                    return {'access_token': 'fiction-fixture-token', 'expires_in': 7200}
                if path == '/cgi-bin/user/info':
                    return {'subscribe': 1}
                if path == '/cgi-bin/message/template/send':
                    delivered.append(body)
                    return {'errcode': 0, 'msgid': 1000 + len(delivered)}
                raise AssertionError(path)

        north, _, campus, _, _ = self.permission_fixture()
        self.store.clock = lambda: clock[0]
        clock, delivered = [1000], []
        gateway = FixtureWechat('wx0123456789abcdef', 'fiction-secret', 'fiction-template', 'https://testserver',
                                 'org-fiction', 'class-a', lambda: clock[0])
        app = create_app(self.conninfo, lambda: clock[0], allow_test_client=True,
                         face_key=FACE_KEY, web_face_enabled=True, wechat=gateway)
        school = TestClient(app, base_url='https://testserver')
        store = app.state.runtime_store
        headers = {'Authorization': 'Bearer ' + campus, 'X-Workbench-Role': 'campus_admin'}
        endpoint = '/v1/admin/students/student-a/wechat-parent-invite'
        self.assertEqual(404, school.post(endpoint, headers=headers).status_code)
        invite = store.issue_wechat_parent_invite(campus, 'student-a')
        self.assertNotEqual(invite['code'],self.read('SELECT token_hash FROM wechat_parent_invites')['token_hash'])

        portal = PARENT_PATH
        parent = TestClient(app, base_url='https://testserver')
        wechat_browser = {'User-Agent':'Mozilla/5.0 MicroMessenger/8.0'}
        menu = parent.get(portal, headers=wechat_browser, follow_redirects=False)
        self.assertEqual(303, menu.status_code)
        self.assertEqual('open.weixin.qq.com', urlsplit(menu.headers['location']).hostname)
        fallback = parent.get(portal+'?after_wechat=1', headers=wechat_browser, follow_redirects=False)
        self.assertEqual(200, fallback.status_code)
        self.assertIn('微信登录', fallback.text)
        self.assertNotIn('虚构学生甲', fallback.text)
        self.assertEqual(200, parent.get(portal+'/style.css').status_code)
        start = parent.get(portal+'/authorize',follow_redirects=False)
        state = parse_qs(urlsplit(start.headers['location']).query)['state'][0]
        self.assertEqual(400,parent.get(portal+'/callback',params=dict(code='a',state='forged')).status_code)
        login = parent.get(portal+'/callback',params=dict(code='a',state=state),follow_redirects=False)
        self.assertIn('HttpOnly',login.headers['set-cookie'])
        self.assertEqual(303,login.status_code,login.text)
        self.assertEqual(portal+'?after_wechat=1',login.headers['location'])
        self.assertEqual(403,parent.post(portal,data={'invite':invite['code']}).status_code)

        def submit(browser, values):
            page = browser.get(portal)
            self.assertEqual('same-origin', page.headers['referrer-policy'])
            csrf = re.search(r'name="csrf" value="([^\"]+)"',page.text)[1]
            return browser.post(portal, data=dict(values,csrf=csrf),
                                headers={'Origin':'https://testserver'}, follow_redirects=False)

        self.assertEqual('cross_origin_rejected', parent.post(
            portal, data={'invite': invite['code']}, headers={'Origin': 'null'}).json()['error']['code'])

        self.assertEqual(303,submit(parent, {'invite':invite['code']}).status_code)
        current = parent.get(portal, headers=wechat_browser, follow_redirects=False)
        self.assertEqual(200, current.status_code)
        for text in ('虚构学生甲', '当前班级', '虚构甲班', '虚构北校区', '剩余课时', '10 <span>课时</span>', '绑定另一位学生'):
            self.assertIn(text, current.text)
        self.assertNotIn('虚构学生乙', current.text)
        self.assertEqual(409,submit(parent, {'invite':invite['code']}).status_code)

        self.assertIn('<select id="class_name"', current.text)
        self.assertNotIn('虚构乙班', current.text)
        active_binding = self.read("SELECT id FROM parent_student_bindings WHERE openid='guardian-a'")['id']
        toggle = {'binding':active_binding, 'attendance':'off'}
        self.assertEqual(303, submit(parent, toggle).status_code)
        self.assertIn('开启签到提醒', parent.get(portal).text)
        self.assertIn('剩余课时', parent.get(portal).text)
        self.assertEqual(303, submit(parent, dict(toggle, attendance='on')).status_code)
        self.assertIn('关闭签到提醒', parent.get(portal).text)
        other_guardian = TestClient(app, base_url='https://testserver')
        other_invite = store.issue_wechat_parent_invite(campus, 'student-a')['code']
        start = other_guardian.get(portal+'/authorize',follow_redirects=False)
        state = parse_qs(urlsplit(start.headers['location']).query)['state'][0]
        self.assertEqual(303,other_guardian.get(portal+'/callback',params=dict(code='b',state=state),follow_redirects=False).status_code)
        self.assertEqual(303,submit(other_guardian, {'invite':other_invite}).status_code)
        self.assertEqual(404, submit(other_guardian, toggle).status_code)

        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=1100,ends_at=2000 WHERE id='lesson-a'")
            db.execute("INSERT INTO lessons(id,org_id,class_id,campus_id,starts_at,ends_at,state,created_at) "
                       "SELECT 'lesson-c',org_id,class_id,campus_id,1201,2100,'scheduled',1 FROM lessons WHERE id='lesson-a'")
            db.execute("INSERT INTO lesson_teachers(org_id,lesson_id,user_id,teacher_name) VALUES('org-fiction','lesson-c','teacher-a','虚构教师甲')")
            db.execute("INSERT INTO lesson_students VALUES('org-fiction','class-a','lesson-c','student-a',TRUE,1)")
            db.execute("INSERT INTO attendance_records VALUES('org-fiction','lesson-c','student-a','missing',0,NULL,1)")
        clock[0] = 1200
        tablet_data = dict(checkin('wechat-tablet'),occurred_at=1200)
        self.assertFalse(store.tablet_checkin(DEVICE_TOKEN,tablet_data)['duplicate'])
        self.assertTrue(store.tablet_checkin(DEVICE_TOKEN,tablet_data)['duplicate'])
        self.assertTrue(store.send_next_wechat_attendance())
        self.assertTrue(store.send_next_wechat_attendance())
        self.assertFalse(store.send_next_wechat_attendance())
        self.assertEqual({'guardian-a','guardian-b'},{item['touser'] for item in delivered})
        self.assertEqual(2,len(delivered))
        self.assertEqual('9',delivered[0]['data']['character_string27']['value'])

        store.admin_face_profile(campus,'student-a',face_profile('pilot-face'))
        clock[0] = 1202
        store.teacher_face_checkin(USER_TOKEN,'lesson-c',face_checkin('wechat-web'))
        binding = self.read("SELECT id FROM parent_student_bindings WHERE openid='guardian-a'")['id']
        self.assertEqual(303,submit(parent,{'binding':binding}).status_code)
        self.assertNotIn('剩余课时', parent.get(portal).text)
        self.assertIn('8 <span>课时</span>', other_guardian.get(portal).text)
        self.assertTrue(store.send_next_wechat_attendance())
        self.assertTrue(store.send_next_wechat_attendance())
        self.assertFalse(store.send_next_wechat_attendance())
        self.assertEqual(3,len(delivered))
        self.assertEqual('guardian-b',delivered[-1]['touser'])
        self.assertEqual('8',delivered[-1]['data']['character_string27']['value'])
        self.assertEqual('failed',self.read("SELECT status FROM notification_outbox WHERE source_event_id='lesson-c' AND binding_id=%s",(binding,))['status'])

        form = dict(campus_name='虚构北校区', class_name='虚构甲班', student_name='虚构学生甲',
                    guardian_name='虚构家长甲', relationship='父亲')
        self.assertEqual(422, submit(parent, dict(form, class_name='另一校区的班')).status_code)
        self.assertEqual(303, submit(parent, form).status_code)
        self.assertEqual(303, submit(parent, form).status_code)
        self.assertIn('待任课老师确认', parent.get(portal).text)
        self.assertNotIn('申请进度', other_guardian.get(portal).text)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM parent_student_bindings '
                                     "WHERE openid='guardian-a' AND unbound_at IS NULL")['n'])
        review = '/v1/teacher/wechat-parent-applications'
        teacher = {'Authorization':'Bearer '+USER_TOKEN, 'X-Workbench-Role':'teacher'}
        unrelated = {'Authorization':'Bearer '+OTHER_USER_TOKEN, 'X-Workbench-Role':'teacher'}
        self.assertEqual(403, school.get(review, headers=headers).status_code)
        self.assertEqual([], school.get(review, headers=unrelated).json()['items'])
        self.assertTrue(school.get('/v1/me', headers=teacher).json()['wechat_teacher_review_enabled'])
        items = school.get(review, headers=teacher).json()['items']
        self.assertEqual(1, len(items))
        self.assertEqual('虚构家长甲', items[0]['guardian_name'])
        decision_path = review + '/' + items[0]['id']
        approval = dict(decision='approved', student_id='student-a', identity_confirmed=True)
        self.assertEqual(403, school.post(decision_path, headers=headers, json=approval).status_code)
        self.assertEqual(404, school.post(decision_path, headers=unrelated, json=approval).status_code)
        self.assertEqual(422, school.post(decision_path, headers=teacher, json=dict(
            approval, identity_confirmed=False)).status_code)
        self.assertEqual(404, school.post(decision_path, headers=teacher, json=dict(
            approval, student_id='student-b')).status_code)
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO teacher_classes VALUES('org-fiction','teacher-b','class-a')")
        self.assertEqual('approved', school.post(decision_path, headers=unrelated, json=approval).json()['status'])
        self.assertEqual(409, school.post(decision_path, headers=teacher, json=approval).status_code)
        history = school.get(review, headers=unrelated).json()['history']
        self.assertEqual('approved', history[0]['status'])
        self.assertNotIn('openid', history[0])
        self.assertEqual([], school.get(review, headers=teacher).json()['history'])
        self.assertIn('已通过', parent.get(portal).text)
        self.assertIn('关闭通知并解绑', parent.get(portal).text)
        self.assertEqual([], school.get(review, headers=teacher).json()['items'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO annual_programs VALUES('annual-test','org-fiction',%s,'虚构年费班',1500000,1)", (north,))
            db.execute("INSERT INTO annual_program_classes VALUES('org-fiction','class-a','annual-test',300)")
        annual = parent.get(portal).text
        self.assertIn('按年度计费', annual)
        self.assertNotIn('剩余课时', annual)
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO student_class_enrollments VALUES('real-second-class','org-fiction','student-a','class-b',0,NULL,0)")
        mixed = parent.get(portal).text
        self.assertIn('虚构乙班', mixed)
        self.assertIn('普通课时余额', mixed)
        self.assertNotIn('虚构学生乙', mixed)

    def test_http_face_profile_and_checkin_statuses_and_validation(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True,
                                       face_key=FACE_KEY, web_face_enabled=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        self.assertIs(client.get('/v1/me', headers=teacher).json()['web_face_enabled'], True)
        profile_path = '/v1/admin/students/student-a/face-profile'
        created = client.put(profile_path, headers=admin, json=face_profile('http-face-profile'))
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(200, client.put(profile_path, headers=admin, json=face_profile('http-face-profile')).status_code)
        self.assertEqual(403, client.put(profile_path, headers=teacher, json=face_profile('http-face-denied')).status_code)
        checkin_path = '/v1/teacher/lessons/lesson-a/face-checkin'
        unscoped = face_checkin()
        del unscoped['student_id']
        self.assertEqual(422, client.post(checkin_path, headers=teacher, json=unscoped).status_code)
        accepted = client.post(checkin_path, headers=teacher, json=face_checkin('http-web-face'))
        self.assertEqual(201, accepted.status_code, accepted.text)
        self.assertEqual(9, accepted.json()['balance_units'])
        self.assertEqual(200, client.post(checkin_path, headers=teacher, json=face_checkin('http-web-face')).status_code)
        invalid = face_checkin('http-web-invalid')
        invalid['descriptors'] = [[0.0] * 127] * 3
        self.assertEqual(422, client.post(checkin_path, headers=teacher, json=invalid).status_code)
        self.assertEqual(422, client.post(checkin_path, headers=teacher,
                                          json=dict(face_checkin('http-web-extra'), unexpected=True)).status_code)

    def test_web_face_avatar_requires_success_is_private_and_is_saved_only_once(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        def png_chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))

        rng = Random(713)
        pixels = b''.join(b'\0' + rng.randbytes(64 * 3) for _ in range(64))
        signature = b'\x89PNG\r\n\x1a\n'
        header = png_chunk(b'IHDR', struct.pack('>2I5B', 64, 64, 8, 2, 0, 0, 0))
        end = png_chunk(b'IEND', b'')
        image = png_chunk(b'IDAT', zlib.compress(pixels))
        expected = signature + header + image + end
        uploaded = signature + header + png_chunk(b'tEXt', b'Comment\0fixture') + image + end
        avatar = b64encode(uploaded).decode('ascii')
        replacement = b64encode(signature + header + png_chunk(b'IDAT', zlib.compress(bytes(len(pixels)))) + end).decode('ascii')

        self.store.face_key = FACE_KEY
        self.store.admin_face_profile(ADMIN_TOKEN, 'student-a', face_profile())
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True,
                                       face_key=FACE_KEY, web_face_enabled=True))
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        other = {'Authorization': 'Bearer ' + OTHER_USER_TOKEN}
        path = '/v1/teacher/lessons/lesson-a/face-checkin'
        north, south, campus, other_campus, _ = self.permission_fixture()
        admin = {'Authorization':'Bearer '+campus}
        consent = '/v1/admin/students/student-a/avatar-consent'
        self.assertEqual(403, client.get(consent, headers=teacher).status_code)
        self.assertEqual(404, client.get(consent, headers={'Authorization':'Bearer '+other_campus}).status_code)
        profile = client.get(consent, headers=admin).json()
        self.assertIsNone(profile['reference'])
        self.assertFalse(self.store.teacher_lesson(USER_TOKEN, 'lesson-a')['students'][0]['avatar_allowed'])
        grant = dict(action='grant', profile_id=profile['profile_id'], revision=profile['revision'])
        self.assertEqual(422, client.put(consent, headers=admin, json=grant).status_code)
        grant['reference'] = 'fiction-avatar-01'
        self.assertEqual(200, client.put(consent, headers=admin, json=grant).status_code)
        self.assertTrue(self.store.teacher_lesson(USER_TOKEN, 'lesson-a')['students'][0]['avatar_allowed'])
        self.assertEqual(409, client.put(consent, headers=admin, json=grant).status_code)
        portrait = '/v1/students/student-a/avatar'
        lesson = {'lesson_id': 'lesson-a'}
        wrong = dict(face_checkin('wrong', face_frames(1)), avatar_png=avatar)
        self.assertEqual(409, client.post(path, headers=teacher, json=wrong).status_code)
        self.assertEqual(404, client.get(portrait, headers=teacher, params=lesson).status_code)
        accepted = client.post(path, headers=teacher, json=dict(face_checkin(), avatar_png=avatar))
        self.assertEqual(201, accepted.status_code, accepted.text)
        self.assertNotIn('avatar_png', accepted.json())
        self.assertNotIn(signature, self.read('SELECT avatar_ciphertext FROM face_profiles')['avatar_ciphertext'])
        self.assertEqual(401, client.get(portrait, params=lesson).status_code)
        self.assertEqual(403, client.get(portrait, headers=other, params=lesson).status_code)
        self.assertEqual(404, client.get(portrait, headers=other, params={'class_id': 'class-b'}).status_code)
        download = client.get(portrait, headers=teacher, params=lesson)
        self.assertEqual((200, 'image/png', 'no-store', expected),
                         (download.status_code, download.headers['content-type'], download.headers['cache-control'], download.content))
        self.assertEqual(expected, client.get(portrait, headers=teacher, params={'class_id': 'class-a'}).content)
        self.assertTrue(self.store.teacher_lesson(USER_TOKEN, 'lesson-a')['students'][0]['face_avatar'])
        self.assertTrue(self.store.teacher_students(USER_TOKEN)['items'][0]['face_avatar'])
        self.assertTrue(self.store.admin_students(campus)['items'][0]['face_avatar'])
        self.assertTrue(self.store.admin_lesson(campus, 'lesson-a')['students'][0]['face_avatar'])
        self.assertFalse(self.store.admin_students(ADMIN_TOKEN)['items'][0]['face_avatar'])
        self.assertFalse(self.store.admin_lesson(ADMIN_TOKEN, 'lesson-a')['students'][0]['face_avatar'])
        self.assertEqual(403,client.get(portrait, headers={'Authorization':'Bearer '+ADMIN_TOKEN}).status_code)
        self.assertEqual(200, client.post(path, headers=teacher, json=dict(face_checkin(), avatar_png=replacement)).status_code)
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at)
                VALUES('lesson-next','org-fiction','class-a',200,300,'scheduled',1);
                INSERT INTO lesson_teachers VALUES('org-fiction','lesson-next','teacher-a','虚构教师甲');
                INSERT INTO lesson_students VALUES('org-fiction','class-a','lesson-next','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','lesson-next','student-a','missing',0,NULL,1);""")
        next_result = self.store.teacher_face_checkin(USER_TOKEN, 'lesson-next', dict(face_checkin('next'), avatar_png=replacement))
        self.assertTrue(next_result['accepted'])
        self.assertEqual(expected, client.get(portrait, headers=teacher, params=lesson).content)
        current = client.get(consent, headers=admin).json()
        self.assertEqual(200, client.put(consent, headers=admin,
            json=dict(grant, action='revoke', revision=current['revision'])).status_code)
        self.assertEqual(404, client.get(portrait, headers=teacher, params=lesson).status_code)
        self.assertIsNone(self.read('SELECT avatar_ciphertext FROM face_profiles')['avatar_ciphertext'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at)
                VALUES('lesson-final','org-fiction','class-a',300,400,'scheduled',1);
                INSERT INTO lesson_teachers VALUES('org-fiction','lesson-final','teacher-a','虚构教师甲');
                INSERT INTO lesson_students VALUES('org-fiction','class-a','lesson-final','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES('org-fiction','lesson-final','student-a','missing',0,NULL,1);""")
        self.assertTrue(self.store.teacher_face_checkin(USER_TOKEN, 'lesson-final',
                        dict(face_checkin('final'), avatar_png=avatar))['accepted'])
        self.assertIsNone(self.read('SELECT avatar_ciphertext FROM face_profiles')['avatar_ciphertext'])
        self.store.admin_face_profile(campus, 'student-a', face_profile('replace-profile'))
        self.assertEqual(404, client.get(portrait, headers=teacher, params=lesson).status_code)
        self.assertIsNone(self.read('SELECT avatar_ciphertext FROM face_profiles WHERE NOT active')['avatar_ciphertext'])

    @staticmethod
    def reschedule_data(command='lesson-reschedule', **changes):
        data = dict(starts_at=1300, ends_at=1450, expected_version=0,
                    reason='虚构调课原因', command_ref=command)
        data.update(changes)
        return data

    @staticmethod
    def cancel_data(command='lesson-cancel', **changes):
        data = dict(expected_version=0, reason='虚构停课原因', command_ref=command)
        data.update(changes)
        return data

    def test_lesson_reschedule_is_versioned_idempotent_and_preserves_roster_and_balances(self):
        created = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('reschedule-source'))
        lesson_id = created['lesson_id']
        self.assertEqual((0, 0, 1000), (created['version'], created['processed_count'],
                                        self.store.admin_lessons(ADMIN_TOKEN)['server_time']))
        data = self.reschedule_data()
        changed = self.store.admin_reschedule_lesson(ADMIN_TOKEN, lesson_id, data)
        self.assertEqual((False, 1100, 1200, 1300, 1450, 1, False, False),
                         tuple(changed[key] for key in ('duplicate', 'previous_starts_at',
                               'previous_ends_at', 'starts_at', 'ends_at', 'version',
                               'roster_changed', 'balance_changed')))
        self.assertTrue(self.store.admin_reschedule_lesson(ADMIN_TOKEN, lesson_id, data)['duplicate'])
        self.assertEqual((1300, 1450, 1), tuple(self.read(
            'SELECT starts_at,ends_at,version FROM lessons JOIN lesson_versions ON lessons.org_id=lesson_versions.org_id AND lessons.id=lesson_versions.lesson_id WHERE lessons.id=%s',
            (lesson_id,)).values()))
        self.assertEqual(('student-a', True, 2), tuple(self.read(
            'SELECT student_id,expected,charge_units FROM lesson_students WHERE lesson_id=%s',
            (lesson_id,)).values()))
        self.assertEqual(('missing', 0, None), tuple(self.read(
            'SELECT status,revision,last_event_id FROM attendance_records WHERE lesson_id=%s',
            (lesson_id,)).values()))
        listed = next(row for row in self.store.admin_lessons(ADMIN_TOKEN)['items'] if row['id'] == lesson_id)
        self.assertEqual((1, 0), (listed['version'], listed['processed_count']))
        self.assert_problem(409, 'lesson_changed', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, lesson_id, self.reschedule_data('reschedule-stale', starts_at=1500, ends_at=1600))
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, lesson_id, self.reschedule_data(ends_at=1500))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_lesson_rescheduled'")['n'])

    def test_lesson_cancel_retains_roster_excludes_reports_and_allows_same_time_rebooking(self):
        created = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('cancel-source'))
        lesson_id = created['lesson_id']
        data = self.cancel_data()
        cancelled = self.store.admin_cancel_lesson(ADMIN_TOKEN, lesson_id, data)
        self.assertEqual((False, 'cancelled', 1, 1, True, True, False, False),
                         tuple(cancelled[key] for key in ('duplicate', 'state', 'version',
                               'roster_count', 'roster_retained', 'report_excluded',
                               'hours_reversed', 'balance_changed')))
        self.assertTrue(self.store.admin_cancel_lesson(ADMIN_TOKEN, lesson_id, data)['duplicate'])
        self.assert_problem(409, 'lesson_not_editable', self.store.admin_cancel_lesson,
                            ADMIN_TOKEN, lesson_id, self.cancel_data('cancel-again', expected_version=1))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM lesson_students WHERE lesson_id=%s',
                                      (lesson_id,))['n'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_records WHERE lesson_id=%s',
                                      (lesson_id,))['n'])
        replacement = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('cancel-rebook'))
        self.assertNotEqual(lesson_id, replacement['lesson_id'])
        self.store.clock = lambda: 1300
        report = self.store.admin_weekly_report(ADMIN_TOKEN, '1969-12-29')
        self.assertEqual(3, report['overall']['expected_count'])
        bootstrap = self.store.tablet_bootstrap(DEVICE_TOKEN)
        cancelled_copy = next(row for row in bootstrap['lessons'] if row['id'] == lesson_id)
        self.assertEqual('cancelled', cancelled_copy['state'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_lesson_cancelled'")['n'])

    def test_admin_cancelled_makeup_debits_once_and_tablet_resolution_is_non_mutating(self):
        created = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('cancel-makeup-source', charge_units=1))
        lesson_id = created['lesson_id']
        self.store.admin_cancel_lesson(ADMIN_TOKEN, lesson_id, self.cancel_data('cancel-makeup'))
        detail = self.store.admin_lesson(ADMIN_TOKEN, lesson_id)
        self.assertEqual(('cancelled', '虚构甲班'), (detail['lesson']['state'], detail['lesson']['class_name']))
        self.assertEqual(('student-a', 'fiction-a', 'missing', 0, 1),
                         tuple(detail['students'][0][key] for key in
                               ('student_id', 'external_ref', 'status', 'attendance_revision', 'charge_units')))
        data = dict(correction('admin-cancelled-makeup'), reason='虚构取消前已到核对')
        result = self.store.admin_cancelled_correction(ADMIN_TOKEN, lesson_id, 'makeup', data)
        self.assertEqual(('arrived', 1, 2, 9, True, True),
                         tuple(result[key] for key in ('status', 'attendance_revision', 'balance_revision',
                                                       'balance_units', 'cancelled_lesson', 'report_excluded')))
        duplicate = self.store.admin_cancelled_correction(ADMIN_TOKEN, lesson_id, 'makeup', data)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(result['event_id'], duplicate['event_id'])
        wire = dict(checkin('tablet-cancel-makeup'), lesson_id=lesson_id)
        resolved = self.store.tablet_resolve_checkin(DEVICE_TOKEN, wire)
        self.assertEqual((result['event_id'], 'arrived', 9, False),
                         tuple(resolved[key] for key in ('event_id', 'status', 'balance_units', 'apply_local_debit')))
        self.assertTrue(self.store.tablet_resolve_checkin(DEVICE_TOKEN, wire)['duplicate'])
        self.assertEqual((9, 2), tuple(self.read(
            "SELECT units,revision FROM student_balances WHERE student_id='student-a'").values()))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(3, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(1, self.read(
            "SELECT count(*) AS n FROM audit_log WHERE action='admin_cancelled_makeup'")['n'])
        self.store.clock = lambda: 1300
        report = self.store.admin_weekly_report(ADMIN_TOKEN, '1969-12-29')
        self.assertEqual((2, 0), (report['overall']['expected_count'], report['overall']['arrived_count']))

    def test_admin_cancelled_leave_never_debits_and_still_resolves_tablet(self):
        created = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('cancel-leave-source'))
        lesson_id = created['lesson_id']
        self.store.admin_cancel_lesson(ADMIN_TOKEN, lesson_id, self.cancel_data('cancel-leave'))
        data = correction('admin-cancelled-leave')
        result = self.store.admin_cancelled_correction(ADMIN_TOKEN, lesson_id, 'leave', data)
        self.assertEqual(('leave', 1, 1, 10), tuple(result[key] for key in (
            'status', 'attendance_revision', 'balance_revision', 'balance_units')))
        self.assertTrue(self.store.admin_cancelled_correction(ADMIN_TOKEN, lesson_id, 'leave', data)['duplicate'])
        wire = dict(checkin('tablet-cancel-leave'), lesson_id=lesson_id)
        resolved = self.store.tablet_resolve_checkin(DEVICE_TOKEN, wire)
        self.assertEqual(('leave', result['event_id'], 10),
                         tuple(resolved[key] for key in ('status', 'event_id', 'balance_units')))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_admin_cancelled_corrections_enforce_scope_state_revision_and_roster(self):
        created = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('cancel-guard-source'))
        lesson_id = created['lesson_id']
        data = correction('admin-cancel-guard')
        self.assert_problem(403, 'admin_required', self.store.admin_lesson, USER_TOKEN, lesson_id)
        self.assert_problem(403, 'admin_required', self.store.admin_lesson, DEVICE_TOKEN, lesson_id)
        self.assert_problem(404, 'lesson_missing', self.store.admin_lesson, ADMIN_TOKEN, 'missing')
        self.assert_problem(409, 'lesson_not_cancelled', self.store.admin_cancelled_correction,
                            ADMIN_TOKEN, lesson_id, 'makeup', data)
        self.store.admin_cancel_lesson(ADMIN_TOKEN, lesson_id, self.cancel_data('cancel-guard'))
        for token in (USER_TOKEN, DEVICE_TOKEN):
            self.assert_problem(403, 'admin_required', self.store.admin_cancelled_correction,
                                token, lesson_id, 'leave', data)
        self.assert_problem(409, 'attendance_changed', self.store.admin_cancelled_correction,
                            ADMIN_TOKEN, lesson_id, 'makeup', dict(data, expected_revision=2))
        self.assert_problem(404, 'lesson_student_missing', self.store.admin_cancelled_correction,
                            ADMIN_TOKEN, lesson_id, 'leave', dict(data, student_id='student-b'))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_http_admin_cancelled_lesson_detail_corrections_and_tablet_receipt(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        device = {'Authorization': 'Bearer ' + DEVICE_TOKEN}
        created = client.post('/v1/admin/lessons', headers=admin,
                              json=self.lesson_data('http-cancel-attendance-source', charge_units=1)).json()
        lesson_id = created['lesson_id']
        path = '/v1/admin/lessons/' + lesson_id
        self.assertEqual(200, client.post(path + '/cancel', headers=admin,
                                         json=self.cancel_data('http-cancel-attendance')).status_code)
        self.assertEqual(401, client.get(path).status_code)
        self.assertEqual(403, client.get(path, headers=teacher).status_code)
        detail = client.get(path, headers=admin)
        self.assertEqual(200, detail.status_code, detail.text)
        self.assertEqual('student-a', detail.json()['students'][0]['student_id'])
        self.assertEqual(404, client.post(path + '/makeup', headers=admin, json=correction()).status_code)
        data = correction('http-admin-cancel-leave')
        created_result = client.post(path + '/leave', headers=admin, json=data)
        self.assertEqual(201, created_result.status_code, created_result.text)
        duplicate = client.post(path + '/leave', headers=admin, json=data)
        self.assertEqual(200, duplicate.status_code, duplicate.text)
        self.assertTrue(duplicate.json()['duplicate'])
        self.assertEqual(403, client.post(path + '/leave', headers=teacher,
                                         json=correction('http-admin-cancel-denied')).status_code)
        self.assertEqual(422, client.post(path + '/leave', headers=admin,
                                         json=dict(correction('http-admin-cancel-extra'), unexpected=True)).status_code)
        wire = dict(checkin('http-tablet-cancel-resolution'), lesson_id=lesson_id)
        resolved = client.post('/v1/tablet/checkins/resolve', headers=device, json=wire)
        self.assertEqual(200, resolved.status_code, resolved.text)
        self.assertEqual(created_result.json()['event_id'], resolved.json()['event_id'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_lesson_changes_reject_processed_started_conflicting_and_unauthorized_requests(self):
        created = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('change-guards'))
        lesson_id = created['lesson_id']
        for method, data in ((self.store.admin_reschedule_lesson, self.reschedule_data('teacher-reschedule')),
                             (self.store.admin_cancel_lesson, self.cancel_data('teacher-cancel'))):
            self.assert_problem(403, 'admin_required', method, USER_TOKEN, lesson_id, data)
            self.assert_problem(403, 'admin_required', method, DEVICE_TOKEN, lesson_id, data)
        self.assert_problem(404, 'lesson_missing', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, 'missing', self.reschedule_data('missing-reschedule'))
        self.assert_problem(409, 'lesson_clock', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, lesson_id, self.reschedule_data('past-target', starts_at=1000, ends_at=1050))
        self.assert_problem(422, 'invalid_lesson_time', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, lesson_id, self.reschedule_data('bad-duration', ends_at=1300 + 12 * 3600 + 1))
        self.assert_problem(409, 'lesson_time_unchanged', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, lesson_id, self.reschedule_data('same-time', starts_at=1100, ends_at=1200))
        occupied = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'occupied-target', starts_at=1300, ends_at=1400))
        self.assert_problem(409, 'lesson_time_conflict', self.store.admin_reschedule_lesson,
                            ADMIN_TOKEN, lesson_id, self.reschedule_data('occupied'))
        self.store.teacher_correction(USER_TOKEN, occupied['lesson_id'], 'leave', correction('occupied-leave'))
        for method, data in ((self.store.admin_reschedule_lesson, self.reschedule_data('processed-reschedule', starts_at=1500, ends_at=1600)),
                             (self.store.admin_cancel_lesson, self.cancel_data('processed-cancel'))):
            self.assert_problem(409, 'lesson_attendance_conflict', method,
                                ADMIN_TOKEN, occupied['lesson_id'], data)
        self.store.clock = lambda: 1200
        self.assert_problem(409, 'lesson_not_editable', self.store.admin_cancel_lesson,
                            ADMIN_TOKEN, lesson_id, self.cancel_data('started-cancel'))
        self.assertEqual(('scheduled', 1100, 1200), tuple(self.read(
            'SELECT state,starts_at,ends_at FROM lessons WHERE id=%s', (lesson_id,)).values()))
        self.assertEqual(1, self.read('SELECT count(*) AS n FROM attendance_events')['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_http_lesson_changes_enforce_strict_payload_scope_and_receipts(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        created = client.post('/v1/admin/lessons', headers=admin,
                              json=self.lesson_data('http-change-source')).json()
        path = '/v1/admin/lessons/' + created['lesson_id']
        changed = client.put(path, headers=admin, json=self.reschedule_data('http-reschedule'))
        self.assertEqual(200, changed.status_code, changed.text)
        self.assertEqual(1, changed.json()['version'])
        self.assertTrue(client.put(path, headers=admin,
                                   json=self.reschedule_data('http-reschedule')).json()['duplicate'])
        cancelled = client.post(path + '/cancel', headers=admin,
                                json=self.cancel_data('http-cancel', expected_version=1))
        self.assertEqual(200, cancelled.status_code, cancelled.text)
        self.assertTrue(cancelled.json()['roster_retained'])
        self.assertEqual(403, client.post(path + '/cancel', headers=teacher,
                                          json=self.cancel_data('http-teacher-cancel', expected_version=2)).status_code)
        self.assertEqual(401, client.put(path, json=self.reschedule_data('http-anonymous')).status_code)
        self.assertEqual(422, client.post(path + '/cancel', headers=admin,
                                          json=self.cancel_data('http-extra-cancel', expected_version=2,
                                                                unexpected=True)).status_code)
        self.assertEqual(422, client.put(path, headers=admin,
                                         json=self.reschedule_data('http-negative', expected_version=-1)).status_code)
        listed = client.get('/v1/admin/lessons?date=1970-01-01', headers=admin)
        item = next(row for row in listed.json()['items'] if row['id'] == created['lesson_id'])
        self.assertEqual(('cancelled', 2, 0, 1000), (item['state'], item['version'],
                                                       item['processed_count'], listed.json()['server_time']))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    @staticmethod
    def account_data(command='account-create', **changes):
        data = dict(login='fiction-new-teacher', display_name='虚构新教师',
                    reason='虚构新建教师账号',
                    command_ref=command)
        data.update(changes)
        return data

    @staticmethod
    def account_status_data(command='account-status', **changes):
        data = dict(active=False, expected_version=0, reason='虚构停用教师账号', command_ref=command)
        data.update(changes)
        return data

    @staticmethod
    def account_password_data(command='account-password', **changes):
        data = dict(operator_password='Fictional admin password 2026!', expected_version=1,
                    reason='虚构重置教师密码', command_ref=command)
        data.update(changes)
        return data

    def test_admin_account_create_is_scoped_idempotent_and_never_returns_password(self):
        data = self.account_data()
        self.assert_problem(403, 'admin_required', self.store.admin_create_account, USER_TOKEN, data)
        self.assert_problem(403, 'admin_required', self.store.admin_create_account, DEVICE_TOKEN, data)
        created = self.store.admin_create_account(ADMIN_TOKEN, data)
        self.assertEqual((False, True, ['teacher'], 0, False), tuple(created[key] for key in (
            'duplicate', 'active', 'roles', 'version', 'password_returned')))
        self.assertNotIn('password', created)
        duplicate = self.store.admin_create_account(ADMIN_TOKEN, data)
        self.assertTrue(duplicate['duplicate'])
        self.assertEqual(created['user_id'], duplicate['user_id'])
        self.assert_problem(409, 'idempotency_conflict', self.store.admin_create_account,
                            ADMIN_TOKEN, self.account_data(display_name='不同内容'))
        self.assert_problem(409, 'login_exists', self.store.admin_create_account,
                            ADMIN_TOKEN, self.account_data('account-existing', login='fiction-teacher-a'))
        self.assert_problem(422, 'activation_required', self.store.admin_create_account,
                            ADMIN_TOKEN, self.account_data('account-invalid', password=123456))
        listed = next(row for row in self.store.admin_accounts(ADMIN_TOKEN)['items']
                      if row['id'] == created['user_id'])
        self.assertEqual(('fiction-new-teacher', True, 0, True, []), tuple(listed[key] for key in (
            'login', 'active', 'version', 'password_configured', 'class_ids')))
        credential = self.read('SELECT password_hash FROM user_credentials WHERE user_id=%s',
                               (created['user_id'],))['password_hash']
        self.assertTrue(verify_password(created['activation_code'],credential,enforce_length=False))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_teacher_account_created'")['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    def test_account_disable_requires_handoff_and_revokes_access_until_restored(self):
        self.assert_problem(409, 'teaching_handoff_required', self.store.admin_set_account_status,
                            ADMIN_TOKEN, 'teacher-a', self.account_status_data())
        created = self.store.admin_create_account(ADMIN_TOKEN, self.account_data())
        user_id = created['user_id']
        logged_in = self.store.login('fiction',created['login'],created['activation_code'],'test',activation_password='Fictional teacher password 2026!')['access_token']
        self.assertEqual(created['user_id'], self.store.me(logged_in)['id'])
        data = self.account_status_data()
        disabled = self.store.admin_set_account_status(ADMIN_TOKEN, user_id, data)
        self.assertEqual((False, False, 1, 1, False, False), tuple(disabled[key] for key in (
            'duplicate', 'active', 'version', 'sessions_revoked', 'assignments_changed', 'history_changed')))
        self.assertTrue(self.store.admin_set_account_status(ADMIN_TOKEN, user_id, data)['duplicate'])
        self.assert_problem(401, 'unauthorized', self.store.me, logged_in)
        self.assert_problem(401, 'invalid_login', self.store.login, 'fiction', created['login'],
                            'Fictional teacher password 2026!', 'test')
        self.assert_problem(409, 'account_state_unchanged', self.store.admin_set_account_status,
                            ADMIN_TOKEN, user_id, self.account_status_data('disable-again', expected_version=1))
        self.assert_problem(409, 'account_changed', self.store.admin_set_account_status,
                            ADMIN_TOKEN, user_id, self.account_status_data('stale-status', active=True))
        restored = self.store.admin_set_account_status(ADMIN_TOKEN, user_id, self.account_status_data(
            'restore-account', active=True, expected_version=1, reason='虚构恢复账号'))
        self.assertEqual((True, 2), (restored['active'], restored['version']))
        self.assertEqual(user_id, self.store.login('fiction', created['login'], 'Fictional teacher password 2026!', 'test') and
                         self.store.login('fiction', created['login'], 'Fictional teacher password 2026!', 'test')['access_token'] and
                         self.store.me(self.store.login('fiction', created['login'], 'Fictional teacher password 2026!', 'test')['access_token'])['id'])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM teacher_classes WHERE user_id=%s", (user_id,))['n'])
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_password_reset_revokes_sessions_and_accepts_only_new_password(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO user_credentials VALUES('org-fiction','admin-a',%s,1)",
                       (password_hash('Fictional admin password 2026!'),))
        created = self.store.admin_create_account(ADMIN_TOKEN, self.account_data())
        user_id = created['user_id']
        old_session = self.store.login('fiction',created['login'],created['activation_code'],'test',activation_password='Fictional teacher password 2026!')['access_token']
        data = self.account_password_data(expected_version=0)
        reset = self.store.admin_reset_account_password(ADMIN_TOKEN, user_id, data)
        self.assertEqual((False, True, 1, 1, False), tuple(reset[key] for key in (
            'duplicate', 'password_changed', 'version', 'sessions_revoked', 'password_returned')))
        self.assertNotIn('password', reset)
        self.assertTrue(self.store.admin_reset_account_password(ADMIN_TOKEN, user_id, data)['duplicate'])
        self.assert_problem(401, 'unauthorized', self.store.me, old_session)
        self.assert_problem(401, 'invalid_login', self.store.login, 'fiction', created['login'],
                            'Fictional teacher password 2026!', 'test')
        new_session = self.store.login('fiction',created['login'],reset['activation_code'],'test',activation_password='Replacement teacher password 2026!')['access_token']
        self.assertEqual(user_id, self.store.me(new_session)['id'])
        self.assert_problem(409, 'account_changed', self.store.admin_reset_account_password,
                            ADMIN_TOKEN, user_id, self.account_password_data('stale-password', expected_version=0))
        self.assert_problem(404, 'teacher_account_missing', self.store.admin_reset_account_password,
                            ADMIN_TOKEN, 'admin-a', self.account_password_data('admin-protected', expected_version=0))
        credential = self.read('SELECT password_hash FROM user_credentials WHERE user_id=%s', (user_id,))['password_hash']
        self.assertTrue(verify_password('Replacement teacher password 2026!',credential))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM audit_log WHERE action='admin_teacher_password_reset'")['n'])
        self.assertNotIn(data['operator_password'], json.dumps(self.read(
            "SELECT detail FROM audit_log WHERE action='admin_teacher_password_reset'")['detail']))
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])

    def test_http_admin_accounts_enforce_strict_payload_scope_and_receipts(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO user_credentials VALUES('org-fiction','admin-a',%s,1)",
                       (password_hash('Fictional admin password 2026!'),))
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        admin = {'Authorization': 'Bearer ' + ADMIN_TOKEN}
        teacher = {'Authorization': 'Bearer ' + USER_TOKEN}
        created = client.post('/v1/admin/accounts', headers=admin, json=self.account_data('http-account-create'))
        self.assertEqual(201, created.status_code, created.text)
        self.assertEqual(200, client.post('/v1/admin/accounts', headers=admin,
                                          json=self.account_data('http-account-create')).status_code)
        user_id = created.json()['user_id']
        path = '/v1/admin/accounts/' + user_id
        disabled = client.put(path + '/status', headers=admin, json=self.account_status_data('http-account-disable'))
        self.assertEqual(200, disabled.status_code, disabled.text)
        self.assertEqual(1, disabled.json()['version'])
        restored = client.put(path + '/status', headers=admin, json=self.account_status_data(
            'http-account-restore', active=True, expected_version=1))
        self.assertEqual(2, restored.json()['version'])
        reset = client.put(path + '/password', headers=admin,
                           json=self.account_password_data('http-account-reset', expected_version=2))
        self.assertEqual(200, reset.status_code, reset.text)
        self.assertTrue(reset.json()['password_changed'])
        self.assertEqual(403, client.get('/v1/admin/accounts', headers=teacher).status_code)
        self.assertEqual(401, client.post('/v1/admin/accounts', json=self.account_data('http-anonymous')).status_code)
        self.assertEqual(422, client.post('/v1/admin/accounts', headers=admin,
                                          json=self.account_data('http-invalid', password=123456)).status_code)
        self.assertEqual(422, client.put(path + '/status', headers=admin,
                                         json=self.account_status_data('http-extra', expected_version=3,
                                                                       unexpected=True)).status_code)
        self.assertEqual(404, client.put('/v1/admin/accounts/admin-a/status', headers=admin,
                                         json=self.account_status_data('http-admin-protected')).status_code)
        self.assertNotIn('password', created.json())
        self.assertEqual(2, self.read('SELECT count(*) AS n FROM balance_ledger')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM attendance_events')['n'])

    def test_managed_login_rejects_explicit_password_at_every_http_entry(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        with psycopg.connect(self.conninfo,row_factory=dict_row) as db:
            self.provision_management_fixture(db)
        client=TestClient(create_app(self.conninfo,lambda:1000,allow_test_client=True))
        manager={'Authorization':'Bearer '+ORGANIZATION_ADMIN_TOKEN}
        secret='Fictional pre-assigned passphrase'
        teacher=self.account_data(login='no.direct.password',password=secret)
        staff=dict(login='no.direct.staff',role='performance_reviewer',display_name='虚构审核员',reason='审核',password=secret)
        for method,path,body in [
                ('POST','/v1/admin/accounts',teacher),
                ('PUT','/v1/admin/staff-access',staff),
                ('PUT','/v1/owner/staff-access',staff),
                ('PUT','/v1/admin/teacher-account-requests/request',dict(action='approved',reason='审核',password=secret)),
                ('PUT','/v1/admin/accounts/teacher-a/password',self.account_password_data(password=secret))]:
            with self.subTest(path=path):
                response=client.request(method,path,headers=manager,json=body)
                self.assertEqual(422,response.status_code,response.text)
                self.assertNotIn(secret,response.text)
        self.assertEqual(0,self.read("SELECT count(*) AS n FROM users WHERE login IN ('no.direct.password','no.direct.staff')")['n'])

    def test_login_upgrade_migration_reset_verification_and_reissue(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        from tests.runtime_permission_checks import PASSWORD
        clock=[1000]
        self.store.clock=lambda:clock[0]
        with psycopg.connect(self.conninfo,row_factory=dict_row) as db:
            self.provision_management_fixture(db)
            db.execute("INSERT INTO user_credentials VALUES('org-fiction','teacher-a',%s,1)",(password_hash('123456',enforce_length=False),))
            db.execute("ALTER TABLE users DROP COLUMN legacy_password")
            db.execute("DELETE FROM schema_migrations WHERE version='runtime-login-upgrade-v1'")
            self.assertEqual('schema_incomplete',runtime_schema.runtime_readiness(db)['status'])
            runtime_schema.upgrade_staff_schema(db)
            runtime_schema.upgrade_staff_schema(db)
            self.assertEqual('ready',runtime_schema.runtime_readiness(db)['status'])
        client=TestClient(create_app(self.conninfo,self.store.clock,allow_test_client=True))
        auth={'Authorization':'Bearer '+ORGANIZATION_ADMIN_TOKEN}
        target='fiction-teacher-a'
        path='/v1/admin/accounts/teacher-a/password'
        self.assertTrue(self.store.me(ORGANIZATION_ADMIN_TOKEN)['legacy_password'])
        legacy = self.store.login('fiction',target,'123456','fixture')['access_token']
        self.assertTrue(self.store.me(legacy)['legacy_password'])
        with self.store.connect() as db:
            db.execute("UPDATE users SET legacy_password=FALSE WHERE id='teacher-a'")
        self.assert_problem(401,'invalid_login',self.store.login,'fiction',target,'123456','fixture')
        with self.store.connect() as db:
            db.execute("UPDATE users SET legacy_password=TRUE WHERE id='teacher-a'")
        def account():
            return next(r for r in self.store.admin_accounts(ORGANIZATION_ADMIN_TOKEN)['items'] if r['id']=='teacher-a')
        self.assertTrue(account()['legacy_password'])
        reset=dict(expected_version=0,command_ref='reauth-reset',reason='核验后重新激活')
        self.assertEqual(422,client.put(path,headers=auth,json=reset).status_code)
        for i in range(5):
            denied=client.put(path,headers=auth,json=dict(reset,operator_password='incorrect'))
            self.assertEqual('personal_password_current',denied.json()['error']['code'])
        reset['operator_password']=PASSWORD
        self.assertEqual(429,client.put(path,headers=auth,json=reset).status_code)
        self.assertEqual(0,account()['version'])
        self.assertEqual(0,self.read("SELECT count(*) AS n FROM api_commands WHERE command_ref='reauth-reset'")['n'])
        clock[0]+=301
        first=client.put(path,headers=auth,json=reset)
        self.assertEqual(200,first.status_code,first.text)
        self.assertNotIn(PASSWORD,first.text)
        code=first.json()['activation_code']
        self.assert_problem(401,'unauthorized',self.store.me,USER_TOKEN)
        self.assertFalse(account()['legacy_password'])
        self.assertTrue(account()['password_reset_required'])
        saved=str(self.read("SELECT * FROM api_commands WHERE command_ref='reauth-reset'"))
        self.assertNotIn(code,saved)
        self.assertNotIn(PASSWORD,saved)
        second=client.put(path,headers=auth,json=dict(reset,command_ref='reauth-again',expected_version=1)).json()
        self.assertNotEqual(code,second['activation_code'])
        activate=dict(login=target,password=code,new_password='Fiction upgraded passphrase')
        self.assertEqual(401,client.post('/v1/auth/activate',json=activate).status_code)
        self.assertEqual(401,client.post('/v1/auth/login',json=dict(login=target,password=second['activation_code'])).status_code)
        done=client.post('/v1/auth/activate',json=dict(activate,password=second['activation_code']))
        self.assertEqual(200,done.status_code,done.text)
        self.assertFalse(account()['password_reset_required'])
        self.assertFalse(self.store.me(done.json()['access_token']).get('legacy_password'))
        self.assertFalse(self.store.me(done.json()['access_token']).get('activation_code'))
        self.store.change_personal_password(ORGANIZATION_ADMIN_TOKEN,PASSWORD,'Another fictional admin passphrase')
        self.assertFalse(self.read("SELECT legacy_password FROM users WHERE login='organization-admin'")['legacy_password'])
        clock[0]=second['activation_expires_at']
        expiring=self.store.admin_create_account(self.store.login('', 'organization-admin',
            'Another fictional admin passphrase','fixture')['access_token'],self.account_data(login='expires.teacher'))
        clock[0]=expiring['activation_expires_at']
        self.assertEqual(401,client.post('/v1/auth/activate',json=dict(activate,login='expires.teacher',
            password=expiring['activation_code'])).status_code)

    def test_workbench_activation_is_single_use_and_password_replay_safe(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        from management.runtime_service import canonical_digest

        with psycopg.connect(self.conninfo, row_factory=dict_row) as connection:
            self.provision_management_fixture(connection)
        client = TestClient(create_app(self.conninfo, lambda: 1000, allow_test_client=True))
        manager = {'Authorization': 'Bearer ' + ORGANIZATION_ADMIN_TOKEN}
        request = self.account_data('http-password-default', login='default.teacher')
        created = client.post('/v1/admin/accounts', headers=manager, json=request)
        self.assertEqual(201, created.status_code, created.text)
        self.assertNotIn('password', created.json())
        password_path = '/v1/admin/accounts/' + created.json()['user_id'] + '/password'
        default_replay = client.post('/v1/admin/accounts', headers=manager, json=request)
        self.assertNotIn('activation_code',default_replay.json())
        self.assertTrue(default_replay.json()['duplicate'])
        self.assertEqual(422, client.post('/v1/admin/accounts', headers=manager,
                                        json=dict(request, password='7')).status_code)
        def login(account, password):
            return client.post('/v1/auth/login', json={'login': account, 'password': password})

        code = created.json()['activation_code']
        self.assertEqual(401, login('default.teacher', '123456').status_code)
        self.assertEqual(401, login('default.teacher', code).status_code)
        activation = dict(login='default.teacher',password=code,new_password='unique-teacher-login')
        self.assertEqual(422,client.post('/v1/auth/activate',json=dict(activation,new_password='123456')).status_code)
        self.assertEqual(200,client.post('/v1/auth/activate',json=activation).status_code)
        self.assertEqual(401,client.post('/v1/auth/activate',json=activation).status_code)
        self.assertEqual(200,login('default.teacher',activation['new_password']).status_code)
        from tests.runtime_permission_checks import PASSWORD
        reset = self.account_password_data('reset-by-manager',expected_version=0,operator_password=PASSWORD)
        for password in ('7','复'*160,''):
            self.assertEqual(422,client.put(password_path,headers=manager,json=dict(reset,password=password)).status_code)
        response=client.put(password_path,headers=manager,json=reset)
        self.assertEqual(200,response.status_code,response.text)
        self.assertNotEqual(code,response.json()['activation_code'])
        self.assertNotIn('activation_code',client.put(password_path,headers=manager,json=reset).json())
        self.assertEqual(401,login('default.teacher',activation['new_password']).status_code)
        staff = client.put('/v1/admin/staff-access', headers=manager, json={
            'login': 'default.reviewer', 'role': 'performance_reviewer', 'display_name': '虚构审核员',
            'reason': '验证默认密码',
        })
        self.assertEqual(200, staff.status_code, staff.text)
        self.assertIn('activation_code',staff.json())
        self.assertEqual(401, login('default.reviewer', '123456').status_code)
        legacy = self.account_data('legacy-password-receipt', login='legacy.teacher')
        self.assertEqual(201, client.post('/v1/admin/accounts', headers=manager, json=legacy).status_code)
        with psycopg.connect(self.conninfo) as connection:
            connection.execute('UPDATE api_commands SET request_digest=%s WHERE command_ref=%s',
                               (canonical_digest('admin_create_account', legacy), legacy['command_ref']))
        self.assertTrue(client.post('/v1/admin/accounts', headers=manager, json=legacy).json()['duplicate'])

    def test_staff_workflows_upgrade_is_repeatable_and_keeps_existing_data(self):
        with psycopg.connect(self.conninfo) as db:
            before = db.execute('SELECT student_id,units FROM student_balances ORDER BY student_id').fetchall()
            db.execute("""DROP VIEW approved_reward_amounts;
                DROP TABLE reward_adjustment_events,enrollment_bonus_exchanges,receipt_refunds,payroll_questions,course_account_links,
                payroll_statements,payroll_runs,teacher_account_requests,
                cross_campus_lesson_requests,student_class_requests,enrollment_bonus_claims,
                workbench_submission_history,workbench_pictures,workbench_submissions,
                workbench_picture_upload_parts,workbench_picture_uploads,
                workbench_campus_leads,workbench_month_deadlines,workbench_settings,workbench_renewal_details;
                ALTER TABLE enrollment_records DROP COLUMN recommended_teacher_id, DROP COLUMN trial_teacher_id;
                ALTER TABLE enrollment_records DROP COLUMN workbench_grade, DROP COLUMN workbench_contact;
                ALTER TABLE course_fee_proposals DROP COLUMN effective_date;
                DELETE FROM schema_migrations WHERE version IN ('runtime-staff-workflows-v1','runtime-workbench-v1','runtime-reconciliation-v1','runtime-bonus-review-v1','runtime-reward-adjustments-v1')""")
            self.assertEqual('schema_incomplete', runtime_schema.runtime_readiness(db)['status'])
            runtime_schema.upgrade_staff_schema(db)
            runtime_schema.upgrade_staff_schema(db)
            self.assertEqual('ready', runtime_schema.runtime_readiness(db)['status'])
            self.assertEqual(before, db.execute('SELECT student_id,units FROM student_balances ORDER BY student_id').fetchall())
            self.assertIsNotNone(db.execute("SELECT to_regclass('payroll_questions')").fetchone()[0])

    def test_teacher_can_record_own_roster_but_cannot_change_existing_balances(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        _, _, campus_admin, _, _ = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("""UPDATE lessons SET starts_at=900,ends_at=1600 WHERE id='lesson-a';
                INSERT INTO students(id,org_id,name,external_ref,active)
                    VALUES('unreviewed','org-fiction','虚构待核对学生','fiction-unreviewed',TRUE);
                INSERT INTO student_class_enrollments
                    VALUES('unreviewed-enrollment','org-fiction','unreviewed','class-a',0,NULL,0)""")
        app = create_app(self.conninfo, lambda: 1000, allow_test_client=True, teacher_roster_editing=True)
        client = TestClient(app)
        def header(key):
            return {'Authorization': 'Bearer ' + key}
        teacher, other, manager = header(USER_TOKEN), header(OTHER_USER_TOKEN), header(campus_admin)
        path = '/v1/teacher/students'
        create = dict(class_id='class-a', name='虚构录入学生', external_ref='first-week-a',
                      opening_units=15, command_ref='first-week-new')
        self.assertEqual(['class-a'], [row['id'] for row in
                         client.get(path, headers=teacher).json()['enrollment_classes']])
        self.assertEqual(404, client.post(path, headers=other, json=create).status_code)
        self.assertEqual(403, client.post(path, headers=manager, json=create).status_code)
        created = client.post(path, headers=teacher, json=create)
        self.assertEqual(201, created.status_code, created.text)
        row = created.json()
        student_id = row['student_id']
        self.assertEqual(1, row['added_lessons'])
        preview_path = '/v1/teacher/enrollment-preview?class_id=class-a'
        self.assertEqual(404,client.get(preview_path,headers=other).status_code)
        self.assertEqual(403,client.get(preview_path,headers=manager).status_code)
        self.assertEqual(row['lesson_details'],client.get(preview_path,headers=teacher).json()['lesson_details'])
        self.assertTrue(row['lesson_details'][0]['ongoing'])
        self.assertTrue(row['lesson_details'][0]['assigned'])
        self.assertEqual(student_id, client.post(path, headers=teacher, json=create).json()['student_id'])
        self.assertEqual(409, client.post(path, headers=teacher,
                                         json=dict(create, command_ref='new-duplicate')).status_code)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM enrollment_records')['n'])
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM enrollment_bonus_claims')['n'])
        self.assertEqual(('missing', 0), tuple(self.read(
            'SELECT status,revision FROM attendance_records WHERE lesson_id=%s AND student_id=%s',
            ('lesson-a', student_id)).values()))
        self.assertIsNone(self.read('SELECT 1 FROM attendance_records WHERE lesson_id=%s AND student_id=%s',
                                   ('lesson-b', student_id)))
        endpoint = path + '/' + student_id + '/balance'
        change = dict(class_id='class-a', units=25, expected_revision=1, reason='虚构课时核对',
                      command_ref='first-week-correction')
        self.assertEqual(403, client.put(endpoint, headers=other, json=change).status_code)
        self.assertEqual(403, client.put(endpoint, headers=manager, json=change).status_code)
        blocked = client.put(endpoint, headers=teacher, json=change)
        self.assertEqual(403, blocked.status_code, blocked.text)
        self.assertEqual('teacher_balance_closed', blocked.json()['error']['code'])
        self.assertEqual((15, 1), tuple(self.read('SELECT units,revision FROM student_balances WHERE student_id=%s',
                                                 (student_id,)).values()))
        self.assertIsNone(self.read("SELECT 1 FROM balance_ledger WHERE student_id=%s AND kind='adjustment'",(student_id,)))
        prior_empty = client.get(path + '/unreviewed/class-options?class_id=class-a', headers=teacher).json()
        self.assertFalse(prior_empty['can_edit_balance'])
        self.assertIsNone(prior_empty['student']['balance_units'])
        self.assertEqual(0, prior_empty['student']['balance_revision'])
        reviewed = client.put(path + '/unreviewed/balance', headers=teacher,
                              json=dict(change, expected_revision=0, units=0, command_ref='record-zero-opening'))
        self.assertEqual(403, reviewed.status_code, reviewed.text)
        self.assertIsNone(self.read("SELECT 1 FROM balance_ledger WHERE student_id='unreviewed'"))
        app.state.runtime_store.teacher_roster_editing = False
        self.assertFalse(client.get(path, headers=teacher).json()['editing_enabled'])
        self.assertEqual(403, client.post(path, headers=teacher, json=create).status_code)
        self.assertEqual(403, client.put(endpoint, headers=teacher, json=change).status_code)

    def test_long_absence_scopes_review_and_restore_to_one_class_and_campus(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        north, _, admin, other_admin, reviewer = self.permission_fixture()
        monday, week_start = self.store._weekly_period(None)
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO classes(id,org_id,name,course_id,created_at,campus_id) VALUES
                ('restored-class','org-fiction','虚构恢复班','course-a',1,%s)""", (north,))
            db.execute("""INSERT INTO teacher_classes VALUES ('org-fiction','teacher-a','restored-class');
                INSERT INTO student_class_enrollments VALUES('other-enrollment','org-fiction','student-a','class-b',1,NULL,1);
                INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at,campus_id)
                    SELECT x.id,c.org_id,c.id,x.starts,x.ends,'scheduled',1,c.campus_id
                    FROM (VALUES ('ended-a','class-a',300,450),('ongoing-a','class-a',500,2000),('later-a','class-a',3000,4000),
                                 ('later-restored','restored-class',5000,6000)) x(id,class_id,starts,ends)
                    JOIN classes c ON c.id=x.class_id;
                INSERT INTO lesson_charge_rules VALUES ('org-fiction','later-restored',1,1,1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-a','ended-a','student-a',TRUE,1),
                    ('org-fiction','class-a','ongoing-a','student-a',TRUE,1),
                    ('org-fiction','class-a','later-a','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','ended-a','student-a','missing',0,NULL,1),
                    ('org-fiction','ongoing-a','student-a','missing',0,NULL,1),
                    ('org-fiction','later-a','student-a','missing',0,NULL,1);""")
            for lesson, starts in [('prior-week-a', week_start-1200), ('finalized-month-a', week_start+1200)]:
                db.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at,campus_id)
                    VALUES(%s,'org-fiction','class-a',%s,%s,'scheduled',1,%s)""", (lesson, starts, starts+600, north))
                db.execute("INSERT INTO lesson_students VALUES('org-fiction','class-a',%s,'student-a',TRUE,1)", (lesson,))
                db.execute("INSERT INTO attendance_records VALUES('org-fiction',%s,'student-a','missing',0,NULL,1)", (lesson,))
            db.execute("""INSERT INTO teaching_fee_reviews VALUES
                ('org-fiction','closed-month',%s,'month','1969-12-01','settled',1,'{}','admin-a',1,'虚构已结算')""", (north,))
        self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction('old-attendance'))
        client = TestClient(create_app(self.conninfo, self.store.clock, allow_test_client=True))
        token = lambda value: {'Authorization': 'Bearer ' + value}
        teacher, campus, other = token(USER_TOKEN), token(admin), token(other_admin)
        teacher_path, admin_path = '/v1/teacher/long-absence-requests', '/v1/admin/long-absences'
        data = dict(student_id='student-a', class_id='class-a', reason='虚构暂停本班课程', command_ref='long-absence')
        self.assertEqual(404, client.post(teacher_path, headers=token(OTHER_USER_TOKEN), json=data).status_code)
        self.assertEqual(403, client.get(admin_path, headers=teacher).status_code)
        self.assertEqual(403, client.get(admin_path, headers=token(reviewer)).status_code)
        created = client.post(teacher_path, headers=teacher, json=data)
        self.assertEqual(201, created.status_code, created.text)
        request_id = created.json()['id']
        self.assertTrue(client.post(teacher_path, headers=teacher, json=data).json()['duplicate'])
        self.assertEqual([request_id], [row['id'] for row in client.get(teacher_path, headers=teacher).json()['items']])
        self.assertEqual([], client.get(admin_path, headers=other).json()['items'])
        self.assertEqual('pending', client.get(admin_path, headers=campus).json()['items'][0]['status'])
        self.assertEqual(['class-a'], [r['class_id'] for r in self.store.teacher_students(USER_TOKEN)['items']])
        path = admin_path+'/'+request_id
        preview = client.get(path+'/impact',headers=campus).json()
        self.assertEqual(404,client.get(path+'/impact',headers=other).status_code)
        self.assertEqual(3,len(preview['removed_lesson_ids']))
        self.assertEqual(preview,client.get('/v1/teacher/long-absence-impact?student_id=student-a&class_id=class-a',headers=teacher).json())
        decision = dict(action='approved', reason='虚构审核通过',impact_key=preview['impact_key'])
        self.assertEqual(404, client.put(path, headers=other, json=decision).status_code)
        self.assertEqual(409,client.put(path, headers=campus, json=dict(decision,impact_key='old')).status_code)
        approved = client.put(path, headers=campus, json=decision)
        self.assertEqual(200, approved.status_code, approved.text)
        self.assertEqual('approved', approved.json()['status'])
        self.assertEqual(monday.isoformat(), approved.json()['effective_week_start'])
        self.assertEqual((3, 1, 1), (approved.json()['removed_rosters'], approved.json()['retained_processed_rosters'],
                                    approved.json()['retained_finalized_rosters']))
        self.assertTrue(client.put(path, headers=campus, json=decision).json()['duplicate'])
        self.assertEqual([], self.store.teacher_students(USER_TOKEN)['items'])
        self.assertIn('student-a', [r['student_id'] for r in self.store.teacher_students(OTHER_USER_TOKEN)['items']])
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM lesson_students WHERE lesson_id IN ('ended-a','later-a','ongoing-a')")['n'])
        self.assertEqual(2, self.read("""SELECT count(*) AS n FROM lesson_students
            WHERE lesson_id IN ('prior-week-a','finalized-month-a')""")['n'])
        self.assertEqual('arrived', self.read("SELECT status FROM attendance_records WHERE lesson_id='lesson-a'")['status'])
        self.assertEqual({'class-a', 'restored-class'},
                         {r['id'] for r in client.get(path+'/restore-options', headers=campus).json()['items']})
        params = dict(class_id='restored-class',first_day='1970-01-01')
        url = path+'/restore-preview'
        self.assertEqual(404,client.get(url,headers=other,params=params).status_code)
        self.assertEqual(422,client.get(url,headers=campus,params=dict(params,first_day='1969-12-31')).status_code)
        plan = client.get(url,headers=campus,params=params).json()
        self.assertEqual((9,1), (plan['balance_units'],plan['ready_count']))
        self.assertEqual(1, len(client.get(url,headers=campus,params=dict(params,first_day='1970-01-02')).json()['earlier']))
        restore = dict(**params, impact_key=plan['impact_key'], command_ref='restore-long-absence')
        self.assertEqual(409,client.post(path+'/restore',headers=campus,json=dict(restore, first_day='1970-01-02')).status_code)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET ends_at=6100 WHERE id='later-restored'")
        self.assertEqual(409,client.post(path+'/restore',headers=campus,json=restore).status_code)
        restore['impact_key'] = client.get(url,headers=campus,params=params).json()['impact_key']
        self.assertEqual(404, client.post(path+'/restore', headers=other, json=restore).status_code)
        self.assertEqual(422, client.post(path+'/restore', headers=campus, json=dict(restore, class_id='class-b')).status_code)
        restored = client.post(path+'/restore', headers=campus, json=restore)
        self.assertEqual(200, restored.status_code, restored.text)
        self.assertEqual((1, 'restored'), (restored.json()['added_future_count'], restored.json()['status']))
        self.assertTrue(client.post(path+'/restore', headers=campus, json=restore).json()['duplicate'])
        self.assertEqual(['restored-class'], [r['class_id'] for r in self.store.teacher_students(USER_TOKEN)['items']])
        self.assertEqual('missing', self.read("SELECT status FROM attendance_records WHERE lesson_id='later-restored'")['status'])
        self.assertEqual(9, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

        last_class = dict(data, student_id='student-b', class_id='class-b', command_ref='last-class')
        other_teacher = token(OTHER_USER_TOKEN)
        last_id = client.post(teacher_path, headers=other_teacher, json=last_class).json()['id']
        last_path = admin_path+'/'+last_id
        self.assertEqual(409, client.put(last_path, headers=other, json=decision).status_code)
        decision['impact_key'] = client.get(last_path+'/impact',headers=other).json()['impact_key']
        self.assertEqual(200, client.put(last_path, headers=other, json=decision).status_code)
        self.assertFalse(self.read("SELECT active FROM students WHERE id='student-b'")['active'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO lessons(id,org_id,class_id,starts_at,ends_at,state,created_at,campus_id)
                        SELECT 'before-return',org_id,id,5000,6000,'scheduled',1,campus_id FROM classes WHERE id='class-b';
                        INSERT INTO lesson_charge_rules VALUES ('org-fiction','before-return',1,1,1)""")
        params = dict(class_id='class-b',first_day='1970-01-02')
        plan = client.get(last_path+'/restore-preview',headers=other,params=params).json()
        self.assertEqual(0,plan['ready_count'])
        activated = client.post(last_path+'/restore', headers=other,
                                json=dict(**params, impact_key=plan['impact_key'], command_ref='resume-last'))
        self.assertEqual(200, activated.status_code, activated.text)
        self.assertEqual(0,activated.json()['added_future_count'])
        self.assertEqual(0,self.store.admin_future_lessons(other_admin,'student-b')['ready_count'])
        with psycopg.connect(self.conninfo, row_factory=psycopg.rows.dict_row) as db:
            classroom = db.execute("SELECT * FROM classes WHERE id='class-b'").fetchone()
            teacher_row = db.execute("SELECT * FROM users WHERE id='teacher-b'").fetchone()
            for start, expected in [(57000,0),(57600,1)]:
                students = self.store._insert_scheduled_lesson(db,'org-fiction',classroom,teacher_row,None,
                    'after-restore-'+str(start),start,start+300,1,1000)
                self.assertEqual({'student-a','student-b'} if expected else {'student-a'},
                                 {r['id'] for r in students})
        self.assertTrue(self.read("SELECT active FROM students WHERE id='student-b'")['active'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-b'")['units'])

    def test_teacher_class_change_approval_preserves_existing_balance_and_attendance(self):
        north, _, campus_admin, other, _ = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO classes(id,org_id,name,course_id,created_at,campus_id) VALUES"
                       "('upgraded','org-fiction','虚构进阶班','course-a',1,%s)", (north,))
        options = self.store.teacher_student_options(USER_TOKEN, 'student-a', 'class-a')
        self.assertEqual(['upgraded'], [item['id'] for item in options['classes']])
        self.assertEqual(10, options['student']['balance_units'])
        self.assert_problem(404, 'teacher_student_scope', self.store.teacher_student_options,
                            USER_TOKEN, 'student-b', 'class-b')
        data = {'student_id': 'student-a', 'source_class_id': 'class-a', 'target_class_id': 'upgraded',
                'expected_version': 0, 'kind': 'promotion', 'reason': '虚构进阶', 'command_ref': 'promote'}
        self.assert_problem(422, 'target_class_unavailable', self.store.request_student_class_change,
                            USER_TOKEN, dict(data, target_class_id='class-b'))
        request = self.store.request_student_class_change(USER_TOKEN, data)
        self.assertTrue(self.store.request_student_class_change(USER_TOKEN, data)['duplicate'])
        self.assertEqual('pending', self.store.student_class_requests(USER_TOKEN, staff=False)['items'][0]['status'])
        self.assertEqual([], self.store.student_class_requests(other, staff=True)['items'])
        decision = {'action': 'approved', 'reason': '虚构校区确认'}
        self.assert_problem(404, 'campus_scope', self.store.decide_student_class_request, other, request['id'], decision)
        self.assertEqual('approved', self.store.decide_student_class_request(campus_admin, request['id'], decision)['status'])
        self.assertEqual('upgraded', self.read("SELECT class_id FROM student_class_enrollments "
                                             "WHERE student_id='student-a' AND left_at IS NULL")['class_id'])
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM attendance_records WHERE lesson_id='lesson-a'")['n'])
        self.assertEqual(10, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])

    def test_cross_campus_substitute_requires_two_campuses_and_keeps_lesson_campus(self):
        north, _, host, teacher_campus_admin, reviewer = self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=2000,ends_at=7400 WHERE id='lesson-a'")
        data = {'teacher_id': 'teacher-b', 'expected_version': 0, 'reason': '虚构跨校代课', 'command_ref': 'cross'}
        self.assert_problem(409, 'cross_campus_confirmation_required', self.store.admin_substitute_lesson,
                            ORGANIZATION_ADMIN_TOKEN, 'lesson-a', data)
        self.assertEqual(['teacher-b'], [row['id'] for row in
                         self.store.cross_campus_teacher_options(host, 'lesson-a')['items']])
        requested = self.store.request_cross_campus_lesson(host, 'lesson-a', data)
        self.assertTrue(self.store.request_cross_campus_lesson(host, 'lesson-a', data)['duplicate'])
        self.assertFalse(self.store.cross_campus_lesson_requests(host)['items'][0]['can_decide'])
        self.assertTrue(self.store.cross_campus_lesson_requests(teacher_campus_admin)['items'][0]['can_decide'])
        decision = {'action': 'approved', 'reason': '对方校区虚构确认'}
        self.assert_problem(404, 'campus_scope', self.store.decide_cross_campus_lesson, host, requested['id'], decision)
        self.store.decide_cross_campus_lesson(teacher_campus_admin, requested['id'], decision)
        self.assertEqual(north, self.read("SELECT campus_id FROM lessons WHERE id='lesson-a'")['campus_id'])
        self.store.clock = lambda: 7500
        self.store.teacher_correction(OTHER_USER_TOKEN, 'lesson-a', 'makeup', correction('cross-checkin'))
        data = self.store.staff_performance(reviewer, 'week', '1970-01-01')
        rows = {item['id']: item for item in data['items']}
        lesson = next(item for item in rows['teacher-b']['lessons'] if item['id']=='lesson-a')
        self.assertEqual((1, 1, 300), (lesson['expected_count'], lesson['arrived_count'], lesson['total_cents']))
        self.assertFalse(any(item['id']=='lesson-a' for item in rows['teacher-a']['lessons']))

    def test_enrollment_records_both_teachers_and_campus_account_creation_requires_approval(self):
        north, _, campus_admin, other, _ = self.permission_fixture()
        enrollment = dict(self.enrollment_data(), class_id='class-a')
        self.assert_problem(422, 'enrollment_teachers_required', self.store.admin_create_student, campus_admin, enrollment)
        self.store.admin_create_student(campus_admin, dict(enrollment, recommended_teacher_id='teacher-a',
                                                          trial_teacher_id='teacher-a'))
        item = self.store.admin_monthly_report(campus_admin, '1970-01')['enrollments'][0]
        self.assertEqual(('虚构教师甲', '虚构教师甲'), (item['recommended_teacher_name'], item['trial_teacher_name']))
        self.assert_problem(403, 'admin_required', self.store.admin_create_account, campus_admin,
                            self.account_data(campus_id=north))
        request = self.store.request_teacher_account(campus_admin, dict(login='requested.teacher',
            display_name='虚构申请教师', reason='虚构开户', command_ref='teacher-account'))
        self.assertEqual([], self.store.teacher_account_requests(other)['items'])
        decision = {'action': 'approved', 'reason': '核对虚构开户信息'}
        self.assert_problem(403, 'account_admin_required', self.store.decide_teacher_account_request,
                            campus_admin, request['id'], decision)
        created = self.store.decide_teacher_account_request(ORGANIZATION_ADMIN_TOKEN, request['id'], decision)
        self.assertEqual(north, self.read("SELECT campus_id FROM teacher_campuses WHERE user_id=%s",
                                          (created['user_id'],))['campus_id'])
        token = self.store.login('', 'requested.teacher',created['activation_code'],'test-account-request',activation_password='fictional-special-key')['access_token']
        self.assertEqual(['teacher'], self.store.me(token)['roles'])

    def test_payroll_publishes_fixed_monthly_statements_and_new_rate_applies_by_lesson_date(self):
        _, _, campus_admin, _, reviewer = self.permission_fixture()
        data = {'rate_cents': 900, 'expected_version': 0, 'effective_date': '1970-01-02',
                'reason': '虚构新费率', 'command_ref': 'scheduled-rate'}
        self.store.admin_set_course_teaching_fee(ORGANIZATION_ADMIN_TOKEN, 'course-a', data)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET ends_at=5500 WHERE id='lesson-a'")
            db.execute("UPDATE lessons SET ends_at=5500 WHERE id='lesson-b'")
            db.execute('UPDATE auth_sessions SET expires_at=9000000')
        self.store.clock = lambda: 6000
        self.store.teacher_correction(USER_TOKEN, 'lesson-a', 'makeup', correction('salary-checkin'))
        self.store.clock = lambda: 3000000
        preview = self.store.payroll_preview(reviewer, '1970-01')
        item = next(row for row in preview['items'] if row['id']=='teacher-a')
        self.assertEqual(300, item['total_cents'])
        self.assertEqual(1, item['lessons'][0]['expected_count'])
        request = {'month': '1970-01', 'source_digest': preview['source_digest'], 'command_ref': 'salary-publish',
                   'adjustments': [{'teacher_id': 'teacher-a', 'cents': 200, 'reason': '虚构奖金'}]}
        self.assert_problem(403, 'payroll_reviewer_required', self.store.publish_payroll, ADMIN_TOKEN, request)
        self.assert_problem(409, 'payroll_changed', self.store.publish_payroll,
                            reviewer, dict(request, source_digest='0'*64))
        self.assertEqual(300,sum(c['current_cents'] for c in preview['campus_checks']))
        self.store.submit_fee_review(campus_admin,dict(campus_id=self.store.me(campus_admin)['campus_id'],
            period='month',date='1970-01-01',reason='核对'))
        self.assert_problem(409,'payroll_changed',self.store.publish_payroll, reviewer, request)
        fresh=self.store.payroll_preview(reviewer,'1970-01')
        self.assertEqual([],next(c for c in fresh['campus_checks'] if c.get('status'))['changes'])
        request['source_digest']=fresh['source_digest']
        self.assert_problem(422,'payroll_reason',self.store.publish_payroll,reviewer,
                            dict(request,adjustments=[dict(request['adjustments'][0],reason='  ')]))
        with psycopg.connect(self.conninfo) as db:
            db.execute("""UPDATE teaching_fee_reviews SET
                snapshot=jsonb_set(snapshot,'{items,0,lessons,0,arrived_count}','0')""")
        changed=self.store.payroll_preview(reviewer,'1970-01')
        self.assertNotEqual(changed['source_digest'],fresh['source_digest'])
        request['source_digest']=changed['source_digest']
        self.assert_problem(409,'payroll_review_mismatch',self.store.publish_payroll,reviewer,request)
        request['review_note']='已核对补签和最新课时费'
        self.assertEqual(500, self.store.publish_payroll(reviewer, request)['total_cents'])
        self.assertTrue(self.store.publish_payroll(reviewer, request)['duplicate'])
        self.assertEqual([], self.store.payroll_statements(campus_admin)['items'])
        self.assertEqual(2, len(self.store.payroll_statements(ADMIN_TOKEN)['items']))
        self.assertEqual(['teacher-a'], [row['teacher_id'] for row in self.store.payroll_statements(USER_TOKEN)['items']])
        self.assertEqual(['teacher-b'], [row['teacher_id'] for row in self.store.payroll_statements(OTHER_USER_TOKEN)['items']])
        self.assertEqual(500, self.store.payroll_statements(USER_TOKEN)['total_cents'])
        question = self.store.payroll_question
        self.assertTrue(question(USER_TOKEN,'1970-01','请核对第一节课')['saved'])
        self.assert_problem(409,'payroll_question_changed',question,USER_TOKEN,'1970-01','重复')
        self.assert_problem(403,'payroll_reviewer_required',question,OTHER_USER_TOKEN,'1970-01','越权','teacher-a')
        self.assertTrue(question(reviewer,'1970-01','已核对','teacher-a')['saved'])
        self.assertIsNone(self.store.payroll_statements(OTHER_USER_TOKEN)['items'][0]['question'])
        self.assertEqual('已核对',self.store.payroll_statements(USER_TOKEN)['items'][0]['answer'])
        self.assertEqual(500,self.store.payroll_statements(USER_TOKEN)['total_cents'])

    def test_workbench_teacher_privacy_deadlines_kpi_and_return(self):
        import base64
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        _, _, campus, _, reviewer = self.permission_fixture()
        clock = [int(datetime.fromisoformat('2026-11-24T21:00:00+08:00').timestamp())]
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock[0] + 60 * 86400,))
        app = create_app(self.conninfo, lambda: clock[0], allow_test_client=True)
        client = TestClient(app)
        def headers(token):
            return {'Authorization': 'Bearer ' + token}
        date = '2026-11-24'
        form_path = '/v1/workbench/forms'
        teacher, other = headers(USER_TOKEN), headers(OTHER_USER_TOKEN)
        reviewer_headers, campus_headers = headers(reviewer), headers(campus)
        result = client.get('/v1/workbench?date=' + date, headers=teacher)
        self.assertEqual(200, result.status_code, result.text)
        self.assertEqual({'feedback', 'teacher_month', 'teacher_plan'},
                         {item['kind'] for item in result.json()['tasks']})
        feedback_task = next(item for item in result.json()['tasks'] if item['kind']=='feedback')
        self.assertEqual('2026-11-16', feedback_task['period'])
        self.assertTrue(feedback_task['editable'])
        payload = dict(kind='feedback', period=feedback_task['period'], revision=0, action='submitted', rows=[{}])
        self.assertEqual(422, client.put(form_path, headers=teacher, json=payload).status_code)
        first = b'\x89PNG\r\n\x1a\n' + b'x' * (512 * 1024 - 8)
        last = b'fiction'
        upload = '/v1/workbench/feedback-upload'
        upload_id = 'c' * 32
        part = dict(upload_id=upload_id, part=0, part_count=3, content=base64.b64encode(first).decode())
        self.assertEqual(200, client.put(upload, headers=teacher, json=part).status_code)
        self.assertEqual(200, client.put(upload, headers=teacher, json=part).status_code)
        self.assertEqual(422, client.put(form_path, headers=teacher, json=dict(payload, upload_ids=[upload_id])).status_code)
        self.assertEqual(200, client.put(upload, headers=teacher, json=dict(part, part=1)).status_code)
        self.assertEqual(200, client.put(upload, headers=teacher, json=dict(part, part=2,
                                         content=base64.b64encode(last).decode())).status_code)
        self.assertEqual(422, client.put(form_path, headers=other, json=dict(payload, upload_ids=[upload_id])).status_code)
        saved = client.put(form_path, headers=teacher, json=dict(payload, upload_ids=[upload_id]))
        self.assertEqual(200, saved.status_code, saved.text)
        submission = saved.json()
        query = form_path + '?date=' + date + '&id=' + submission['id']
        picture = client.get(query, headers=reviewer_headers).json()['pictures'][0]
        asset = form_path + '/' + submission['id'] + '/pictures/' + picture
        for unauthorized in (other, campus_headers, headers(ADMIN_TOKEN)):
            self.assertEqual(404, client.get(query, headers=unauthorized).status_code)
            self.assertEqual(404, client.get(asset, headers=unauthorized).status_code)
        self.assertEqual(first + first + last, client.get(asset, headers=reviewer_headers).content)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM workbench_picture_uploads')['n'])
        path = form_path + '/' + submission['id'] + '/decision'
        result = client.put(path, headers=reviewer_headers,
                            json=dict(revision=submission['revision'], action='returned', note='请补这一周的截图'))
        self.assertEqual(200, result.status_code, result.text)
        clock[0] = int(datetime.fromisoformat('2026-11-25T00:00:00+08:00').timestamp())
        self.assertEqual(409, client.put(form_path, headers=other, json=dict(payload, upload_ids=[upload_id])).status_code)
        returned = client.get(query, headers=teacher).json()
        self.assertTrue(returned['editable'])
        self.assertEqual('请补这一周的截图', returned['note'])
        retry = client.put(form_path, headers=teacher, json=dict(payload, revision=returned['revision'],
                                                                picture_ids=[picture]))
        self.assertEqual(200, retry.status_code, retry.text)
        old_form = dict(kind='kpi', period=date, revision=0, action='submitted',
                        rows=[{'teacher': '虚构教师甲', 'score': '93.5'}])
        self.assertEqual(422, client.put(form_path, headers=reviewer_headers, json=old_form).status_code)

    def test_workbench_feedback_accepts_large_batches_preserves_bytes_and_reopens_draft(self):
        import base64
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        from management.runtime_workbench import IMAGE_PART_LIMIT

        now = int(datetime.fromisoformat('2026-12-01T16:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 3600,))
        client = TestClient(create_app(self.conninfo, lambda: now, allow_test_client=True))
        headers = {'Authorization': 'Bearer ' + USER_TOKEN, 'X-Workbench-Role': 'teacher'}
        upload_url = '/v1/workbench/feedback-upload'
        form_url = '/v1/workbench/forms'
        base = dict(kind='feedback', period='2026-11-23', revision=0, action='draft', rows=[{}])
        draft = client.put(form_url, headers=headers, json=base)
        self.assertEqual(200, draft.status_code, draft.text)
        submission = draft.json()['id']
        bad = dict(upload_id='0'*32, part=0, part_count=1, content=base64.b64encode(b'bad').decode())
        self.assertEqual('workbench_picture_type', client.put(upload_url, headers=headers, json=bad).json()['error']['code'])
        png = b'\x89PNG\r\n\x1a\n'
        large = png + b'x' * (IMAGE_PART_LIMIT * 4) + b'last part'
        upload_ids = []
        for index, picture in enumerate([large] + [png + bytes([n]) for n in range(16)], start=1):
            upload_id = f'{index:032x}'
            parts = [picture[offset:offset+IMAGE_PART_LIMIT] for offset in range(0,len(picture),IMAGE_PART_LIMIT)]
            for part, content in enumerate(parts):
                message = dict(upload_id=upload_id, part=part, part_count=len(parts), content=base64.b64encode(content).decode())
                reply = client.put(upload_url, headers=headers, json=message)
                self.assertEqual(200, reply.status_code, reply.text)
            upload_ids.append(upload_id)
        saved = client.put(form_url, headers=headers, json=dict(base, revision=1, upload_ids=upload_ids))
        self.assertEqual(200, saved.status_code,saved.text)
        query = form_url + '?date=2026-12-01&id=' + submission
        pictures = client.get(query, headers=headers).json()['pictures']
        self.assertEqual(17, len(pictures))
        asset_url = f'{form_url}/{submission}/pictures/{pictures[0]}'
        self.assertEqual(large, client.get(asset_url, headers=headers).content)
        kept = client.put(form_url, headers=headers, json=dict(base, revision=2,picture_ids=pictures))
        self.assertEqual(200, kept.status_code, kept.text)
        cleared = client.put(form_url, headers=headers, json=dict(base,revision=3))
        self.assertEqual(200, cleared.status_code,cleared.text)
        self.assertEqual([], client.get(query, headers=headers).json()['pictures'])
        self.assertEqual(404, client.get(asset_url, headers=headers).status_code)
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM workbench_picture_uploads')['n'])

    def test_workbench_feedback_defaults_to_previous_week_and_closes_after_tuesday(self):
        _, _, _, _, reviewer = self.permission_fixture()
        tz = datetime.fromisoformat('2026-12-01T00:00:00+08:00').tzinfo
        clock = [int(datetime.fromisoformat('2026-12-01T23:59:59+08:00').timestamp())]
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock[0]+8*86400,))
        self.store.clock = lambda: clock[0]

        def task(token, day, kind):
            return next(row for row in self.store.workbench_overview(token,day)['tasks'] if row['kind']==kind)

        teacher = task(USER_TOKEN,'2026-12-01','feedback')
        self.assertEqual('2026-11-23',teacher['period'])
        self.assertTrue(teacher['editable'])
        self.assertEqual('2026-11-30T00:00:00+08:00',datetime.fromtimestamp(teacher['opens_at'],tz).isoformat())
        self.assertEqual('2026-12-02T00:00:00+08:00',datetime.fromtimestamp(teacher['deadline'],tz).isoformat())
        premature = self.store.workbench_form(USER_TOKEN,'feedback','2026-11-30')
        self.assertFalse(premature['editable'])

        clock[0] += 1
        self.assertFalse(task(USER_TOKEN,'2026-12-02','feedback')['editable'])
        statistics = task(reviewer,'2026-12-02','feedback_statistics')
        self.assertEqual('2026-11-23',statistics['period'])
        self.assertTrue(statistics['editable'])
        receipt = self.store.save_workbench_form(reviewer,dict(kind='feedback_statistics',
            period=statistics['period'],revision=0,action='submitted',picture_ids=[],rows=[
                dict(teacher='虚构老师',group_feedback='2',absence_contact='是',private_feedback='1')]))
        form = self.store.workbench_form(reviewer,'','2026-12-02',receipt['id'])
        self.assertEqual('2026-11-23',form['period'])

        training = task(reviewer,'2026-12-02','training')
        self.assertEqual('2026-11-23',training['period'])
        self.assertTrue(training['editable'])
        self.assertIsNone(training['deadline'])
        receipt = self.store.save_workbench_form(reviewer,dict(kind='training',period=training['period'],
            revision=0,action='submitted',picture_ids=[],rows=[
                dict(trainer='虚构讲师',topic='培训主题',date='2026-11-28',total='1')]))
        form = self.store.workbench_form(reviewer,'','2026-12-02',receipt['id'])
        self.assertEqual('2026-11-23',form['period'])
        self.assertEqual('2026-11-28',form['rows'][0]['date'])

        clock[0] = int(datetime.fromisoformat('2026-12-07T00:00:00+08:00').timestamp())
        monday = task(USER_TOKEN,'2026-12-07','feedback')
        self.assertEqual('2026-11-30',monday['period'])
        self.assertTrue(monday['editable'])
        self.assertEqual('2026-11-30',task(reviewer,'2026-12-07','training')['period'])

    @staticmethod
    def kpi_workbook(teachers, template=None):
        from io import BytesIO
        from xml.etree import ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile
        from management.runtime_kpi import WORKBOOK_NS

        template = template or Path(__file__).resolve().parents[1] / 'management/web/kpi-template.xlsx'
        labels = ('登录账号','KPI分数','考核档','排名','营收目标完成率','招生','校区KPI平均分')
        columns = dict(zip(labels, 'ABCDEFG'))
        worksheet = 'xl/worksheets/sheet1.xml'
        style_path = 'xl/styles.xml'
        ns = '{' + WORKBOOK_NS + '}'
        output = BytesIO()
        with ZipFile(template) as source, ZipFile(output, 'w', ZIP_DEFLATED) as target:
            sheet = ET.fromstring(source.read(worksheet))
            styles = ET.fromstring(source.read(style_path))
            cell_styles = styles.find(ns + 'cellXfs')
            percent_style = str(len(cell_styles))
            ET.SubElement(cell_styles, ns + 'xf', {'numFmtId': '10'})
            cell_styles.set('count', str(len(cell_styles)))
            sheetdata = sheet.find(ns + 'sheetData')
            sheetdata.clear()
            header = ET.SubElement(sheetdata, ns + 'row', {'r': '1'})
            for label, column in columns.items():
                cell = ET.SubElement(header, ns + 'c', {'r': column + '1', 't': 'inlineStr'})
                ET.SubElement(ET.SubElement(cell, ns + 'is'), ns + 't').text = label
            for index, values in enumerate(teachers, 2):
                row = ET.SubElement(sheetdata, ns + 'row', {'r': str(index)})
                for label, value in zip(('登录账号','KPI分数','考核档','排名','招生'), values):
                    cell = ET.SubElement(row, ns + 'c', {'r': columns[label] + str(index), 't': 'inlineStr'})
                    ET.SubElement(ET.SubElement(cell, ns + 'is'), ns + 't').text = value
                if len(values) > 5:
                    cell = ET.SubElement(row, ns + 'c', {'r': columns['营收目标完成率'] + str(index), 's': percent_style})
                    ET.SubElement(cell, ns + 'v').text = values[5]
                if len(values) > 6 and '校区KPI平均分' in columns:
                    cell = ET.SubElement(row, ns + 'c', {'r': columns['校区KPI平均分'] + str(index), 't': 'inlineStr'})
                    ET.SubElement(ET.SubElement(cell, ns + 'is'), ns + 't').text = values[6]
            updates = {worksheet: ET.tostring(sheet), style_path: ET.tostring(styles)}
            for filename in source.namelist():
                target.writestr(filename, updates.get(filename) or source.read(filename))
        return output.getvalue()

    @staticmethod
    def kpi_sample_workbook(template, details, rankings):
        from io import BytesIO
        from xml.etree import ElementTree as ET
        from zipfile import ZIP_DEFLATED, ZipFile
        from management.runtime_kpi import WORKBOOK_NS

        ns = '{' + WORKBOOK_NS + '}'
        output = BytesIO()
        worksheet = 'xl/worksheets/sheet1.xml'
        with ZipFile(BytesIO(template)) as source, ZipFile(output, 'w', ZIP_DEFLATED) as target:
            sheet = ET.fromstring(source.read(worksheet))
            sheetdata = sheet.find(ns + 'sheetData')
            for row in list(sheetdata)[2:]:
                sheetdata.remove(row)
            for number, (detail, ranking) in enumerate(zip(details, rankings, strict=True), 3):
                row = ET.SubElement(sheetdata, ns + 'row', {'r': str(number)})
                for column, value in {**detail, **ranking}.items():
                    cell = ET.SubElement(row, ns + 'c', {'r': column + str(number), 't': 'inlineStr'})
                    ET.SubElement(ET.SubElement(cell, ns + 'is'), ns + 't').text = value
            merges = sheet.find(ns + 'mergeCells')
            if len(details) > 1 and 'B' not in details[1]:
                ET.SubElement(merges, ns + 'mergeCell', {'ref': 'B3:B4'})
                ET.SubElement(merges, ns + 'mergeCell', {'ref': 'D3:D4'})
            merges.set('count', str(len(merges)))
            for filename in source.namelist():
                target.writestr(filename, ET.tostring(sheet) if filename == worksheet else source.read(filename))
        return output.getvalue()

    def test_kpi_sample_combines_records_by_teacher_without_mixing_campus_results(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import XLSX_TYPE, create_app

        north, south, _, _, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-26T12:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 86400,))
            db.execute("""INSERT INTO users VALUES
                ('teacher-c','org-fiction','fiction-teacher-c','虚构教师丙',TRUE,1,FALSE),
                ('teacher-d','org-fiction','fiction-teacher-d','虚构教师甲',TRUE,1,FALSE);
                INSERT INTO roles VALUES('org-fiction','teacher-c','teacher'),('org-fiction','teacher-d','teacher');""")
            db.execute("INSERT INTO teacher_campuses VALUES('org-fiction','teacher-c',%s),('org-fiction','teacher-d',%s)",
                       (north, south))
        client = TestClient(create_app(self.conninfo, lambda: now, allow_test_client=True))
        reviewer_headers = {'Authorization': 'Bearer ' + reviewer}
        route = '/v1/workbench/kpi'
        template = client.get(route + '-template', headers=reviewer_headers).content
        details = [
            {'A':'1', 'B':'虚构北校区', 'C':'虚构教师甲', 'D':'19.47%', 'S':'70', 'T':'999'},
            {'A':'2', 'C':'虚构教师丙', 'S':'80'},
            {'A':'3', 'B':'虚构南校区', 'C':'虚构教师乙', 'S':'84'},
        ]
        rankings = [
            {'V':'1', 'W':'A', 'X':'100\u200b', 'Y':'虚构南校区', 'Z':'虚构教师乙'},
            {'V':'2', 'W':'B', 'X':'94\u200b', 'Y':'虚构北校区', 'Z':'虚构教师丙'},
            {'V':'3', 'W':'B', 'X':'87\u200b', 'Y':'虚构北校区', 'Z':'虚构教师甲'},
        ]

        def upload(ranking):
            return client.put(route + '-import?month=2026-10',
                              content=self.kpi_sample_workbook(template, details, ranking),
                              headers=dict(reviewer_headers, **{'Content-Type': XLSX_TYPE}))

        mismatched = [dict(rankings[0], Y='虚构北校区'), *rankings[1:]]
        self.assertEqual(422, upload(mismatched).status_code)
        invalid=upload([dict(mismatched[0],V='0',X='bad'),dict(mismatched[1],W=''),mismatched[2]])
        issues=invalid.json()['error']['issues']
        self.assertTrue({'V','W','X','B/C','Y/Z'} <= {issue['column'] for issue in issues})
        self.assertTrue(all(issue['sheet'] for issue in issues))
        response = upload(rankings)
        self.assertEqual(200, response.status_code, response.text)
        draft = response.json()
        self.assertEqual('detail_and_ranking', draft['layout'])
        self.assertEqual(['87', '94', '100'], [item['values'][0] for item in draft['items']])
        self.assertEqual(['75.00', '75.00', '84.00'], [item['campus_average'] for item in draft['items']])
        self.assertEqual([2, 1, 0], [item['ranking_position'] for item in draft['items']])
        self.assertEqual('19.47%', draft['items'][1]['values'][3])
        image_headers = dict(reviewer_headers, **{'Content-Type': 'image/jpeg'})
        north_image, south_image = b'\xff\xd8\xffnorth\xff\xd9', b'\xff\xd8\xffsouth\xff\xd9'
        for campus_id, image in ((north, north_image), (south, south_image)):
            self.assertEqual(200, client.put(route + '-campus-image',
                params={'draft': draft['draft_id'], 'campus': campus_id}, content=image, headers=image_headers).status_code)
        self.assertEqual(200, client.put(route + '-publish', params={'draft': draft['draft_id']},
            content=north_image, headers=image_headers).status_code)
        teacher_headers = {'Authorization': 'Bearer ' + USER_TOKEN}
        result = client.get(route, headers=teacher_headers).json()
        self.assertEqual('75.00', result['image_scope']['average_score'])
        self.assertEqual('87', result['personal']['result']['values'][0])
        self.assertNotIn('虚构教师乙', str(result))
        self.assertEqual(north_image, client.get(route + '-image',
            params={'month': '2026-10', 'revision': 1, 'campus': south}, headers=teacher_headers).content)

    def test_kpi_matches_campus_admin_without_teacher_role_and_reads_selected_campus(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import XLSX_TYPE, create_app

        north, south, campus_admin, other_admin, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-26T12:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 86400,))
            db.execute("""INSERT INTO campus_admin_additional_access(org_id,user_id,campus_id)
                SELECT org_id,id,%s FROM users WHERE login='north-admin'""", (south,))
        client = TestClient(create_app(self.conninfo, lambda: now, allow_test_client=True))
        reviewer_headers = {'Authorization': 'Bearer ' + reviewer}
        route = '/v1/workbench/kpi'
        template = client.get(route + '-template', headers=reviewer_headers).content
        details = [
            {'A':'1', 'B':'虚构北校区', 'C':'north-admin', 'S':'70'},
            {'A':'2', 'B':'虚构南校区', 'C':'north-admin', 'S':'80'},
        ]
        rankings = [
            {'V':'1', 'W':'A', 'X':'91', 'Y':'虚构南校区', 'Z':'north-admin'},
            {'V':'2', 'W':'B', 'X':'85', 'Y':'虚构北校区', 'Z':'north-admin'},
        ]
        xlsx_headers = dict(reviewer_headers, **{'Content-Type': XLSX_TYPE})
        legacy = client.put(route + '-import?month=2026-09', headers=xlsx_headers,
                            content=self.kpi_workbook([('north-admin','94','A','1','9')]))
        self.assertEqual(200, legacy.status_code, legacy.text)
        self.assertEqual([north], [item['campus_id'] for item in legacy.json()['items']])
        response = client.put(route + '-import?month=2026-10', headers=xlsx_headers,
                              content=self.kpi_sample_workbook(template, details, rankings))
        self.assertEqual(200, response.status_code, response.text)
        draft_id = response.json()['draft_id']
        self.assertEqual([north, south], [item['campus_id'] for item in response.json()['items']])
        mismatched = self.kpi_sample_workbook(template,
            [dict(details[0], C='未知甲'), dict(details[1], C='未知乙')],
            [dict(rankings[0], Z='未知乙'), dict(rankings[1], Z='未知甲')])
        errors = client.put(route + '-import?month=2026-10', headers=xlsx_headers, content=mismatched)
        self.assertEqual(422, errors.status_code)
        self.assertEqual('kpi_account', errors.json()['error']['code'])
        self.assertIn('第 3 行', errors.json()['error']['message'])
        self.assertIn('第 4 行', errors.json()['error']['message'])
        issues = errors.json()['error']['issues']
        self.assertEqual([3,4], [item['row'] for item in issues])
        self.assertTrue(all(item['sheet'] and item['column']=='B/C' for item in issues))
        image_headers = dict(reviewer_headers, **{'Content-Type': 'image/jpeg'})
        north_image, south_image = b'\xff\xd8\xffnorth\xff\xd9', b'\xff\xd8\xffsouth\xff\xd9'
        for campus_id, image in ((north, north_image), (south, south_image)):
            result = client.put(route + '-campus-image', params={'draft': draft_id, 'campus': campus_id},
                                content=image, headers=image_headers)
            self.assertEqual(200, result.status_code, result.text)
        self.assertEqual(200, client.put(route + '-publish', params={'draft': draft_id},
            content=north_image, headers=image_headers).status_code)

        def view_as(token, campus_id):
            return {'Authorization': 'Bearer ' + token, 'X-Workbench-Role': 'campus_admin',
                    'X-Workbench-Campus': campus_id}

        image_route = route + '-image?month=2026-10&revision=1'
        north_view, south_view = view_as(campus_admin, north), view_as(campus_admin, south)
        for headers, score, image in ((north_view, '85', north_image), (south_view, '91', south_image)):
            result = client.get(route, headers=headers).json()
            self.assertTrue(result['can_view_personal'])
            self.assertFalse(result['is_teacher'])
            self.assertFalse(result['can_publish'])
            self.assertEqual(score, result['personal']['result']['values'][0])
            self.assertEqual(image, client.get(image_route, headers=headers).content)
        forbidden = view_as(other_admin, north)
        self.assertEqual(403, client.get(route, headers=forbidden).status_code)
        self.assertEqual(403, client.get(image_route, headers=forbidden).status_code)
        self.assertIsNone(client.get(route, headers=view_as(other_admin, south)).json()['personal'])

    def test_kpi_keeps_confirmed_former_staff_in_only_the_correct_campus_and_month(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import XLSX_TYPE, create_app

        north, south, _, _, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-26T12:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 86400,))
            db.execute("""INSERT INTO workbench_kpi_former_staff VALUES
                ('org-fiction','2026-10-01',%s,'虚构离职教师')""", (north,))
        client = TestClient(create_app(self.conninfo, lambda: now, allow_test_client=True))
        route = '/v1/workbench/kpi'
        headers = {'Authorization': 'Bearer ' + reviewer}
        template = client.get(route + '-template', headers=headers).content
        teacher = '虚构离职教师'

        def upload(month, campus):
            workbook = self.kpi_sample_workbook(template,
                [{'A':'1', 'B':campus, 'C':teacher, 'S':'66'}],
                [{'V':'1', 'W':'B', 'X':'81', 'Y':campus, 'Z':teacher}])
            return client.put(route + '-import', params={'month': month}, content=workbook,
                              headers=dict(headers, **{'Content-Type': XLSX_TYPE}))

        self.assertEqual(422, upload('2026-11', '虚构北校区').status_code)
        self.assertEqual(422, upload('2026-10', '虚构南校区').status_code)
        draft = upload('2026-10', '虚构北校区')
        self.assertEqual(200, draft.status_code, draft.text)
        item = draft.json()['items'][0]
        self.assertEqual(north, item['campus_id'])
        self.assertEqual('66.00', item['campus_average'])
        self.assertEqual(teacher, item['name'])
        self.assertTrue(item['former_staff'])
        draft_id = draft.json()['draft_id']
        image = b'\xff\xd8\xfffiction\xff\xd9'
        image_headers = dict(headers, **{'Content-Type': 'image/jpeg'})
        self.assertEqual(422, client.put(route + '-campus-image', params={'draft': draft_id, 'campus': south},
                                        headers=image_headers, content=image).status_code)
        self.assertEqual(200, client.put(route + '-campus-image', params={'draft': draft_id, 'campus': north},
                                        headers=image_headers, content=image).status_code)
        self.assertEqual(200, client.put(route + '-publish', params={'draft': draft_id},
                                        headers=image_headers, content=image).status_code)
        with psycopg.connect(self.conninfo) as db:
            result = db.execute("SELECT payload->'items'->0 FROM workbench_kpi_reports").fetchone()[0]
            self.assertIsNone(result['user_id'])
            self.assertFalse(db.execute('SELECT 1 FROM users WHERE display_name=%s', (teacher,)).fetchone())
        teacher_headers = {'Authorization': 'Bearer ' + USER_TOKEN}
        self.assertIsNone(client.get(route, headers=teacher_headers).json()['personal'])

    def test_kpi_excel_publication_keeps_personal_values_private_and_months_available(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import XLSX_TYPE, create_app

        north, south, campus, _, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-26T12:00:00+08:00').timestamp())
        outside_token = 'wxu_' + 'o' * 43
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 86400,))
            db.execute("""INSERT INTO users VALUES
                ('teacher-c','org-fiction','fiction-teacher-c','虚构教师丙',TRUE,1,FALSE);
                INSERT INTO roles VALUES('org-fiction','teacher-c','teacher')""")
            db.execute("INSERT INTO teacher_campuses VALUES('org-fiction','teacher-c',%s)",(north,))
            db.execute("""INSERT INTO organizations VALUES('org-other','other',1);
                INSERT INTO users VALUES('outside','org-other','outside-teacher','虚构外校教师',TRUE,1,FALSE);
                INSERT INTO roles VALUES('org-other','outside','teacher')""")
            db.execute("INSERT INTO auth_sessions VALUES('outside','org-other','outside',%s,1,%s,NULL)",
                       (token_digest(outside_token), now + 86400))
            db.execute("""INSERT INTO workbench_submissions
                (id,org_id,kind,period_key,subject_key,submitted_by,status,payload,revision,updated_at)
                VALUES('legacy-kpi','org-fiction','kpi','2026-09-01','organization','admin-a',
                       'published','{"rows":[{"teacher":"虚构教师甲","score":"95"}]}',1,1)""")
        client = TestClient(create_app(self.conninfo, lambda: now, allow_test_client=True))
        headers = lambda token: {'Authorization': 'Bearer ' + token}
        reviewing, teacher, other = headers(reviewer), headers(USER_TOKEN), headers(OTHER_USER_TOKEN)
        path = '/v1/workbench/kpi'
        workbook = self.kpi_workbook([('fiction-teacher-a','94.5','A','1','9','0.1947','1'),
                                      ('fiction-teacher-b','82','B','3','4'),
                                      ('fiction-teacher-c','85','B','2','6')])
        image = b'\xff\xd8\xffschool\xff\xd9'
        campus_images = {north: b'\xff\xd8\xffnorth\xff\xd9', south: b'\xff\xd8\xffsouth\xff\xd9'}

        def upload(month, content=workbook, actor=reviewing):
            return client.put(path + '-import', params={'month': month}, content=content,
                              headers=dict(actor, **{'Content-Type': XLSX_TYPE}))

        def publish(draft, actor=reviewing, reason=''):
            return client.put(path + '-publish', params={'draft': draft}, content=image,
                              headers=dict(actor, **{'Content-Type': 'image/jpeg','X-KPI-Reason':reason}))

        def stage(draft, destination, actor=reviewing):
            return client.put(path + '-campus-image', params={'draft': draft, 'campus': destination},
                              content=campus_images.get(destination,image),
                              headers=dict(actor, **{'Content-Type': 'image/jpeg'}))

        template_path = path + '-template'
        self.assertTrue(client.get(template_path, headers=reviewing).content.startswith(b'PK'))
        self.assertEqual(403, client.get(template_path, headers=teacher).status_code)
        self.assertEqual(401, client.get(path).status_code)
        self.assertEqual(403, upload('2026-10', actor=teacher).status_code)
        self.assertEqual(403, upload('2026-10', actor=headers(campus)).status_code)
        self.assertEqual(422, upload('2026-11', b'invalid Excel').status_code)
        self.assertEqual(422, upload('2026-12').status_code)
        self.assertEqual(422, upload('2026-11', self.kpi_workbook(
            [('fiction-missing','94','A','1','9')])).status_code)
        self.assertEqual(404, client.get('/v1/workbench/forms?date=2026-09-01&id=legacy-kpi',
                                         headers=teacher).status_code)
        draft = upload('2026-11')
        self.assertEqual(200, draft.status_code, draft.text)
        self.assertEqual(3, len(draft.json()['items']))
        self.assertEqual(['89.75','82.00','89.75'], [item['campus_average'] for item in draft.json()['items']])
        self.assertNotIn('校区KPI平均分', draft.json()['columns'])
        draft_id = draft.json()['draft_id']
        self.assertEqual([], client.get(path, headers=teacher).json()['months'])
        self.assertEqual(403, publish(draft_id, teacher).status_code)
        self.assertEqual(403, stage(draft_id, north, teacher).status_code)
        self.assertEqual(422, stage(draft_id, 'not-in-draft').status_code)
        self.assertEqual(409, publish(draft_id).status_code)
        self.assertEqual(200, stage(draft_id, north).status_code)
        self.assertEqual(409, publish(draft_id).status_code)
        self.assertEqual(200, stage(draft_id, south).status_code)
        self.assertEqual(200, publish(draft_id).status_code)
        self.assertEqual(200, stage(draft_id, north).status_code)
        self.assertEqual(1, publish(draft_id).json()['revision'])
        history_id = upload('2026-10').json()['draft_id']
        self.assertEqual(200, stage(history_id, north).status_code)
        self.assertEqual(200, stage(history_id, south).status_code)
        self.assertEqual(200, publish(history_id).status_code)
        first = client.get(path, headers=teacher).json()
        self.assertFalse(first['can_publish'])
        self.assertEqual(['2026-11', '2026-10'], [entry['month'] for entry in first['months']])
        self.assertEqual('2026-11', first['month'])
        self.assertEqual('94.5', first['personal']['result']['values'][0])
        self.assertEqual('19.47%', first['personal']['result']['values'][3])
        self.assertNotIn('虚构教师乙', str(first))
        self.assertEqual({'kind':'campus','name':'虚构北校区','available':True,'average_score':'89.75'},
                         first['image_scope'])
        past = client.get(path + '?month=2026-10', headers=other).json()
        self.assertEqual('82', past['personal']['result']['values'][0])
        self.assertEqual('82.00',past['image_scope']['average_score'])
        self.assertNotIn('虚构教师甲', str(past))
        outside = headers(outside_token)
        self.assertEqual([], client.get(path, headers=outside).json()['months'])
        image_path = path + '-image?month=2026-11&revision=1'
        self.assertEqual(404, client.get(image_path, headers=outside).status_code)
        self.assertEqual(401, client.get(image_path).status_code)
        picture = client.get(image_path, headers=other)
        self.assertEqual(campus_images[south], picture.content)
        self.assertEqual(campus_images[north], client.get(image_path + '&campus=' + south, headers=teacher).content)
        self.assertEqual(image, client.get(image_path, headers=reviewing).content)
        self.assertEqual(campus_images[south], client.get(path + '-image?month=2026-10&revision=1', headers=other).content)
        self.assertEqual('image/jpeg', picture.headers['content-type'])
        replacement = upload('2026-11', self.kpi_workbook([('fiction-teacher-a','97','A','1','10')])).json()
        self.assertEqual(1, replacement['revision'])
        self.assertEqual(422, stage(replacement['draft_id'], south).status_code)
        self.assertEqual(200, stage(replacement['draft_id'], north).status_code)
        self.assertIn('移除',[change['kind'] for change in replacement['changes']])
        self.assertEqual(422,publish(replacement['draft_id']).status_code)
        self.assertEqual(1,client.get(path,headers=reviewing).json()['report']['revision'])
        self.assertEqual(2,publish(replacement['draft_id'],reason='verified').json()['revision'])
        self.assertEqual('verified',client.get(path,headers=reviewing).json()['report']['history'][0]['reason'])
        self.assertNotIn('history',client.get(path,headers=teacher).json()['report'])
        self.assertEqual(404, client.get(image_path, headers=other).status_code)
        self.assertEqual(404, client.get(path + '-image?month=2026-11&revision=2', headers=other).status_code)
        self.assertIsNone(client.get(path, headers=other).json()['personal'])
        self.assertEqual('82', client.get(path + '?month=2026-10', headers=other).json()['personal']['result']['values'][0])
        with psycopg.connect(self.conninfo) as db:
            # Older reports may have a school image but no campus image.
            db.execute("DELETE FROM workbench_kpi_campus_images WHERE month='2026-10-01'")
        self.assertEqual(404, client.get(path + '-image?month=2026-10&revision=1', headers=teacher).status_code)
        self.assertFalse(client.get(path + '?month=2026-10', headers=teacher).json()['image_scope']['available'])
        self.assertEqual(image, client.get(path + '-image?month=2026-10&revision=1', headers=reviewing).content)

    def test_workbench_online_templates_campus_lead_and_targets(self):
        from management.runtime_workbench_forms import CAMPUS_WEEK, TEACHER_MONTH
        north, south, campus, other, reviewer = self.permission_fixture()
        clock = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo, row_factory=dict_row) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock + 14 * 86400,))
            campus_id = db.execute("SELECT id FROM users WHERE login='north-admin'").fetchone()['id']
            other_id = db.execute("SELECT id FROM users WHERE login='south-admin'").fetchone()['id']
        at = [clock]
        self.store.clock = lambda: at[0]
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN, '2026-11', dict(
            leads={north: campus_id}, teacher_options=['satisfaction'], last_workday='2026-11-28',
            enrollment_bonus_cents=None))
        self.assertNotIn('campus_week', {t['kind'] for t in self.store.workbench_overview(campus, '2026-11-24')['tasks']})
        self.assertTrue(self.store.workbench_overview(reviewer, '2026-11-24')['weekly_plan_lead_settings'])
        self.assert_problem(403, 'workbench_weekly_plan_leads', self.store.workbench_weekly_plan_leads, campus)
        self.assert_problem(403, 'workbench_weekly_plan_leads', lambda: self.store.workbench_weekly_plan_leads(
                            ADMIN_TOKEN, campus=north, data={'user_id':campus_id}))
        self.assert_problem(422, 'workbench_weekly_plan_lead_invalid', lambda: self.store.workbench_weekly_plan_leads(
                            reviewer, campus=north, data={'user_id':other_id}))
        self.store.workbench_weekly_plan_leads(reviewer,campus=north,data={'user_id':campus_id})
        self.store.workbench_weekly_plan_leads(reviewer,campus=south,data={'user_id':other_id})
        leads = self.store.workbench_weekly_plan_leads(reviewer)['campuses']
        self.assertEqual({north:campus_id,south:other_id}, {item['id']:item['lead_id'] for item in leads})
        overview = self.store.workbench_overview(campus, '2026-11-24')
        self.assertEqual({'campus_week','campus_month','campus_plan','activities'}, {t['kind'] for t in overview['tasks']})
        self.assertEqual(['campus_week'], [t['kind'] for t in self.store.workbench_overview(other, '2026-11-24')['tasks']])
        self.assertTrue(all(row['campus_name'] == '虚构北校区' for row in overview['progress']))
        def report(kind, fields):
            return dict(kind=kind, period='2026-11-24', revision=0, action='submitted', picture_ids=[], upload_ids=[],
                        rows=[{f['key']: '无' if f['type'] == 'text' else '8' for f in fields
                               if not f['optional'] or f['key'] == 'satisfaction'}])
        week_data = report('campus_week', CAMPUS_WEEK)
        self.assertTrue(self.store.workbench_form(campus, 'campus_week', '2026-11-24')['monthly_revenue']['missing'])
        self.assert_problem(409, 'workbench_monthly_revenue_missing', self.store.save_workbench_form, campus, week_data)
        self.assert_problem(403, 'workbench_submit_scope', self.store.save_workbench_form, USER_TOKEN, week_data)
        self.assert_problem(422, 'workbench_picture_scope', self.store.save_workbench_form, campus,
                            dict(week_data,upload_ids=['b'*32]))
        draft = self.store.save_workbench_form(other, dict(week_data, action='draft', rows=[{'new_students':'3'}]))
        self.assertEqual([{'new_students':'3'}], self.store.workbench_form(other, 'campus_week', '2026-11-24')['rows'])
        self.assert_problem(404, 'workbench_missing', self.store.workbench_form, campus, '', '2026-11-24', draft['id'])
        self.assert_problem(404, 'workbench_missing', self.store.workbench_form, reviewer, '', '2026-11-24', draft['id'])
        self.assert_problem(409, 'workbench_monthly_revenue_missing', self.store.save_workbench_form, other,
                            dict(week_data, revision=draft['revision'], rows=[{'new_students':'3'}]))
        at[0] = int(datetime.fromisoformat('2026-11-02T09:00:00+08:00').timestamp())
        self.store.save_workbench_form(campus, dict(week_data, period='2026-11-02'))
        at[0] = clock
        tampered = dict(week_data, rows=[dict(week_data['rows'][0], total_revenue='123')])
        week = self.store.save_workbench_form(campus, tampered)
        self.assert_problem(404, 'workbench_missing', self.store.workbench_form, other, '', '2026-11-24', week['id'])
        owner = self.store.workbench_form(ADMIN_TOKEN, '', '2026-11-24', week['id'])
        self.assertFalse(owner['editable'])
        self.assertEqual('8', owner['rows'][0]['total_revenue'])
        self.assertEqual('review', self.store.workbench_form(reviewer, '', '2026-12-07', week['id'])['action'])
        self.assertIn(week['id'], [record['id'] for record in self.store.workbench_overview(reviewer, '2026-12-07')['records']])
        at[0] = int(datetime.fromisoformat('2026-12-07T09:00:00+08:00').timestamp())
        december = self.store.workbench_form(campus, 'campus_week', '2026-12-07')
        self.assertEqual(dict(month='2026-12', first_week='2026-11-30', locked=True, missing=True, catchup=False),
                         december['monthly_revenue'])
        first_december = self.store.workbench_form(campus, 'campus_week', '2026-12-01')
        self.assertTrue(first_december['monthly_revenue']['catchup'])
        self.assertEqual([{}], first_december['rows'])
        self.assert_problem(422, 'workbench_field', self.store.save_workbench_form, campus,
                            dict(week_data, period='2026-12-01', rows=[{'profit':'9'}]))
        targets = {'total_revenue':'12','total_cost':'3','profit':'9'}
        first = self.store.save_workbench_form(campus, dict(week_data, period='2026-12-01', rows=[targets]))
        self.assertEqual([targets], self.store.workbench_form(campus, 'campus_week', '2026-12-07')['rows'])
        returned = self.store.decide_workbench_form(reviewer, first['id'],
                            {'revision':first['revision'], 'action':'returned', 'note':'请核对目标'})
        self.store.save_workbench_form(campus, dict(week_data, period='2026-12-01', action='draft',
                            revision=returned['revision'], rows=[dict(targets, profit='8')]))
        self.assertEqual([targets], self.store.workbench_form(campus, 'campus_week', '2026-12-07')['rows'])
        self.assertTrue(self.store.workbench_form(other, 'campus_week', '2026-12-07')['monthly_revenue']['missing'])
        self.store.workbench_weekly_plan_leads(reviewer,campus=south,data={'user_id':None})
        self.assertEqual([], self.store.workbench_overview(other, '2026-12-07')['tasks'])
        self.assert_problem(403, 'workbench_submit_scope', self.store.save_workbench_form, other,
                            dict(week_data, period='2026-12-07', action='draft'))
        plan = report('teacher_plan', TEACHER_MONTH)
        at[0] = int(datetime.fromisoformat('2026-11-02T09:00:00+08:00').timestamp())
        incomplete = dict(plan, rows=[dict(plan['rows'][0], satisfaction='')])
        partial = self.store.save_workbench_form(USER_TOKEN,dict(incomplete, action='draft'))
        self.assertEqual('draft',partial['status'])
        self.assert_problem(422, 'workbench_field', self.store.save_workbench_form, USER_TOKEN,
                            dict(incomplete, action='submitted', revision=partial['revision']))
        self.store.save_workbench_form(USER_TOKEN, dict(plan,revision=partial['revision']))
        at[0] = int(datetime.fromisoformat('2026-11-29T09:00:00+08:00').timestamp())
        monthly = self.store.workbench_form(USER_TOKEN, 'teacher_month', '2026-11-24')
        self.assertTrue(monthly['editable'])
        self.assertEqual('8', monthly['targets']['attendance'])
        self.assertEqual('2026-12-03T00:00:00+08:00',
                         datetime.fromtimestamp(monthly['deadline'], datetime.fromisoformat('2000-01-01T00:00:00+08:00').tzinfo).isoformat())

    def test_workbench_month_windows_match_plan_and_report_by_reporting_month(self):
        from management.runtime_workbench_forms import CAMPUS_MONTH, CAMPUS_PLAN, TEACHER_MONTH

        north, _, campus, _, reviewer = self.permission_fixture()
        tz = datetime.fromisoformat('2026-12-01T00:00:00+08:00').tzinfo
        clock = [0]
        self.store.clock = lambda: clock[0]

        def move(stamp):
            clock[0] = int(datetime.fromisoformat(stamp+'+08:00').timestamp())

        def payload(kind, period, fields, figure):
            values = {field['key']: '无' if field['type'] == 'text' else figure
                      for field in fields if not field['optional']}
            return dict(kind=kind, period=period, revision=0, action='submitted',
                        picture_ids=[], upload_ids=[], rows=[values])

        move('2026-12-01T10:00:00')
        with psycopg.connect(self.conninfo, row_factory=dict_row) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock[0] + 80 * 86400,))
            campus_lead = db.execute("SELECT id FROM users WHERE login='north-admin'").fetchone()['id']
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN, '2026-12', dict(
            leads={north:campus_lead}, teacher_options=[], last_workday='2026-12-24',
            enrollment_bonus_cents=None))
        plan = payload('teacher_plan','2026-12-01',TEACHER_MONTH,'31')
        first = next(iter(plan['rows'][0]))
        partial = dict(plan, action='draft', rows=[{first:plan['rows'][0][first]}])
        saved = self.store.save_workbench_form(USER_TOKEN, partial)
        other_device = self.store.workbench_form(USER_TOKEN,'teacher_plan','2026-12-01')
        self.assertEqual(other_device['rows'][0][first], partial['rows'][0][first])
        self.assert_problem(409, 'workbench_changed', self.store.save_workbench_form, USER_TOKEN, partial)
        self.store.save_workbench_form(USER_TOKEN, dict(plan, revision=saved['revision']))
        self.store.save_workbench_form(campus, payload('campus_plan','2026-12-01',CAMPUS_PLAN,'31'))
        january_plan = payload('teacher_plan','2027-01-01',TEACHER_MONTH,'48')
        december_report = payload('teacher_month','2026-12-01',TEACHER_MONTH,'24')
        move('2026-12-29T23:59:59')
        self.assert_problem(409,'workbench_closed',self.store.save_workbench_form,USER_TOKEN,january_plan)
        self.assert_problem(409,'workbench_closed',self.store.save_workbench_form,USER_TOKEN,december_report)

        move('2026-12-30T00:00:00')
        for token,prefix in ((USER_TOKEN,'teacher'),(campus,'campus')):
            tasks = {t['kind']:t for t in self.store.workbench_overview(token,'2026-12-30')['tasks']}
            self.assertEqual('2027-01-01',tasks[prefix+'_plan']['period'])
            self.assertEqual('2026-12-01',tasks[prefix+'_month']['period'])
            self.assertTrue(tasks[prefix+'_plan']['editable'])
            self.assertTrue(tasks[prefix+'_month']['editable'])
        self.store.save_workbench_form(USER_TOKEN,january_plan)
        self.store.save_workbench_form(campus,payload('campus_plan','2027-01-01',CAMPUS_PLAN,'48'))
        move('2027-01-02T23:59:59')
        tasks = {t['kind']:t for t in self.store.workbench_overview(USER_TOKEN,'2027-01-02')['tasks']}
        report = tasks['teacher_month']
        self.assertEqual('2026-12-01',report['period'])
        self.assertTrue(report['editable'])
        self.assertEqual('2027-01-03T00:00:00+08:00',datetime.fromtimestamp(report['deadline'],tz).isoformat())
        form = self.store.workbench_form(USER_TOKEN,'teacher_month',report['period'])
        self.assertEqual('31',form['targets']['attendance'])
        receipt = self.store.save_workbench_form(USER_TOKEN,december_report)
        campus_receipt = self.store.save_workbench_form(campus,payload('campus_month','2026-12-01',CAMPUS_MONTH,'24'))
        visible = self.store.workbench_overview(reviewer,'2027-01-02')['records']
        self.assertNotIn(receipt['id'],{r['id'] for r in visible})
        self.assertIn(campus_receipt['id'],{r['id'] for r in visible if r['reviewable']})
        campus_report = self.store.workbench_form(campus,'campus_month','2026-12-01')
        self.assertEqual('31',campus_report['targets']['attendance'])

        move('2027-01-03T00:00:00')
        self.assert_problem(409,'workbench_closed',self.store.save_workbench_form,OTHER_USER_TOKEN,january_plan)
        self.assert_problem(409,'workbench_closed',self.store.save_workbench_form,OTHER_USER_TOKEN,december_report)

    def test_teacher_month_extensions_keep_previous_report_available_only_for_that_cycle(self):
        from management.runtime_workbench_forms import TEACHER_MONTH

        _, _, campus, _, reviewer = self.permission_fixture()
        clock = [int(datetime.fromisoformat('2026-12-03T12:00:00+08:00').timestamp())]
        self.store.clock = lambda: clock[0]
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock[0] + 60 * 86400,))
            db.execute("""INSERT INTO workbench_teacher_filing_extensions VALUES
                ('org-fiction','teacher_plan','2026-12-01','2026-12-04'),
                ('org-fiction','teacher_month','2026-11-01','2026-12-04')""")
        tasks = {item['kind']:item for item in self.store.workbench_overview(USER_TOKEN,'2026-12-03')['tasks']}
        self.assertEqual('2026-11-01',tasks['teacher_month']['period'])
        self.assertEqual('2026-12-01',tasks['teacher_plan']['period'])
        for item in (tasks['teacher_month'],tasks['teacher_plan']):
            self.assertTrue(item['editable'])
            values={field['key']:'1' for field in TEACHER_MONTH if not field['optional']}
            submission=self.store.save_workbench_form(USER_TOKEN,dict(kind=item['kind'],period=item['period'],
                revision=0,action='submitted',rows=[values],picture_ids=[],upload_ids=[]))
            records=self.store.workbench_overview(campus,'2026-12-03')['records']
            self.assertIn(submission['id'],{row['id'] for row in records})
            records=self.store.workbench_overview(reviewer,'2026-12-03')['records']
            self.assertNotIn(submission['id'],{row['id'] for row in records})

        clock[0] = int(datetime.fromisoformat('2026-12-04T00:00:00+08:00').timestamp())
        report = self.store.workbench_form(OTHER_USER_TOKEN,'teacher_month','2026-11-01')
        self.assertFalse(report['editable'])
        tasks={item['kind']:item for item in self.store.workbench_overview(OTHER_USER_TOKEN,'2026-12-04')['tasks']}
        self.assertEqual('2026-12-01',tasks['teacher_month']['period'])
        clock[0] = int(datetime.fromisoformat('2027-01-03T00:00:00+08:00').timestamp())
        self.assertFalse(self.store.workbench_form(OTHER_USER_TOKEN,'teacher_month','2026-12-01')['editable'])
        self.assertFalse(self.store.workbench_form(OTHER_USER_TOKEN,'teacher_plan','2027-01-01')['editable'])

    def test_teacher_plan_account_extension_only_opens_the_selected_teacher_and_month(self):
        from management.runtime_workbench_forms import TEACHER_MONTH

        _, _, campus, _, reviewer = self.permission_fixture()
        clock = int(datetime.fromisoformat('2026-12-10T10:00:00+08:00').timestamp())
        self.store.clock = lambda: clock
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock + 7 * 86400,))
            db.execute("""INSERT INTO workbench_teacher_plan_account_extensions VALUES
                ('org-fiction','teacher-a','2026-12-01','2026-12-12')""")
        tasks = {row['kind']:row for row in self.store.workbench_overview(USER_TOKEN,'2026-12-10')['tasks']}
        self.assertTrue(tasks['teacher_plan']['editable'])
        self.assertFalse(tasks['teacher_month']['editable'])
        self.assertEqual('2026-12-01', tasks['teacher_plan']['period'])
        self.assertTrue(self.store.workbench_form(USER_TOKEN,'teacher_plan','2026-12-01')['editable'])
        self.assertFalse(self.store.workbench_form(USER_TOKEN,'teacher_plan','2026-11-01')['editable'])
        self.assertFalse(self.store.workbench_form(OTHER_USER_TOKEN,'teacher_plan','2026-12-01')['editable'])
        values = {field['key']:'1' for field in TEACHER_MONTH if not field['optional']}
        data = dict(kind='teacher_plan',period='2026-12-01',revision=0,action='submitted',
                    rows=[values],picture_ids=[],upload_ids=[])
        self.assert_problem(409,'workbench_closed',self.store.save_workbench_form,OTHER_USER_TOKEN,data)
        draft = self.store.save_workbench_form(USER_TOKEN,dict(data,action='draft'))
        self.store.clock = lambda: int(datetime.fromisoformat('2026-12-12T00:00:00+08:00').timestamp())
        self.assert_problem(409,'workbench_closed',self.store.save_workbench_form,USER_TOKEN,
                            dict(data,revision=draft['revision']))
        self.store.clock = lambda: clock
        receipt = self.store.save_workbench_form(USER_TOKEN,dict(data,revision=draft['revision']))
        self.assertTrue(any(row['id']==receipt['id'] and row['reviewable']
                            for row in self.store.workbench_overview(campus,'2026-12-10')['records']))
        self.assertNotIn(receipt['id'], {row['id'] for row in self.store.workbench_overview(reviewer,'2026-12-10')['records']})

    def test_workbench_monthly_review_routes_teacher_and_campus_materials(self):
        from management.runtime_workbench_forms import CAMPUS_MONTH, CAMPUS_PLAN, TEACHER_MONTH

        north, _, campus, other, reviewer = self.permission_fixture()
        clock = [int(datetime.fromisoformat('2026-12-01T10:00:00+08:00').timestamp())]
        self.store.clock = lambda: clock[0]
        with psycopg.connect(self.conninfo, row_factory=dict_row) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock[0] + 60 * 86400,))
            lead = db.execute("SELECT id FROM users WHERE login='north-admin'").fetchone()['id']
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN, '2026-12', dict(
            leads={north:lead}, teacher_options=[], last_workday='2026-12-31', enrollment_bonus_cents=None))

        def submit(token, kind, period, fields, *, revision=0, action='submitted'):
            values = {f['key']: '无' if f['type'] == 'text' else '8' for f in fields if not f['optional']}
            return self.store.save_workbench_form(token, dict(kind=kind, period=period, revision=revision,
                action=action, rows=[values], picture_ids=[], upload_ids=[]))

        def detail(token, receipt):
            return self.store.workbench_form(token, '', '2026-12-01', receipt['id'])

        def overview(token, date='2026-12-01'):
            return {r['id']: r for r in self.store.workbench_overview(token, date)['records']}

        def decide(token, receipt, action='approved', note=''):
            return self.store.decide_workbench_form(token, receipt['id'],
                dict(revision=receipt['revision'], action=action, note=note))

        draft = submit(USER_TOKEN, 'teacher_plan', '2026-12-01', TEACHER_MONTH, action='draft')
        self.assertNotIn(draft['id'], overview(campus))
        self.assert_problem(404, 'workbench_missing', detail, campus, draft)
        plan = submit(USER_TOKEN, 'teacher_plan', '2026-12-01', TEACHER_MONTH, revision=draft['revision'])
        report = submit(USER_TOKEN, 'teacher_month', '2026-11-01', TEACHER_MONTH)
        for item in (plan, report):
            self.assertTrue(overview(campus)[item['id']]['reviewable'])
            self.assertNotIn(item['id'], overview(other))
            self.assertNotIn(item['id'], overview(reviewer))
            self.assertEqual('review', detail(campus, item)['action'])
            self.assert_problem(404, 'workbench_missing', detail, reviewer, item)
            self.assert_problem(404, 'workbench_missing', decide, other, item)
            self.assert_problem(404, 'workbench_missing', decide, reviewer, item)
            self.assert_problem(403, 'workbench_review_scope', decide, USER_TOKEN, item)

        for kind, period, fields in (('campus_plan', '2026-12-01', CAMPUS_PLAN),
                                     ('campus_month', '2026-11-01', CAMPUS_MONTH)):
            record = submit(campus, kind, period, fields)
            self.assertTrue(overview(reviewer)[record['id']]['reviewable'])
            self.assertIsNone(detail(campus, record)['action'])
            self.assertEqual('approved', decide(reviewer, record)['status'])

        self.assert_problem(422, 'workbench_decision', decide, campus, report, 'returned')
        returned = decide(campus, report, 'returned', '补充本月情况')
        self.assertNotIn(report['id'], overview(reviewer))
        clock[0] = int(datetime.fromisoformat('2026-12-10T09:00:00+08:00').timestamp())
        self.assertTrue(detail(USER_TOKEN, report)['editable'])
        report = submit(USER_TOKEN, 'teacher_month', '2026-11-01', TEACHER_MONTH, revision=returned['revision'])
        self.assertTrue(overview(campus, '2026-12-10')[report['id']]['reviewable'])
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE workbench_submissions SET campus_id=NULL WHERE id=%s', (report['id'],))
        self.assertEqual(north, overview(campus, '2026-12-10')[report['id']]['campus_id'])
        for item in (plan, report):
            self.assertEqual('approved', decide(campus, item)['status'])
            self.assertFalse(overview(reviewer)[item['id']]['reviewable'])
            self.assertIn(item['id'], overview(reviewer, '2026-12-10'))
            self.assertIsNone(detail(reviewer, item)['action'])
            self.assert_problem(409, 'workbench_changed', decide, campus, item)

    def test_feedback_sources_follow_real_lessons_and_block_stale_submission(self):
        north,south,_,_,reviewer=self.permission_fixture()
        period='2026-11-23'
        now=int(datetime.fromisoformat('2026-12-02T12:00:00+08:00').timestamp())
        self.store.clock=lambda:now
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+86400,))
            db.execute('UPDATE lessons SET starts_at=%s,ends_at=%s',(now-5*86400,now-5*86400+3600))
            db.execute("INSERT INTO lesson_teachers VALUES('org-fiction','lesson-b','teacher-a','虚构教师甲')")
        kind='feedback_statistics'
        sources=self.store.workbench_form(reviewer,kind,period)['feedback_sources']
        self.assertEqual(3,len(sources))
        self.assertEqual({north,south},{s['campus_id'] for s in sources if s['teacher_id']=='teacher-a'})
        src=next(s for s in sources if s['campus_id']==north)
        self.assertEqual(0,src['leaves'])
        row=dict(teacher_id=src['teacher_id'],campus_id=north,source_key=src['source_key'],absence_contact='不适用')
        data=dict(kind=kind,period=period,revision=0,action='draft',rows=[row],picture_ids=[])
        receipt=self.store.save_workbench_form(reviewer,data)
        row.update(group_feedback='1',private_feedback='2')
        data.update(revision=receipt['revision'],action='submitted')
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE lessons SET starts_at=starts_at+60 WHERE id='lesson-a'")
        self.assert_problem(409,'feedback_source_changed',self.store.save_workbench_form,reviewer,data)
        latest=self.store.workbench_form(reviewer,kind,period)
        row['source_key']=next(s['source_key'] for s in latest['feedback_sources'] if s['campus_id']==north)
        row['absence_contact']='待核实'
        self.assert_problem(422,'feedback_pending',self.store.save_workbench_form,reviewer,data)
        row['absence_contact']='不适用'
        self.store.save_workbench_form(reviewer,data)

    def test_account_handoff_checks_scope_and_lead_before_disable(self):
        north,south,campus,other,_=self.permission_fixture()
        self.assert_problem(403,'admin_required',self.store.account_handoff,USER_TOKEN,'teacher-a')
        from tests.runtime_permission_checks import ADMIN
        impact=self.store.account_handoff(ADMIN,'teacher-a')
        self.assertEqual(['class-a'],[row['id'] for row in impact['classes']])
        self.assertTrue(impact['blocked'])
        with psycopg.connect(self.conninfo) as db:
            user=db.execute("SELECT id FROM users WHERE login='north-admin'").fetchone()[0]
            db.execute("INSERT INTO workbench_weekly_plan_leads VALUES('org-fiction',%s,%s)",(north,user))
        impact=self.store.account_handoff(ADMIN,user)
        self.assertEqual('周计划',impact['duties'][0]['kind'])
        self.assert_problem(409,'plan_handoff_required',self.store.admin_set_account_status,ADMIN,user,
                            self.account_status_data(expected_version=impact['version']))

    def test_workbench_feedback_statistics_selects_teacher_and_preserves_historical_names(self):
        north, _, campus, _, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-12-02T12:00:00+08:00').timestamp())
        self.store.clock = lambda: now
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 86400,))
            db.execute("UPDATE teacher_campuses SET campus_id=%s WHERE user_id='teacher-b'", (north,))
            db.execute("UPDATE users SET display_name='虚构教师甲' WHERE id='teacher-b'")
        period = '2026-11-23'
        kind = 'feedback_statistics'
        for unauthorized in (USER_TOKEN, campus):
            self.assert_problem(404, 'workbench_missing', self.store.workbench_form, unauthorized, kind, period)
        form = self.store.workbench_form(reviewer, kind, period)
        options = {row['id']: row for row in form['feedback_teachers']}
        self.assertEqual(north, options['teacher-a']['campus_id'])
        self.assertNotEqual(options['teacher-a']['label'], options['teacher-b']['label'])
        selected = dict(teacher='显示文本不可改变所选老师', teacher_id='teacher-b', group_feedback='4',
                        absence_contact='是', private_feedback='2')
        legacy = dict(teacher='旧记录原姓名', group_feedback='0', absence_contact='否', private_feedback='1')
        data = dict(kind=kind, period=period, revision=0, action='draft', rows=[selected, legacy], picture_ids=[])
        self.assert_problem(422, 'workbench_feedback_teacher', self.store.save_workbench_form, reviewer,
                            dict(data, rows=[dict(selected, teacher_id='no-such-user')]))
        draft = self.store.save_workbench_form(reviewer, data)
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE users SET active=FALSE WHERE id='teacher-b'")
        restored = self.store.workbench_form(reviewer, kind, period, draft['id'])
        self.assertNotIn('teacher-b', {item['id'] for item in restored['feedback_teachers']})
        self.assertEqual('虚构教师甲', restored['rows'][0]['teacher'])
        self.assertEqual('teacher-b', restored['rows'][0]['teacher_id'])
        self.assertEqual(legacy, restored['rows'][1])
        receipt = self.store.save_workbench_form(reviewer, dict(data, revision=draft['revision'],
            action='submitted', rows=restored['rows']))
        submitted = self.store.workbench_form(reviewer, kind, period, receipt['id'])
        self.assertIsNone(submitted['feedback_teachers'])
        self.assertEqual(restored['rows'], submitted['rows'])

    def test_refunds_review_scope_proof_and_balances(self):
        north,south,campus,other,reviewer=self.permission_fixture()
        renewal=self.store.admin_renewal(campus,self.renewal_data(gifted_units=3))['renewal_id']
        submit,decide=self.store.request_refund,self.store.process_refund
        self.assert_problem(404,'refund_missing',submit,other,'renewal',renewal)
        self.assert_problem(403,'campus_admin_required',submit,USER_TOKEN,'renewal',renewal)
        original=submit(campus,'renewal',renewal)
        self.assertEqual((17,3),(original['paid_left'],original['gift_left']))
        data=dict(purchased_units=5,gifted_units=1,source_ref=original['source_ref'],
                  amount_cents=60000,reason='核实',balance_revision=original['revision'])
        self.assert_problem(422,'refund_excess',submit,campus,'renewal',renewal,dict(data,gifted_units=4))
        rid=submit(campus,'renewal',renewal,data)['id']
        self.assert_problem(409,'refund_pending',submit,campus,'renewal',renewal,data)
        self.assert_problem(409,'refund_changed',decide,campus,rid,'posted','premature')
        self.assert_problem(403,'payroll_reviewer_required',decide,campus,rid,'approved','self')
        self.assertEqual('approved',decide(reviewer,rid,'approved','核实')['status'])
        self.assert_problem(404,'refund_missing',decide,other,rid,'posted','other')
        self.assertEqual('posted',decide(campus,rid,'posted','proof-1')['status'])
        self.assertTrue(decide(campus,rid,'posted','proof-1')['duplicate'])
        updated=submit(campus,'renewal',renewal)
        self.assertEqual((24,196000,12,2),(updated['units'],updated['money_left'],updated['paid_left'],updated['gift_left']))
        self.assertEqual(60000,self.store.admin_monthly_report(campus,'1970-01')['refunds'][0]['amount_cents'])
        self.assertFalse(self.store.admin_monthly_report(other,'1970-01')['refunds'])
        self.assert_problem(409,'refund_stale',submit,campus,'renewal',renewal,data)
        enrolled=self.store.admin_create_student(campus,self.enrollment_data(recommended_teacher_id='teacher-a',
             trial_teacher_id='teacher-a',amount_cents=300000,gifted_units=2))['enrollment_id']
        fact=submit(campus,'enrollment',enrolled)
        full=dict(data,source_ref=fact['source_ref'],purchased_units=10,gifted_units=2,
                  amount_cents=300000,balance_revision=fact['revision'])
        rid=submit(campus,'enrollment',enrolled,full)['id']
        decide(reviewer,rid,'approved','核对无误')
        self.assert_problem(409,'refund_proof',decide,campus,rid,'posted','proof-1')
        decide(campus,rid,'posted','proof-2')
        self.assertEqual(0,submit(campus,'enrollment',enrolled)['units'])
        self.assertEqual(2,len(self.store.payroll_preview(reviewer,'1970-01')['refunds']))
        self.assertEqual(300000,self.read('SELECT amount_cents FROM enrollment_payments WHERE enrollment_id=%s',(enrolled,))['amount_cents'])
        self.assertEqual(2,self.read("SELECT count(*) AS n FROM balance_ledger WHERE kind='reversal'")['n'])
        self.assert_problem(422,'refund_excess',submit,campus,'enrollment',enrolled,
                            dict(full,balance_revision=submit(campus,'enrollment',enrolled)['revision']))
        rid=submit(campus,'renewal',renewal,dict(data,balance_revision=updated['revision']))['id']
        self.store.admin_renewal(campus,self.renewal_data(command='next-command',source='next-source'))
        self.assert_problem(409,'refund_stale',decide,reviewer,rid,'approved','余额变动')
        self.assertEqual('rejected',decide(reviewer,rid,'rejected','余额变动')['status'])

    def test_course_accounts_link_without_moving_history_or_units(self):
        north,south,campus,other,reviewer=self.permission_fixture()
        accounts=self.store.course_accounts
        self.assert_problem(403,'campus_admin_required',accounts,USER_TOKEN,'student-a')
        self.assert_problem(404,'campus_scope',accounts,other,'student-a')
        info=accounts(campus,'student-a')
        self.assertEqual(10,info['items'][0]['units'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("""INSERT INTO classes(id,org_id,name,course_id,created_at,campus_id)
                VALUES ('class-new','org-fiction','虚构独立课程','course-b',1,%s)""",(north,))
        new=self.enrollment_data(class_id='class-new',name='虚构学生甲',opening_units=5,
            recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a',amount_cents=1000,
            linked_student_id='student-a',account_version=info['version'])
        result=self.store.admin_create_student(campus,new)
        target=result['student_id']
        self.assertEqual(target,self.store.admin_create_student(campus,new)['student_id'])
        linked=accounts(campus,'student-a')
        self.assertEqual([5,10],sorted(i['units'] for i in linked['items'] if i['linked']))
        self.store.admin_renewal(campus,self.renewal_data())
        change=dict(action='unlink',target_id=target,version=linked['version'],reason='虚构核实')
        self.assert_problem(409,'account_changed',accounts,campus,'student-a',change)
        change['version']=accounts(campus,'student-a')['version']
        separate=accounts(campus,'student-a',change)
        self.assertEqual([30],[i['units'] for i in separate['items'] if i['linked']])
        self.assertEqual([5],[i['units'] for i in separate['items'] if i['available']])
        change.update(action='link',version=separate['version'])
        self.assertEqual([5,30],sorted(i['units'] for i in accounts(campus,'student-a',change)['items'] if i['linked']))

    def test_reward_adjustments_independent_amounts_and_publication(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        north, _, campus, other, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+60*86400,))
            db.execute("UPDATE teacher_campuses SET campus_id=%s WHERE user_id='teacher-b'",(north,))
        self.store.clock = lambda: now
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN,'2026-11',dict(
            leads={north:self.store.me(campus)['id']},teacher_options=[],last_workday=None,enrollment_bonus_cents=10000))
        eid=self.store.admin_create_student(campus,self.enrollment_data(occurred_at=now,
            recommended_teacher_id='teacher-a',trial_teacher_id='teacher-b',amount_cents=300000))['enrollment_id']
        rid=self.store.admin_renewal(campus,self.renewal_data(occurred_at=now,campus_id=north))['renewal_id']
        adjust=self.store.adjust_reward
        proposal=dict(action='requested',month='2026-11',expected_revision=0,
                      expected_cents=10000,proposed_cents=8001,reason='虚构核对说明')
        self.assert_problem(409,'adjustment_ineligible',adjust,campus,'enrollment',eid,proposal)
        self.store.decide_enrollment_bonus(reviewer,eid,dict(action='confirmed',expected_cents=10000))
        self.assert_problem(404,'adjustment_missing',adjust,other,'enrollment',eid,proposal)
        self.assert_problem(403,'adjustment_operator',adjust,reviewer,'enrollment',eid,proposal)
        self.assert_problem(422,'adjustment_invalid',adjust,campus,'enrollment',eid,dict(proposal,reason=' '))
        self.assert_problem(409,'adjustment_changed',adjust,campus,'enrollment',eid,dict(proposal,month='2026-10'))
        client=TestClient(create_app(self.conninfo,self.store.clock,allow_test_client=True))
        path=f'/v1/workbench/rewards/enrollment/{eid}/adjustment'
        auth={'Authorization':'Bearer '+campus}
        self.assertEqual(422,client.put(path,headers=auth,json=dict(proposal,proposed_cents=10.5)).status_code)
        result=client.put(path,headers=auth,json=proposal)
        self.assertEqual(200,result.status_code,result.text)
        self.assertEqual(10000,result.json()['cents'])
        self.assert_problem(409,'adjustment_changed',adjust,campus,'enrollment',eid,proposal)
        approve=dict(proposal,expected_revision=1,action='approved',reason='核对完成')
        self.assert_problem(403,'independent_review',adjust,campus,'enrollment',eid,approve)
        self.assert_problem(409,'adjustment_changed',adjust,reviewer,'enrollment',eid,dict(approve,proposed_cents=9000))
        self.assert_problem(409,'adjustment_pending',adjust,campus,'enrollment',eid,dict(proposal,expected_revision=1))
        self.assertEqual(1,self.store.workbench_enrollment(reviewer,'2026-11-24',True,True)['summary']['pending_adjustments'])
        item=self.store.workbench_enrollment(reviewer,'2026-11-24',True)['enrollments'][0]
        self.assertTrue(item['adjustment']['can_review'])
        self.assertEqual(10000,item['cents'])
        self.store.clock=lambda:now+10*86400
        preview=self.store.payroll_preview(reviewer,'2026-11')
        publish=dict(month='2026-11',source_digest=preview['source_digest'],adjustments=[],command_ref='publish-adjusted')
        self.assert_problem(409,'payroll_bonus_pending',self.store.publish_payroll,reviewer,publish)
        self.assertEqual(8001,adjust(reviewer,'enrollment',eid,approve)['cents'])
        self.assert_problem(409,'adjustment_changed',adjust,reviewer,'enrollment',eid,approve)
        renewal=dict(proposal,expected_cents=5000,proposed_cents=2500)
        for rev,action in enumerate(['withdrawn','rejected','approved']):
            adjust(campus,'renewal',rid,dict(renewal,expected_revision=2*rev))
            decision=dict(renewal,action=action,expected_revision=2*rev+1)
            result=adjust(campus if action=='withdrawn' else reviewer,'renewal',rid,decision)
            self.assertEqual(2500 if action=='approved' else 5000,result['cents'])
        reviewed=self.store.workbench_enrollment(campus,'2026-11-24')['renewals'][0]
        self.assertEqual(6,len(reviewed['adjustment']['history']))
        self.assertEqual(2500,reviewed['renewal_bonus_cents'])
        self.assertEqual(5000,self.read('SELECT renewal_bonus_cents FROM renewal_records WHERE id=%s',(rid,))['renewal_bonus_cents'])
        self.assertEqual(10000,self.read('SELECT cents FROM enrollment_bonus_claims WHERE enrollment_id=%s',(eid,))['cents'])
        preview=self.store.payroll_preview(reviewer,'2026-11')
        totals={r['id']:r for r in preview['items']}
        self.assertEqual(4000,totals['teacher-a']['enrollment_bonus_cents'])
        self.assertEqual(4001,totals['teacher-b']['enrollment_bonus_cents'])
        self.assertEqual(2500,totals['teacher-a']['renewal_bonus_cents'])
        self.assert_problem(409,'payroll_changed',self.store.publish_payroll,reviewer,publish)
        self.store.publish_payroll(reviewer,dict(publish,source_digest=preview['source_digest']))
        self.assert_problem(409,'payroll_published',adjust,campus,'renewal',rid,dict(renewal,expected_revision=6,expected_cents=2500,proposed_cents=0))
        self.assertFalse(self.store.workbench_enrollment(campus,'2026-11-24')['renewals'][0]['adjustment']['can_request'])

    def test_bonus_return_requires_operator_and_fresh_independent_review(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app

        north, _, campus, other, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+86400,))
        self.store.clock = lambda: now
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN, '2026-11', dict(
            leads={north:self.store.me(campus)['id']}, teacher_options=[], last_workday=None, enrollment_bonus_cents=10000))
        record = self.store.admin_create_student(campus,self.enrollment_data(
            occurred_at=now,recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a'))
        eid,decide = record['enrollment_id'],self.store.decide_enrollment_bonus
        request = dict(action='returned',note='请核对凭证')
        reply = dict(action='supplemented',note='已核对凭证 A-100',expected_revision=1)
        confirm = dict(action='confirmed',expected_cents=10000)
        self.assert_problem(409,'bonus_review_state',decide,campus,eid,dict(reply,expected_revision=0))
        self.assert_problem(422,'workbench_bonus_reason',decide,reviewer,eid,dict(request,note=' '))
        client = TestClient(create_app(self.conninfo,lambda:now,allow_test_client=True))
        url = f'/v1/workbench/enrollment/{eid}/bonus'
        auth = {'Authorization':'Bearer '+reviewer}
        self.assertEqual(422,client.put(url,headers=auth,json=dict(request,expected_revision=-1)).status_code)
        self.assertEqual(422,client.put(url,headers=auth,json=dict(request,action='override')).status_code)
        response = client.put(url,headers=auth,json=request)
        self.assertEqual(200,response.status_code,response.text)
        self.assertTrue(response.json()['awaiting_supplement'])
        with self.assertRaises(psycopg.errors.RaiseException), psycopg.connect(self.conninfo) as db:
            db.execute('DELETE FROM enrollment_bonus_exchanges WHERE enrollment_id=%s',(eid,))
        self.assert_problem(409,'bonus_revision_changed',decide,reviewer,eid,request)
        self.assert_problem(409,'bonus_review_state',decide,reviewer,eid,dict(confirm,expected_revision=1))
        self.assert_problem(409,'bonus_review_state',decide,reviewer,eid,dict(action='excluded',note='test',expected_revision=1))
        for who in (reviewer,other):
            self.assert_problem(403,'bonus_operator_required',decide,who,eid,reply)
            self.assertFalse(self.store.workbench_overview(who,'2026-12-01')['bonus_corrections'])
        tasks = self.store.workbench_overview(campus,'2026-12-01')['bonus_corrections']
        self.assertEqual(('2026-11-23',1),(str(tasks[0]['week']),tasks[0]['total']))
        row = self.store.workbench_enrollment(campus,'2026-11-24')['enrollments'][0]
        self.assertTrue(row['can_supplement'])
        self.assertEqual(request['note'],row['exchanges'][0]['note'])
        self.assert_problem(422,'workbench_bonus_reason',decide,campus,eid,dict(reply,note=''))
        response = client.put(url,headers={'Authorization':'Bearer '+campus},json=reply)
        self.assertEqual(200,response.status_code,response.text)
        self.assertEqual(2,response.json()['review_revision'])
        self.assert_problem(409,'bonus_revision_changed',decide,campus,eid,reply)
        self.assert_problem(409,'bonus_revision_changed',decide,reviewer,eid,confirm)
        self.assertFalse(self.store.workbench_overview(campus,'2026-12-01')['bonus_corrections'])
        self.assertEqual(1,self.store.payroll_preview(reviewer,'2026-11')['pending_bonus_count'])
        decide(reviewer,eid,dict(request,expected_revision=2))
        decide(campus,eid,dict(reply,expected_revision=3))
        self.assert_problem(409,'bonus_revision_changed',decide,reviewer,eid,dict(confirm,expected_revision=2))
        decide(reviewer,eid,dict(confirm,expected_revision=4))
        row = self.store.workbench_enrollment(reviewer,'2026-11-01',monthly=True)['enrollments'][0]
        self.assertEqual([1,2,3,4],[x['revision'] for x in row['exchanges']])
        self.assertEqual(row['reviewed_by'],row['exchanges'][0]['by'])
        self.assertEqual((10000,now),(row['cents'],row['decided_at']))
        self.assertEqual(12,self.read('SELECT units FROM student_balances WHERE student_id=%s',(record['student_id'],))['units'])

    def test_bonus_handoff_respects_campus_revocation_and_future_review_conflicts(self):
        from management.runtime_service import WorkbenchToken
        north, south, campus, other, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+86400,))
        self.store.clock = lambda: now
        original, successor = self.store.me(campus)['id'], self.store.me(other)['id']
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN,'2026-11',dict(
            leads={north:original},teacher_options=[],last_workday=None,enrollment_bonus_cents=10000))
        receipt = self.store.admin_create_student(campus,self.enrollment_data(occurred_at=now,
            recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a',amount_cents=300000))
        eid,decide = receipt['enrollment_id'],self.store.decide_enrollment_bonus
        decide(reviewer,eid,dict(action='returned',note='请补凭证'))
        reply = dict(action='supplemented',note='已核对原单',expected_revision=1)
        def inbox(who):
            return self.store.workbench_overview(who,'2026-12-10')['bonus_corrections']
        def detail(who):
            return self.store.workbench_enrollment(who,'2026-11-24')['enrollments'][0]
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE users SET active=false WHERE id=%s',(original,))
        self.assertTrue(detail(reviewer)['missing_delegate'])
        self.assertFalse(inbox(other))
        self.assert_problem(403,'bonus_operator_required',decide,other,eid,reply)
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO campus_admin_additional_access VALUES('org-fiction',%s,%s)",(successor,north))
        local = WorkbenchToken(other,'campus_admin',north)
        self.assertFalse(inbox(other))
        self.assertEqual(1,inbox(local)[0]['total'])
        self.assertTrue(detail(local)['can_supplement'])
        self.assertEqual('请补凭证',detail(local)['exchanges'][0]['note'])
        self.assertFalse(detail(reviewer)['missing_delegate'])
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE users SET active=true WHERE id=%s',(original,))
        self.assertFalse(inbox(local))
        self.assertFalse(detail(local)['exchanges'])
        self.assert_problem(403,'bonus_operator_required',decide,local,eid,reply)
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE organization_staff_access SET campus_id=%s WHERE user_id=%s',(south,original))
        self.assertTrue(detail(local)['needs_handoff'])
        decide(local,eid,reply)
        self.assert_problem(409,'bonus_revision_changed',decide,local,eid,reply)
        self.assertFalse(inbox(local))
        row = detail(reviewer)
        self.assertEqual('north-admin',row['operator'])
        self.assertTrue(row['exchanges'][1]['delegated'])
        self.assertEqual('south-admin',row['exchanges'][1]['by'])
        self.assertNotIn('actor_id',row['exchanges'][1])
        with psycopg.connect(self.conninfo) as db:
            db.execute("""UPDATE organization_staff_access SET role='performance_reviewer',campus_id=NULL
                WHERE user_id=%s""",(successor,))
            db.execute('UPDATE organization_staff_access SET campus_id=%s WHERE user_id=%s',(north,original))
        confirmation = dict(action='confirmed',expected_revision=2,expected_cents=10000)
        self.assertTrue(detail(other)['needs_other_reviewer'])
        self.assert_problem(403,'independent_review',decide,other,eid,confirmation)
        decide(reviewer,eid,confirmation)
        proposal = dict(action='requested',month='2026-11',expected_revision=0,
                        expected_cents=10000,proposed_cents=8000,reason='虚构核对')
        self.store.adjust_reward(campus,'enrollment',eid,proposal)
        self.assertFalse(detail(other)['adjustment']['can_review'])
        self.assert_problem(403,'independent_review',self.store.adjust_reward,other,'enrollment',eid,
                            dict(proposal,action='approved',expected_revision=1))
        self.assertTrue(detail(reviewer)['adjustment']['can_review'])
        self.assertEqual(300000,detail(reviewer)['amount_cents'])
        self.assertEqual(12,self.read('SELECT units FROM student_balances WHERE student_id=%s',(receipt['student_id'],))['units'])

    def test_bonus_handoff_excludes_returning_reviewer_and_beneficiary_after_role_change(self):
        from management.runtime_service import WorkbenchToken
        north, _, campus, _, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+86400,))
        self.store.clock = lambda: now
        original, returned_by = self.store.me(campus)['id'],self.store.me(reviewer)['id']
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN,'2026-11',dict(
            leads={north:original},teacher_options=[],last_workday=None,enrollment_bonus_cents=10000))
        eid = self.store.admin_create_student(campus,self.enrollment_data(occurred_at=now,
            recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a',amount_cents=300000))['enrollment_id']
        decide = self.store.decide_enrollment_bonus
        decide(reviewer,eid,dict(action='returned',note='核实资料'))
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE users SET active=false WHERE id=%s',(original,))
            db.execute("""UPDATE organization_staff_access SET role='campus_admin',campus_id=%s
                WHERE user_id=%s""",(north,returned_by))
            db.execute("INSERT INTO organization_staff_access VALUES('org-fiction','teacher-a','campus_admin',%s)",(north,))
        for token in (reviewer, USER_TOKEN):
            local = WorkbenchToken(token,'campus_admin',north)
            self.assertFalse(self.store.workbench_overview(local,'2026-12-01')['bonus_corrections'])
            row = self.store.workbench_enrollment(local,'2026-11-24')['enrollments'][0]
            self.assertTrue(row['missing_delegate'])
            self.assertFalse(row['can_supplement'])
            self.assertFalse(row['exchanges'])
            self.assert_problem(403,'bonus_operator_required',decide,local,eid,
                                dict(action='supplemented',note='未经授权',expected_revision=1))

    def test_reward_backup_is_local_and_revocable(self):
        from tests.runtime_permission_checks import PASSWORD
        north,south,campus,other,reviewer = self.permission_fixture()
        self._upgrade_owner_duties_from_legacy()
        owner = self.store.login('', 'fiction-admin-a', PASSWORD, 'owner')['access_token']
        now = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+86400,))
        self.store.clock = lambda: now
        self.store.reward_rules(owner,dict(campus_id=north,starts_on='2026-11-01',enrollment_cents=10000,
                                           renewal_cents=5000,referral_percent=50))
        self.assertTrue(self.store.reward_rules(owner)['backups'])
        self.assert_problem(403,'registration_scope',self.store.registration_rates,campus,south)
        self.assert_problem(403,'registration_scope',self.store.registration_rates,USER_TOKEN,north)
        self.assertEqual(self.store.registration_rates(campus),self.store.registration_rates(reviewer,north))
        board = self.store.workbench_enrollment(reviewer,'2026-11-01',monthly=True)
        self.assertFalse(board['payroll_published'])
        self.assertEqual(board['rates'][0]['enrollment_cents'],10000)
        student = self.store.admin_create_student(reviewer,self.enrollment_data(
            recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a',campus_id=north,amount_cents=300000,occurred_at=now))
        decide = self.store.decide_enrollment_bonus
        eid = student['enrollment_id']
        decision = dict(action='confirmed',note='',expected_cents=10000)
        self.assert_problem(403,'independent_review',decide,reviewer,eid,decision)
        self.assertTrue(self.store.workbench_enrollment(reviewer,'2026-11-24')['enrollments'][0]['missing_reviewer'])
        self.assert_problem(403,'payroll_reviewer_required',decide,campus,eid,decision)
        admin_id = self.store.me(campus)['id']
        self.assert_problem(422,'invalid_backup',self.store.set_reward_backup,owner,south,admin_id)
        self.store.set_reward_backup(owner,north,admin_id)
        self.assertTrue(self.store.workbench_enrollment(campus,'2026-11-24')['enrollments'][0]['can_backup_review'])
        self.assertFalse(self.store.workbench_enrollment(reviewer,'2026-11-24')['enrollments'][0]['missing_reviewer'])
        self.assert_problem(403,'payroll_reviewer_required',decide,other,eid,decision)
        decide(campus,eid,dict(action='returned',note='补充凭证'))
        decide(reviewer,eid,dict(action='supplemented',note='已核对',expected_revision=1))
        decision['expected_revision'] = 2
        self.assert_problem(403,'independent_review',decide,reviewer,eid,decision)
        self.assertEqual('confirmed',decide(campus,eid,decision)['status'])
        proposal=dict(action='requested',month='2026-11',expected_cents=10000,proposed_cents=0,
                      expected_revision=0,reason='核对取消奖励')
        adjust=self.store.adjust_reward
        adjust(reviewer,'enrollment',eid,proposal)
        cancel=dict(proposal,action='approved',expected_revision=1)
        self.assert_problem(403,'independent_review',adjust,reviewer,'enrollment',eid,cancel)
        self.assertTrue(self.store.workbench_enrollment(campus,'2026-11-24')['enrollments'][0]['adjustment']['can_review'])
        self.store.set_reward_backup(owner,north,None)
        self.assert_problem(403,'backup_scope',adjust,campus,'enrollment',eid,cancel)
        self.store.set_reward_backup(owner,north,admin_id)
        adjust(campus,'enrollment',eid,cancel)
        self.assertEqual(0,sum(r.get('enrollment_bonus_cents',0) for r in self.store.payroll_preview(reviewer,'2026-11')['items']))
        restore=dict(proposal,expected_revision=2,expected_cents=0,proposed_cents=10000,reason='复核恢复奖励')
        adjust(reviewer,'enrollment',eid,restore)
        adjust(campus,'enrollment',eid,dict(restore,expected_revision=3,action='approved'))
        self.store.set_reward_backup(owner,north,None)
        self.assert_problem(403,'payroll_reviewer_required',decide,campus,eid,decision)
        self.assertEqual(5000,self.store.admin_renewal(campus,self.renewal_data(campus_id=north,occurred_at=now))['renewal_bonus_cents'])
        preview = self.store.payroll_preview(reviewer,'2026-11')
        self.assertEqual(10000,sum(r.get('enrollment_bonus_cents',0) for r in preview['items']))

    def test_campus_rule_payment_and_independent_review(self):
        from tests.runtime_permission_checks import PASSWORD
        north,south,campus,other,reviewer = self.permission_fixture()
        self._upgrade_owner_duties_from_legacy()
        owner = self.store.login('', 'fiction-admin-a', PASSWORD, 'owner')['access_token']
        now = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(now+86400,))
        self.store.clock = lambda: now
        rule = dict(campus_id=north,starts_on='2026-11-01',enrollment_cents=0,renewal_cents=0,referral_percent=50)
        self.assert_problem(403,'owner_required',self.store.reward_rules,campus,rule)
        data = self.enrollment_data(occurred_at=now,recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a')
        record = self.store.admin_create_student(campus,data)
        payment = dict(amount_cents=300000,note='test receipt',paid_on='2026-11-23')
        fill = self.store.fill_enrollment_payment
        eid = record['enrollment_id']
        self.assert_problem(404,'payment_missing',fill,other,eid,payment)
        self.assert_problem(422,'invalid_receipt_date',fill,campus,eid,dict(payment,paid_on='2026-11-25'))
        fill(campus,eid,payment)
        self.assertEqual('2026-11-23',self.store.admin_monthly_report(campus,'2026-11')['enrollments'][0]['paid_on'])
        self.assert_problem(409,'payment_exists',fill,campus,eid,payment)
        self.assertEqual(12,self.read('SELECT units FROM student_balances WHERE student_id=%s',(record['student_id'],))['units'])
        self.assertEqual(300000,self.store.workbench_enrollment(reviewer,'2026-11-01',True,True)['summary']['enrollment_amount_cents'])
        self.assertEqual(300000,self.store.admin_monthly_report(campus,'2026-11')['enrollments'][0]['amount_cents'])
        self.store.reward_rules(owner,rule)
        self.assertEqual('excluded',self.read('SELECT status FROM enrollment_bonus_claims')['status'])
        paid = self.store.admin_renewal(campus,self.renewal_data(campus_id=north,occurred_at=now))
        self.assertEqual(0,paid['renewal_bonus_cents'])
        self.assertEqual('teacher-a',self.read('SELECT followup_teacher_id FROM renewal_records')['followup_teacher_id'])
        for kind,key in [('renewal',paid['renewal_id']),('enrollment',eid)]:
            self.assert_problem(409,'adjustment_ineligible',self.store.adjust_reward,campus,kind,key,
                dict(action='requested',expected_revision=0,month='2026-11',expected_cents=0,proposed_cents=100,reason='test'))
        self.assert_problem(409,'rule_date',self.store.reward_rules,owner,rule)

    def test_workbench_registration_rewards_go_to_the_recorded_teachers_once_per_payment(self):
        north, _, campus, other, reviewer = self.permission_fixture()
        start = int(datetime.fromisoformat('2026-11-24T09:00:00+08:00').timestamp())
        with psycopg.connect(self.conninfo, row_factory=dict_row) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (start + 60 * 86400,))
            campus_id = db.execute("SELECT id FROM users WHERE login='north-admin'").fetchone()['id']
            db.execute("UPDATE teacher_campuses SET campus_id=%s WHERE user_id='teacher-b'", (north,))
        self.store.clock = lambda: start
        data = self.enrollment_data(occurred_at=start, recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a')
        self.assert_problem(403, 'campus_admin_required', self.store.admin_create_student, ORGANIZATION_ADMIN_TOKEN, data)
        self.assert_problem(404, 'class_missing', self.store.admin_create_student, other, data)
        enrollment = self.store.admin_create_student(campus, data)['enrollment_id']
        self.assertTrue(self.store.admin_create_student(campus, data)['duplicate'])
        second_enrollment = self.store.admin_create_student(campus, dict(data, external_ref='fiction-split',
            source_ref='fiction-split-source', command_ref='fiction-split-command', trial_teacher_id='teacher-b'))['enrollment_id']
        self.assertEqual([], self.store.workbench_enrollment(other, '2026-11-24')['enrollments'])
        detail = self.store.workbench_enrollment(reviewer, '2026-11-24')['enrollments'][0]
        self.assertEqual(('pending','五年级','010-00000000'), (detail['status'],detail['grade'],detail['contact']))
        self.assertEqual([], self.store.workbench_enrollment(ADMIN_TOKEN, '2026-11-24')['enrollments'])
        paid = self.renewal_data(occurred_at=start, campus_id=north)
        self.assert_problem(422, 'renewal_followup_required', self.store.admin_renewal, campus,
                            dict(paid, followup_teacher_id=None))
        renewed = self.store.admin_renewal(campus, paid)['renewal_id']
        self.assertTrue(self.store.admin_renewal(campus, paid)['duplicate'])
        another = self.renewal_data('second-paid', 'second-receipt', occurred_at=start, campus_id=north)
        self.assertEqual(5000, self.store.admin_renewal(campus, another)['renewal_bonus_cents'])
        free = self.renewal_data('free-renewal', 'free-receipt', occurred_at=start, campus_id=north,
                                amount_cents=0, followup_teacher_id=None)
        self.assertEqual(0, self.store.admin_renewal(campus, free)['renewal_bonus_cents'])
        monthly = self.store.workbench_enrollment(reviewer, '2026-11-30', monthly=True, summary_only=True)
        self.assertEqual({'month':'2026-11','summary':dict(pending_adjustments=0,refund_cents=0,new_students=2,pending_enrollment_bonuses=2,
            renewal_students=1,renewal_events=3,renewal_amount_cents=512000,
            enrollment_amount_cents=0,unrecorded_enrollment_amounts=2)}, monthly)
        december = self.store.workbench_enrollment(reviewer, '2026-12-01', monthly=True, summary_only=True)
        self.assertTrue(all(value==0 for value in december['summary'].values()))
        self.assert_problem(403, 'payroll_reviewer_required', self.store.workbench_enrollment,
                            campus, '2026-11-30', True, True)
        self.assert_problem(403, 'workbench_enrollment_scope', self.store.workbench_enrollment,
                            USER_TOKEN, '2026-11-30', True, True)
        monthly_rows = self.store.workbench_enrollment(reviewer, '2026-11-30', monthly=True)
        self.assertIn(north, {item['id'] for item in monthly_rows['campuses']})
        self.assertTrue(all(row['campus_id']==north for row in monthly_rows['enrollments']+monthly_rows['renewals']))
        self.assertTrue(all(row['amount_cents'] is None for row in monthly_rows['enrollments']))
        self.assertEqual(512000, sum(row['amount_cents'] for row in monthly_rows['renewals']))
        details = dict(grade='五年级', contact='010-00000000', previous_course='原课程')
        self.assert_problem(404, 'renewal_missing', self.store.supplement_workbench_renewal, other, renewed, details)
        self.store.supplement_workbench_renewal(campus, renewed, details)
        renewal = next(row for row in self.store.workbench_enrollment(reviewer, '2026-11-24')['renewals'] if row['id']==renewed)
        self.assertEqual(details, {key: renewal[key] for key in details})
        self.assertEqual(('虚构教师甲',5000), (renewal['followup_teacher'],renewal['renewal_bonus_cents']))
        self.assertEqual(256000, self.read('SELECT amount_cents FROM renewal_records WHERE id=%s', (renewed,))['amount_cents'])
        decision = dict(action='confirmed', note='', expected_cents=10000)
        self.assert_problem(403, 'payroll_reviewer_required', self.store.decide_enrollment_bonus,
                            campus,enrollment,decision)
        self.assert_problem(409, 'workbench_bonus_unset', self.store.decide_enrollment_bonus,
                            reviewer, enrollment, decision)
        self.store.workbench_config(ORGANIZATION_ADMIN_TOKEN, '2026-11', dict(
            leads={north:campus_id}, teacher_options=[], last_workday=None, enrollment_bonus_cents=10000))
        self.store.clock = lambda: start + 10 * 86400
        self.assert_problem(409, 'workbench_bonus_changed', self.store.decide_enrollment_bonus,
                            reviewer, enrollment, dict(decision, expected_cents=2400))
        preview = self.store.payroll_preview(reviewer, '2026-11')
        self.assertEqual(2, preview['pending_bonus_count'])
        publish = dict(month='2026-11', source_digest=preview['source_digest'], adjustments=[], command_ref='bonus-payroll')
        self.assert_problem(409, 'payroll_bonus_pending', self.store.publish_payroll, reviewer,publish)
        self.store.decide_enrollment_bonus(reviewer,enrollment,decision)
        self.store.decide_enrollment_bonus(reviewer,enrollment,decision)
        self.store.decide_enrollment_bonus(reviewer,second_enrollment,decision)
        verified = self.store.payroll_preview(reviewer, '2026-11')
        publish['source_digest'] = verified['source_digest']
        self.store.publish_payroll(reviewer,publish)
        self.assert_problem(409,'payroll_published',self.store.decide_enrollment_bonus,reviewer,enrollment,
                            dict(action='returned',note='请核对凭证'))
        self.assertEqual([], self.store.payroll_statements(campus, '2026-11')['items'])
        teacher_a = self.store.payroll_statements(USER_TOKEN, '2026-11')['items'][0]
        teacher_b = self.store.payroll_statements(OTHER_USER_TOKEN, '2026-11')['items'][0]
        self.assertEqual((15000,10000,25000), (teacher_a['enrollment_bonus_cents'],teacher_a['renewal_bonus_cents'],teacher_a['final_cents']))
        self.assertEqual((5000,0,5000), (teacher_b['enrollment_bonus_cents'],teacher_b['renewal_bonus_cents'],teacher_b['final_cents']))
        self.assertEqual([], self.store.payroll_statements(other, '2026-11')['items'])

    def test_student_multiple_classes_sync_and_leave_one_preserve_other_class_and_history(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO student_class_enrollments VALUES
                    ('enrollment-a-b','org-fiction','student-a','class-b',1,NULL,1);
                INSERT INTO lesson_students VALUES
                    ('org-fiction','class-b','lesson-b','student-a',TRUE,1);
                INSERT INTO attendance_records VALUES
                    ('org-fiction','lesson-b','student-a','missing',0,NULL,1);
            """)
        future_a = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('multi-class-a'))
        future_b = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'multi-class-b', class_id='class-b', teacher_id='teacher-b', starts_at=1200, ends_at=1300))
        preview = self.store.admin_future_lessons(ADMIN_TOKEN, 'student-a')
        self.assertEqual({'class-a', 'class-b'}, set(preview['student']['class_ids']))
        self.assertEqual({future_a['lesson_id'], future_b['lesson_id']},
                         {row['lesson_id'] for row in preview['already_present_lessons']})
        left = self.store.admin_update_student(ADMIN_TOKEN, 'student-a', self.student_update_data(
            'multi-class-leave-b', class_ids=['class-a']))
        self.assertEqual(['class-a'], left['class_ids'])
        self.assertEqual([future_b['lesson_id']], left['removed_future_lesson_ids'])
        self.assertEqual(('class-a', True), tuple(self.read(
            "SELECT class_id,left_at IS NULL FROM student_class_enrollments WHERE student_id='student-a' AND class_id='class-a'").values()))
        self.assertEqual(1, self.read(
            "SELECT count(*) AS n FROM lesson_students WHERE lesson_id=%s AND student_id='student-a'",
            (future_a['lesson_id'],))['n'])
        self.assertEqual(('class-b', 'missing'), tuple(self.read(
            "SELECT ls.class_id,ar.status FROM lesson_students ls JOIN attendance_records ar ON ar.org_id=ls.org_id AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id WHERE ls.lesson_id='lesson-b' AND ls.student_id='student-a'").values()))

    def test_alternating_teachers_follow_each_schedule_and_class_handover_keeps_them(self):
        assigned = self.store.admin_set_class_teacher(ADMIN_TOKEN, 'class-a', dict(
            teacher_ids=['teacher-a', 'teacher-b'], expected_version=0,
            reason='虚构双教师轮课', command_ref='alternating-teachers'))
        self.assertEqual(['teacher-a', 'teacher-b'], assigned['teacher_ids'])
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO class_schedule_templates VALUES
                    ('schedule-a','org-fiction','class-a',6,2,'2026-11-07','14:00','15:30',90,0,'2026-11-07','teacher-a'),
                    ('schedule-b','org-fiction','class-a',6,2,'2026-11-14','14:00','15:30',90,0,'2026-11-07','teacher-b');
            """)
        first = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'alternating-a', schedule_id='schedule-a'))
        second = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'alternating-b', teacher_id='teacher-b', schedule_id='schedule-b',
            starts_at=1200, ends_at=1300))
        self.assertEqual(('schedule-a', 'teacher-a'), tuple(self.read(
            'SELECT schedule_id,user_id FROM lessons JOIN lesson_teachers ON lessons.org_id=lesson_teachers.org_id AND lessons.id=lesson_teachers.lesson_id WHERE lessons.id=%s',
            (first['lesson_id'],)).values()))
        self.assertEqual(('schedule-b', 'teacher-b'), tuple(self.read(
            'SELECT schedule_id,user_id FROM lessons JOIN lesson_teachers ON lessons.org_id=lesson_teachers.org_id AND lessons.id=lesson_teachers.lesson_id WHERE lessons.id=%s',
            (second['lesson_id'],)).values()))
        self.store.admin_set_class_teacher(ADMIN_TOKEN, 'class-a', dict(
            teacher_ids=['teacher-a', 'teacher-b'], expected_version=1,
            reason='虚构轮课授权复核', command_ref='alternating-teachers-recheck'))
        self.assertEqual({first['lesson_id']: 'teacher-a', second['lesson_id']: 'teacher-b'},
                         {first['lesson_id']: self.read('SELECT user_id FROM lesson_teachers WHERE lesson_id=%s', (first['lesson_id'],))['user_id'],
                          second['lesson_id']: self.read('SELECT user_id FROM lesson_teachers WHERE lesson_id=%s', (second['lesson_id'],))['user_id']})
        self.assert_problem(409, 'schedule_teacher_mismatch', self.store.admin_create_lesson,
                            ADMIN_TOKEN, self.lesson_data('alternating-mismatch', teacher_id='teacher-b',
                                                         schedule_id='schedule-a', starts_at=1400, ends_at=1500))

    def test_cancel_this_week_and_add_two_next_week_count_each_scheduled_lesson_once(self):
        cancelled = self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data('week-cancel'))
        self.store.admin_cancel_lesson(ADMIN_TOKEN, cancelled['lesson_id'], self.cancel_data('week-cancel-command'))
        extra = [self.store.admin_create_lesson(ADMIN_TOKEN, self.lesson_data(
            'next-week-' + str(index), starts_at=starts, ends_at=starts + 100))
            for index, starts in enumerate((1200, 1400))]
        self.store.clock = lambda: 1500
        report = self.store.admin_weekly_report(ADMIN_TOKEN, '1969-12-29')
        self.assertEqual((4, 0, 0, 4), tuple(report['overall'][key] for key in (
            'expected_count', 'arrived_count', 'leave_count', 'missing_count')))
        self.assertEqual(2, len({row['lesson_id'] for row in extra}))
        self.assertEqual(1, self.read("SELECT count(*) AS n FROM lessons WHERE state='cancelled'")['n'])

    def test_historical_registrations_and_explicit_renewal_bonus_leave_student_ledger_unchanged(self):
        north, south, campus, other, reviewer = self.permission_fixture()
        clock = int(datetime.fromisoformat('2026-11-25T09:00:00+08:00').timestamp())
        self.store.clock = lambda: clock
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (clock+86400,))
        paid = self.renewal_data(occurred_at=clock,campus_id=north)
        self.store.admin_renewal(campus,paid)
        balance_before = self.read("SELECT units,revision FROM student_balances WHERE student_id='student-a'")
        with psycopg.connect(self.conninfo) as db:
            for index, kind, student_id, name, amount in (
                (1,'enrollment',None,'表格新生',200000), (2,'renewal','student-a','同一学员',50000),
                (3,'renewal',None,'仅有表格姓名',60000), (4,'renewal',None,'另一位表格学员',70000),
            ):
                db.execute('''INSERT INTO workbench_historical_registrations
                    (id,org_id,campus_id,student_id,student_name,course_name,kind,occurred_on,amount_cents,
                     source_file,source_row,source_digest,created_at)
                    VALUES(%s,'org-fiction',%s,%s,%s,'示例课程',%s,'2026-11-25',%s,'fixture.xlsx',%s,%s,%s)''',
                    ('history-'+str(index),north,student_id,name,kind,amount,index,'0'*64,clock))
            db.execute("""UPDATE workbench_historical_registrations SET occurred_on='2026-11-01',month_only=TRUE,
                grade='一年级',previous_course='原课程' WHERE id='history-4'""")
        self.assertEqual(balance_before,self.read("SELECT units,revision FROM student_balances WHERE student_id='student-a'"))
        self.assertEqual(0,self.read('SELECT count(*) AS n FROM enrollment_bonus_claims')['n'])
        board = self.store.workbench_enrollment(reviewer,'2026-11-25',True)
        self.assertEqual(4,len(board['renewals']))
        month_only = next(row for row in board['renewals'] if row['id']=='history-4')
        self.assertEqual((True,'一年级','原课程'),(month_only['month_only'],month_only['grade'],month_only['previous_course']))
        self.assertNotIn('history-4', {row['id'] for row in self.store.workbench_enrollment(reviewer,'2026-11-01')['renewals']})
        self.assertTrue(board['enrollments'][0]['historical'])
        self.assertEqual(200000,board['enrollments'][0]['amount_cents'])
        self.assertEqual({'month':'2026-11','summary':dict(pending_adjustments=0,refund_cents=0,new_students=1,pending_enrollment_bonuses=0,
            renewal_students=3,renewal_events=4,renewal_amount_cents=436000,
            enrollment_amount_cents=200000,unrecorded_enrollment_amounts=0)},
            self.store.workbench_enrollment(reviewer,'2026-11-25',True,True))
        self.assertEqual([],self.store.workbench_enrollment(other,'2026-11-25')['renewals'])
        self.assertEqual(1,len(self.store.workbench_enrollment(campus,'2026-11-25')['enrollments']))
        monthly = self.store.admin_monthly_report(campus, '2026-11')
        self.assertEqual((1,3,4,436000), tuple(monthly['overall'][key] for key in (
            'new_students','renewal_students','renewal_events','renewal_amount_cents')))
        self.assertEqual(paid['units_added'], monthly['overall']['renewal_units'])
        self.assertEqual(dict(enrollment_amount_cents=200000,unrecorded_enrollment_amounts=0,
                              unrecorded_renewal_units=3), monthly['receipts'])
        imported = next(row for row in monthly['renewals'] if row['id']=='history-4')
        self.assertEqual((True,True,'2026-11-01',None,None,70000), tuple(imported[key] for key in (
            'historical','month_only','occurred_on','units_added','unit_price_cents','amount_cents')))
        self.assertEqual(200000, monthly['enrollments'][0]['amount_cents'])
        self.assertEqual([], self.store.admin_monthly_report(other,'2026-11')['renewals'])
        self.assertEqual(0,self.store.admin_monthly_report(other,'2026-11')['overall']['new_students'])
        counts = {row['campus_name']:row for row in self.store.workbench_enrollment(ADMIN_TOKEN,'2026-11-25')['counts']}
        self.assertEqual((1,2),(counts['虚构北校区']['new_students'],counts['虚构北校区']['renewal_students']))
        self.assertEqual(0,counts['虚构南校区']['renewal_students'])
        before = {row['id']:row.get('renewal_bonus_cents',0) for row in self.store.payroll_preview(reviewer,'2026-11')['items']}
        self.assertEqual((5000,0),(before['teacher-a'],before['teacher-b']))
        with psycopg.connect(self.conninfo) as db:
            db.execute("""UPDATE workbench_historical_registrations SET followup_teacher_id='teacher-b', renewal_bonus_cents=5000
                WHERE id='history-2'""")
        after = {row['id']:row.get('renewal_bonus_cents',0) for row in self.store.payroll_preview(reviewer,'2026-11')['items']}
        self.assertEqual((5000,5000),(after['teacher-a'],after['teacher-b']))
        december = {row['id']:row.get('renewal_bonus_cents',0) for row in self.store.payroll_preview(reviewer,'2026-12')['items']}
        self.assertEqual(0,december['teacher-b'])
        renewals = self.store.workbench_enrollment(reviewer,'2026-11-25',True)['renewals']
        self.assertEqual(5000,next(row for row in renewals if row['id']=='history-2')['renewal_bonus_cents'])
        with psycopg.connect(self.conninfo) as db:
            db.execute('''INSERT INTO workbench_historical_enrollment_rewards
                (enrollment_id,org_id,month,recommended_teacher_id,trial_teacher_id,award_cents)
                VALUES('history-1','org-fiction','2026-11','teacher-a','teacher-b',10000)''')
        history = self.store.workbench_enrollment(reviewer,'2026-11-25',True)['enrollments'][0]
        self.assertEqual(('pending',10000,True),(history['status'],history['award_cents'],history['split_teachers']))
        self.assertEqual(1,self.store.workbench_enrollment(reviewer,'2026-11-25',True,True)['summary']['pending_enrollment_bonuses'])
        self.assertEqual(1,self.store.payroll_preview(reviewer,'2026-11')['pending_bonus_count'])
        decision = dict(action='confirmed',note='',expected_cents=10000)
        self.assert_problem(403,'payroll_reviewer_required',self.store.decide_enrollment_bonus,campus,'history-1',decision)
        self.assert_problem(409,'bonus_no_operator',self.store.decide_enrollment_bonus,reviewer,'history-1',
                            dict(action='returned',note='请核对凭证'))
        self.assert_problem(409,'workbench_bonus_changed',self.store.decide_enrollment_bonus,reviewer,'history-1',
                            dict(decision,expected_cents=9000))
        self.assertEqual('confirmed',self.store.decide_enrollment_bonus(reviewer,'history-1',decision)['status'])
        verified=self.store.payroll_preview(reviewer,'2026-11')
        self.assertEqual(0,verified['pending_bonus_count'])
        paid={row['id']:(row.get('enrollment_bonus_cents',0),row.get('renewal_bonus_cents',0)) for row in verified['items']}
        self.assertEqual((5000,5000),paid['teacher-a'])
        self.assertEqual((5000,5000),paid['teacher-b'])
        self.assertEqual(balance_before,self.read("SELECT units,revision FROM student_balances WHERE student_id='student-a'"))

    def test_renewal_date_correction_moves_reports_and_bonus_without_touching_receipt_or_balance(self):
        north, _, campus, _, reviewer = self.permission_fixture()
        original = int(datetime.fromisoformat('2026-11-25T09:00:00+08:00').timestamp())
        corrected = int(datetime.fromisoformat('2026-12-07T09:00:00+08:00').timestamp())
        self.store.clock = lambda: corrected + 86400
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (corrected + 2 * 86400,))
        paid = self.renewal_data(occurred_at=original, campus_id=north)
        result = self.store.admin_renewal(campus, paid)
        receipt_id = result['renewal_id']
        receipt_before = self.read('SELECT occurred_at,amount_cents,units_added FROM renewal_records WHERE id=%s',(receipt_id,))
        ledger_before = self.read('SELECT units,revision FROM student_balances WHERE student_id=%s',(result['student_id'],))
        with self.store.connect() as db:
            actor = {'org_id':'org-fiction','kind':'system','id':None}
            for value in (original + 86400, corrected):
                self.store._audit(db, actor, 'renewal_business_date_corrected', receipt_id,
                                  {'occurred_at':value}, self.store.clock())
        self.assertEqual([], self.store.admin_monthly_report(campus, '2026-11')['renewals'])
        december = self.store.admin_monthly_report(campus, '2026-12')
        self.assertEqual(1, december['overall']['renewal_events'])
        self.assertEqual((receipt_id, corrected), (december['renewals'][0]['id'], december['renewals'][0]['occurred_at']))
        self.assertEqual(corrected, self.store.workbench_enrollment(reviewer,'2026-12-12',True)['renewals'][0]['occurred_at'])
        self.assertEqual(1,self.store.workbench_enrollment(reviewer,'2026-12-12',True,True)['summary']['renewal_events'])
        self.assertEqual(0,self.store.workbench_enrollment(reviewer,'2026-11-25',True,True)['summary']['renewal_events'])
        bonus = lambda month: sum(row.get('renewal_bonus_cents',0) for row in self.store.payroll_preview(reviewer,month)['items'])
        self.assertEqual((0, 5000),(bonus('2026-11'),bonus('2026-12')))
        self.assertEqual(receipt_before,self.read('SELECT occurred_at,amount_cents,units_added FROM renewal_records WHERE id=%s',(receipt_id,)))
        self.assertEqual(ledger_before,self.read('SELECT units,revision FROM student_balances WHERE student_id=%s',(result['student_id'],)))

    def test_registration_payment_dates_receipt_lookup_and_shared_source(self):
        from fastapi.testclient import TestClient
        from management.runtime_api import create_app
        north, _, campus, other, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-12-02T00:10:00+08:00').timestamp())
        self.store.clock = lambda: now
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now+86400,))
        client = TestClient(create_app(self.conninfo, lambda: now, allow_test_client=True))
        def post(path,payload,token=campus):
            return client.post('/v1/admin/'+path,json=payload,headers={'Authorization':'Bearer '+token})
        enrollment = self.enrollment_data(occurred_at=now,amount_cents=300000,paid_on='2026-11-30',
            recommended_teacher_id='teacher-a',trial_teacher_id='teacher-a')
        for bad in ('2026-02-29','2026-12-03'):
            self.assertEqual(422,post('students',dict(enrollment,paid_on=bad)).status_code)
        self.assertFalse(post('students/check',enrollment).json()['found'])
        created = post('students',enrollment)
        self.assertEqual(201,created.status_code,created.text)
        self.assertEqual(404,post('students/check',enrollment,other).status_code)
        self.assertEqual(409,post('students/check',dict(enrollment,amount_cents=100)).status_code)
        receipt = post('students/check',enrollment).json()['receipt']
        self.assertEqual(created.json()['enrollment_id'],receipt['enrollment_id'])
        self.assertEqual('2026-11-30',receipt['paid_on'])
        renewal = self.renewal_data(occurred_at=now,campus_id=north,student_id=receipt['student_id'],
            source=enrollment['source_ref'],paid_on='2026-12-02')
        self.assertEqual('shared_registration_source',post('renewals',renewal).json()['error']['code'])
        self.assertFalse(post('renewals/check',renewal).json()['found'])
        renewal.update(shared_source_confirmed=True)
        result = post('renewals',renewal)
        self.assertEqual(201,result.status_code,result.text)
        found = post('renewals/check',renewal).json()
        self.assertTrue(found['found'])
        self.assertEqual(result.json()['renewal_id'],found['receipt']['renewal_id'])
        self.assertEqual(409,post('renewals',dict(renewal,command_ref='another')).status_code)
        self.assertEqual(32,self.read('SELECT units FROM student_balances WHERE student_id=%s',(receipt['student_id'],))['units'])
        for report in (self.store.admin_monthly_report(campus,'2026-12'),
                       self.store.workbench_enrollment(reviewer,'2026-12-01',True)):
            self.assertEqual(['2026-11-30'],[item['paid_on'] for item in report['enrollments']])
            self.assertEqual(['2026-12-02'],[item['paid_on'] for item in report['renewals']])
        self.assertFalse(self.store.admin_monthly_report(campus,'2026-11')['enrollments'])

    def test_registration_gifted_hours_credit_the_total_once_and_report_the_split(self):
        north, _, campus, _, reviewer = self.permission_fixture()
        now = int(datetime.fromisoformat('2026-12-12T10:00:00+08:00').timestamp())
        self.store.clock = lambda: now
        with psycopg.connect(self.conninfo) as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s', (now + 86400,))
        enrollment = self.enrollment_data(occurred_at=now, opening_units=4600, gifted_units=600,
                                          recommended_teacher_id='teacher-a', trial_teacher_id='teacher-a')
        student = self.store.admin_create_student(campus, enrollment)
        self.assertEqual((4600, 600, 4600),(student['opening_units'],student['gifted_units'],student['balance_units']))
        self.assertTrue(self.store.admin_create_student(campus, enrollment)['duplicate'])
        renewal = self.renewal_data(occurred_at=now,campus_id=north,student_id=student['student_id'],units_added=4600,
                                    gifted_units=600,amount_cents=80000,unit_price_cents=2000)
        self.assert_problem(422,'invalid_gifted_units',self.store.admin_renewal,campus,dict(renewal,gifted_units=4601))
        self.assert_problem(422,'gifted_renewal_amount',self.store.admin_renewal,campus,dict(renewal,gifted_units=4600))
        result = self.store.admin_renewal(campus, renewal)
        self.assertEqual((9200,4600,600,80000,5000),tuple(result[key] for key in
                         ('balance_units','units_added','gifted_units','amount_cents','renewal_bonus_cents')))
        self.assertTrue(self.store.admin_renewal(campus, renewal)['duplicate'])
        self.assert_problem(409,'idempotency_conflict',self.store.admin_renewal,campus,dict(renewal,gifted_units=599))
        self.assertEqual(9200,self.read('SELECT units FROM student_balances WHERE student_id=%s',(student['student_id'],))['units'])
        for report in (self.store.admin_monthly_report(campus,'2026-12'),self.store.workbench_enrollment(reviewer,'2026-12-12',True)):
            self.assertEqual((4600,600),tuple(report['enrollments'][0][key] for key in ('opening_units','gifted_units')))
            self.assertEqual((4600,600),tuple(report['renewals'][0][key] for key in ('units_added','gifted_units')))
        free = dict(renewal, command_ref='gift-only-renewal', source_ref='gift-only-source',
                    units_added=200,gifted_units=200,amount_cents=0,followup_teacher_id=None)
        self.assertEqual(0,self.store.admin_renewal(campus,free)['renewal_bonus_cents'])

    def test_legacy_renewal_can_show_an_audited_gift_split_without_recrediting(self):
        north, _, campus, _, reviewer = self.permission_fixture()
        today = int(datetime.fromisoformat('2026-12-12T10:00:00+08:00').timestamp())
        self.store.clock = lambda: today
        with self.store.connect() as db:
            db.execute('UPDATE auth_sessions SET expires_at=%s',(today+86400,))
            db.execute('''INSERT INTO renewal_records(id,org_id,student_id,course_id,units_added,amount_cents,
                unit_price_cents,occurred_at,source_ref,actor_id,reason,created_at,campus_id)
                VALUES('legacy-payment','org-fiction','student-a','course-a',4600,288000,0,%s,
                'legacy-payment-ref','admin-a','旧版续费',%s,%s)''',(today,today,north))
        balance = self.read("SELECT units,revision FROM student_balances WHERE student_id='student-a'")
        self.assertIsNone(self.store.admin_monthly_report(campus,'2026-12')['renewals'][0]['gifted_units'])
        with self.store.connect() as db:
            self.store._audit(db,{'org_id':'org-fiction','kind':'system','id':None},
                              'renewal_gift_hours_classified','legacy-payment',{'gifted_units':600},today)
        for report in (self.store.admin_monthly_report(campus,'2026-12'), self.store.workbench_enrollment(reviewer,'2026-12-12',True)):
            row = report['renewals'][0]
            self.assertEqual((4600,600,288000),tuple(row[key] for key in ('units_added','gifted_units','amount_cents')))
        self.assertIsNone(self.read("SELECT gifted_units FROM renewal_records WHERE id='legacy-payment'")['gifted_units'])
        self.assertEqual(balance,self.read("SELECT units,revision FROM student_balances WHERE student_id='student-a'"))

    def test_renewal_price_snapshot_survives_course_price_change(self):
        renewed = self.store.admin_renewal(ADMIN_TOKEN, self.renewal_data(
            amount_cents=200000, unit_price_cents=10000))
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE courses SET unit_price_cents=16800 WHERE id='course-a'")
        snapshot = self.read('SELECT course_id,amount_cents,unit_price_cents FROM renewal_records WHERE id=%s',
                             (renewed['renewal_id'],))
        self.assertEqual(('course-a', 200000, 10000), tuple(snapshot.values()))
        self.assertEqual(16800, self.read("SELECT unit_price_cents FROM courses WHERE id='course-a'")['unit_price_cents'])

    def test_zero_balance_checkin_debits_to_negative_with_consistent_ledger(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("UPDATE student_balances SET units=0 WHERE student_id='student-a'")
        result = self.store.tablet_checkin(DEVICE_TOKEN, checkin('negative-balance') | {'previous_balance_units': 0})
        self.assertEqual(-1, result['balance_units'])
        self.assertEqual((0, -1, -1), tuple(self.read(
            "SELECT previous_units,units_delta,units FROM balance_ledger WHERE kind='checkin' AND student_id='student-a'").values()))

    def test_cross_organization_course_class_schedule_and_enrollment_references_are_rejected(self):
        with psycopg.connect(self.conninfo) as connection:
            connection.execute("""
                INSERT INTO organizations VALUES('org-other','other',1);
                INSERT INTO courses VALUES('course-other','org-other','他机构课程','他机构内容',100,TRUE,1);
                INSERT INTO classes VALUES('class-other','org-other','他机构班级','course-other',1);
                INSERT INTO users VALUES('teacher-other','org-other','other-teacher','他机构教师',TRUE,1,FALSE);
            """)
        statements = [
            "INSERT INTO classes VALUES('bad-class','org-fiction','错误班级','course-other',1)",
            "INSERT INTO student_class_enrollments VALUES('bad-enrollment','org-fiction','student-a','class-other',1,NULL,1)",
            "INSERT INTO class_schedule_templates VALUES('bad-schedule','org-fiction','class-a',6,1,'2026-11-07','14:00','15:00',60,0,'2026-11-07','teacher-other')",
        ]
        for statement in statements:
            with self.subTest(statement=statement), self.assertRaises(psycopg.errors.ForeignKeyViolation):
                with psycopg.connect(self.conninfo) as connection:
                    connection.execute(statement)
        self.assertEqual(0, self.read("SELECT count(*) AS n FROM classes WHERE id='bad-class'")['n'])

    def test_face_profile_requires_a_configured_encryption_key(self):
        self.assert_problem(503, 'face_not_configured', self.store.admin_face_profile,
                            ADMIN_TOKEN, 'student-a', face_profile('face-no-key'))
        self.assertEqual(0, self.read('SELECT count(*) AS n FROM face_profiles')['n'])


    def _upgrade_owner_duties_from_legacy(self):
        with psycopg.connect(self.conninfo) as db:
            db.execute('ALTER TABLE organizations DROP COLUMN owner_manages_operations')
            db.execute('DELETE FROM schema_migrations WHERE version=%s', (runtime_schema.OWNER_DUTIES_VERSION,))
            runtime_schema.upgrade_staff_schema(db)
            runtime_schema.upgrade_staff_schema(db)
            self.assertEqual('ready', runtime_schema.runtime_readiness(db)['status'])

    def test_owner_duties_migration_requires_usable_owner_and_keeps_teacher_account(self):
        from tests.runtime_permission_checks import PASSWORD

        self.permission_fixture()
        with psycopg.connect(self.conninfo) as db:
            db.execute("INSERT INTO organization_staff_access VALUES('org-fiction','teacher-b','account_admin',NULL)")
            db.execute("UPDATE users SET password_reset_required=TRUE WHERE id='admin-a'")
        with self.assertRaisesRegex(psycopg.errors.RaiseException, 'active owner'):
            self._upgrade_owner_duties_from_legacy()
        self.assertIn('account_admin', self.store.me(ORGANIZATION_ADMIN_TOKEN)['roles'])
        with psycopg.connect(self.conninfo) as db:
            db.execute("UPDATE users SET password_reset_required=FALSE WHERE id='admin-a'")
        self._upgrade_owner_duties_from_legacy()
        self.assert_problem(401, 'unauthorized', self.store.me, ORGANIZATION_ADMIN_TOKEN)
        self.assert_problem(401, 'invalid_login', self.store.login, '', 'organization-admin', PASSWORD, 'retired')
        self.assert_problem(401, 'unauthorized', self.store.me, OTHER_USER_TOKEN)
        token = self.store.login('', 'fiction-teacher-b', PASSWORD, 'teacher')['access_token']
        self.assertEqual(['teacher'], self.store.me(token)['roles'])
        self.assertEqual(['owner'], self.store.me(ADMIN_TOKEN)['roles'])
        self.assertTrue(self.store.me(ADMIN_TOKEN)['owner_manages_operations'])
        self.assertEqual(2, self.read("SELECT count(*) AS n FROM audit_log WHERE action='account_admin_retired'")['n'])

    def test_owner_duties_scopes_school_rules_devices_and_campus_operations(self):
        from management.runtime_reports import run_due_reports
        from tests.runtime_permission_checks import PASSWORD

        north, south, campus, other, reviewer = self.permission_fixture()
        self._upgrade_owner_duties_from_legacy()
        owner = self.store.login('', 'fiction-admin-a', PASSWORD, 'owner')['access_token']
        campus_user = self.store.me(campus)['id']
        other_user = self.store.me(other)['id']
        self.store.admin_create_campus(owner, '虚构第三校区')
        self.assert_problem(403, 'admin_required', self.store.admin_create_campus, campus, '无权新建')
        role = dict(login='check.reviewer', display_name='虚构审核员',
                    role='performance_reviewer', campus_id=None, reason='验证老板设置身份')
        self.store.set_staff_access(owner, role)
        self.assert_problem(403, 'staff_role_retired', self.store.set_staff_access, owner,
                            dict(role, role='account_admin'))
        self.assert_problem(403, 'account_admin_required', self.store.set_staff_access, campus, role)

        device = self.store.admin_create_device(campus, dict(command_ref='campus-own-device'))
        self.assertEqual((north, True), (device['campus_id'], device['campus_wide']))
        device_id = device['device_id']
        self.assertEqual([device_id], [item['id'] for item in self.store.admin_devices(campus)['items']
                                         if item['campus_wide']])
        self.assertEqual([], self.store.admin_devices(other)['items'])
        self.assert_problem(404, 'campus_scope', self.store.admin_create_device, campus,
                            dict(command_ref='foreign-device', campus_id=south))
        self.assert_problem(422, 'invalid_device_scope', self.store.admin_create_device, campus,
                            dict(command_ref='class-device', class_ids=['class-a']))
        self.assert_problem(403, 'admin_required', self.store.admin_create_device, owner, dict(command_ref='owner-device'))
        self.assert_problem(404, 'campus_scope', self.store.admin_reissue_device, other, device_id,
                            dict(command_ref='foreign-reissue'))
        self.assert_problem(404, 'campus_scope', self.store.admin_disable_device, other, device_id,
                            dict(command_ref='foreign-disable'))

        account = self.store.admin_create_account(campus, self.account_data(login='check.teacher', campus_id=north))
        password = dict(operator_password=PASSWORD, expected_version=0, reason='验证本校密码重置', command_ref='reset-local')
        self.store.admin_reset_account_password(campus, account['user_id'], password)
        self.assert_problem(404, 'teacher_account_missing', self.store.admin_reset_account_password,
                            other, account['user_id'], password)
        self.assert_problem(404, 'teacher_account_missing', self.store.admin_reset_account_password,
                            campus, campus_user, password)
        self.assert_problem(404, 'campus_scope', self.store.admin_create_account, campus,
                            self.account_data('other-account', login='wrong.campus', campus_id=south))
        self.assert_problem(403, 'campus_admin_required', self.store.admin_create_account, owner,
                            self.account_data(login='owner.teacher', campus_id=north))
        self.store.admin_set_teacher_campus(owner, account['user_id'], south)
        self.assertEqual(south, self.read('SELECT campus_id FROM teacher_campuses WHERE user_id=%s',
                                         (account['user_id'],))['campus_id'])

        self.store.workbench_campus_lead(campus, dict(user_id=campus_user))
        self.assert_problem(422, 'workbench_config', self.store.workbench_campus_lead, campus, dict(user_id=other_user))
        config = dict(leads={}, enrollment_bonus_cents=2500, teacher_options=[], last_workday=None)
        self.store.workbench_config(owner, '2026-11', config)
        self.assertEqual(campus_user, self.store.workbench_campus_lead(campus)['selected'])
        self.assertEqual(2500, self.store.workbench_config(owner, '2026-11')['enrollment_bonus_cents'])
        self.assert_problem(403, 'workbench_admin', self.store.workbench_config, reviewer, '2026-11', config)
        fee = dict(rate_cents=500, expected_version=0, reason='验证费率', command_ref='new-org-fee')
        self.store.admin_set_course_teaching_fee(owner, 'course-a', fee)
        self.assert_problem(403, 'admin_required', self.store.admin_set_course_teaching_fee, reviewer, 'course-a', fee)
        request = self.store.submit_balance_request(campus, 'student-a', dict(units=12, expected_revision=1,
                                                    reason='验证校区课时申请', command_ref='campus-balance'))
        decision = dict(action='approved', expected_version=1, reason='验证审核入账')
        self.assert_problem(403, 'payroll_reviewer_required', self.store.decide_balance_request, owner,
                            request['id'], decision)
        self.assertEqual('approved', self.store.decide_balance_request(reviewer, request['id'], decision)['status'])
        self.assertEqual(12, self.read("SELECT units FROM student_balances WHERE student_id='student-a'")['units'])
        report_clock = int(datetime.fromisoformat('2026-11-25T09:00:00+08:00').timestamp())
        self.store.clock = lambda: report_clock
        self.assertEqual(2, run_due_reports(self.store, owner_managed_only=True)['generated'])
        self.assertEqual(2, run_due_reports(self.store, owner_managed_only=True)['skipped'])


if __name__ == '__main__':
    unittest.main()
