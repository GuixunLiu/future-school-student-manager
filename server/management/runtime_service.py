"""PostgreSQL runtime transactions for tablet check-in and scoped teachers.

This service is deliberately separate from the SQLite candidate management
system. It never creates a schema, provisions credentials, or targets a server
implicitly; the caller supplies an initialized runtime database connection.
"""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
import secrets
import time

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from business.security import ITERATIONS, identifier, new_token, password_hash, token_digest, valid_token, verify_password
from business.store import Problem, uid
from .runtime_faces import FACE_MODEL, FaceCipher, checked_avatar, validate_frames, verify_face
from .runtime_permissions import CampusPermissions, _lock_staff_roles, account_secret, activation_receipt, is_blocked_password, validate_new_password
from .runtime_balances import BalancePermissions
from .runtime_course_accounts import CourseAccounts
from .runtime_refunds import ReceiptRefunds
from .runtime_staff_workflows import StaffWorkflows
from .runtime_workbench import RENEWAL_DETAIL_GIFTS, RENEWAL_DETAIL_SOURCE, RENEWAL_REPORT_SOURCE, RENEWAL_REPORT_TIME, Workbench
from .runtime_kpi import KpiReports
from .runtime_wechat import APPLICATION_LIFETIME, WechatAttendance


CHINA_TZ = timezone(timedelta(hours=8))
TEACHER_CHECKIN_LEAD_SECONDS = 30 * 60
MIN_UNITS = -1_000_000
MAX_UNITS = 10_000_000
REGULAR_SCHEDULE_DAYS = 14
RENEWAL_BONUS_CENTS = 5_000
WORKBENCH_ROLES = frozenset({'teacher', 'campus_admin', 'performance_reviewer', 'owner', 'account_admin', 'admin'})


class WorkbenchToken(str):
    def __new__(cls, token, role, campus=None):
        value = super().__new__(cls, token)
        value.role = role
        value.campus = campus
        return value


def canonical_digest(action, payload):
    raw = json.dumps({'action': action, 'payload': payload}, ensure_ascii=True,
                     sort_keys=True, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(raw).hexdigest()


def registration_digest(action, data):
    # Zero gifts and a missing gift field describe the same legacy request.
    payload = data if data.get('gifted_units') else {key: value for key, value in data.items() if key != 'gifted_units'}
    return canonical_digest(action, payload)


def account_password_command_digest(action, data, actor):
    payload = dict(data, password=data.get('password') or None)
    salt = canonical_digest(action, [actor['org_id'], actor['id'], data['command_ref']])
    digest = canonical_digest(action, payload)
    return hashlib.pbkdf2_hmac('sha256', bytes.fromhex(digest), bytes.fromhex(salt), ITERATIONS).hex()


class RuntimeStore(ReceiptRefunds, CourseAccounts, Workbench, KpiReports, StaffWorkflows, BalancePermissions, CampusPermissions, WechatAttendance):
    def __init__(self, conninfo, clock=None, *, face_key=None, regular_charge_units=1,
                 teacher_roster_editing=False, teacher_roster_face_classes=(), wechat=None):
        self.conninfo = conninfo
        self.clock = clock or (lambda: int(time.time()))
        self.face_key = face_key if face_key is not None else os.environ.get('FACE_PROFILE_KEY')
        self.regular_charge_units = regular_charge_units
        self.teacher_roster_editing = teacher_roster_editing
        self.teacher_roster_face_classes = frozenset(teacher_roster_face_classes)
        self.wechat = wechat

    def connect(self):
        return psycopg.connect(self.conninfo, row_factory=dict_row)

    def command(self, token, expected_kind, operation):
        with self.connect() as connection:
            with connection.transaction():
                actor = self.authenticate(connection, token, expected_kind)
                return operation(connection, actor)

    def authenticate(self, db, token, expected_kind=None):
        if not valid_token(token):
            raise Problem(401, 'unauthorized', '请重新登录')
        now = self.clock()
        digest = token_digest(token)
        selected = getattr(token, 'role', None)
        selected_campus = getattr(token, 'campus', None)
        if selected_campus is not None and selected != 'campus_admin':
            raise Problem(403, 'workbench_campus_unavailable', '仅校区管理员身份可以选择校区')
        if token.startswith('wxu_'):
            row = db.execute('''SELECT u.id,u.org_id,u.login,u.display_name,u.legacy_password,s.id AS session_id,o.owner_manages_operations,
                    a.role AS staff_role,a.campus_id,cp.name AS staff_campus_name,
                    ARRAY(SELECT r.role FROM roles r WHERE r.org_id=u.org_id AND r.user_id=u.id) AS roles,
                    EXISTS(SELECT 1 FROM organization_staff_access own WHERE own.org_id=u.org_id
                           AND own.role IN ('owner','account_admin')) AS managed_access
                FROM auth_sessions s JOIN users u ON u.org_id=s.org_id AND u.id=s.user_id
                JOIN organizations o ON o.id=u.org_id
                LEFT JOIN organization_staff_access a ON a.org_id=u.org_id AND a.user_id=u.id
                LEFT JOIN campuses cp ON cp.org_id=a.org_id AND cp.id=a.campus_id
                WHERE s.token_hash=%s AND s.revoked_at IS NULL AND s.expires_at>%s AND u.active=TRUE AND NOT u.password_reset_required''',
                (digest, now)).fetchone()
            if row:
                roles = set(row['roles'])
                if row['managed_access'] or row['owner_manages_operations']:
                    roles.discard('admin')
                if row['staff_role'] and not (row['owner_manages_operations'] and row['staff_role'] == 'account_admin'):
                    roles.add(row['staff_role'])
                if 'owner' in roles:
                    roles = {'owner'}
                elif 'account_admin' in roles:
                    roles.add('admin')
                if selected is not None:
                    if selected not in WORKBENCH_ROLES or selected not in roles or (
                            selected == 'admin' and 'account_admin' in roles):
                        raise Problem(403, 'workbench_role_unavailable', '当前账号没有这个工作身份')
                    roles = {'account_admin', 'admin'} if selected == 'account_admin' else {selected}
                    if row['staff_role'] != selected:
                        row.update(staff_role=None, campus_id=None, staff_campus_name=None)
                if selected_campus is not None and selected_campus != row['campus_id']:
                    campus = db.execute('''SELECT c.id,c.name FROM effective_campus_admin_access a
                        JOIN campuses c ON c.org_id=a.org_id AND c.id=a.campus_id
                        WHERE a.org_id=%s AND a.user_id=%s AND a.campus_id=%s''',
                        (row['org_id'], row['id'], selected_campus)).fetchone()
                    if not campus:
                        raise Problem(403, 'workbench_campus_unavailable', '当前账号没有这个校区的管理权限')
                    row.update(campus_id=campus['id'], staff_campus_name=campus['name'])
                return dict(row, kind='user', roles=roles, session_digest=digest)
        else:
            if selected is not None:
                raise Problem(403, 'workbench_role_unavailable', '当前凭据不能选择工作身份')
            row = db.execute('''SELECT d.id,d.org_id,d.name,c.generation
                FROM device_credentials c JOIN devices d ON d.org_id=c.org_id AND d.id=c.device_id
                WHERE c.token_hash=%s AND c.revoked_at IS NULL AND c.expires_at>%s
                  AND d.active=TRUE AND d.token_reissue_required=FALSE''', (digest, now)).fetchone()
            if row:
                return dict(row, kind='device', roles=set(), credential_digest=digest)
        raise Problem(401, 'unauthorized', '请重新登录')

    @staticmethod
    def _require_kind(actor, kind):
        if actor['kind'] != kind:
            raise Problem(403, kind + '_required', '当前凭据不能执行此操作')

    @staticmethod
    def _lock_command(db, actor, reference):
        # Serialize identical retries even when no api_commands row exists yet.
        key = json.dumps([actor['org_id'], actor['kind'], actor['id'], reference],
                         ensure_ascii=True, separators=(',', ':'))
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (key,))

    @staticmethod
    def _prior(db, actor, reference, digest, *, legacy_digest=None):
        row = db.execute('''SELECT request_digest,response FROM api_commands
            WHERE org_id=%s AND actor_type=%s AND actor_id=%s AND command_ref=%s''',
            (actor['org_id'], actor['kind'], actor['id'], reference)).fetchone()
        if not row:
            return None
        if row['request_digest'] not in (digest, legacy_digest):
            raise Problem(409, 'idempotency_conflict', '同一操作编号不能用于不同内容')
        return dict(row['response'], duplicate=True)

    @staticmethod
    def _save_command(db, actor, reference, digest, response, now):
        db.execute('''INSERT INTO api_commands
            (org_id,actor_type,actor_id,command_ref,request_digest,response,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',
            (actor['org_id'], actor['kind'], actor['id'], reference, digest, Jsonb(response), now))

    def _audit(self, db, actor, action, entity_id, detail, now):
        db.execute('''INSERT INTO audit_log
            (org_id,actor_type,actor_id,action,entity_id,detail,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s)''',
            (actor['org_id'], actor['kind'], actor['id'], action, entity_id, Jsonb(detail), now))

    @staticmethod
    def _lesson_student(db, org_id, lesson_id, student_id, *, allow_unreviewed_balance=False):
        return db.execute('''SELECT l.id AS lesson_id,l.class_id,l.campus_id,l.starts_at,l.ends_at,l.state,
                ls.student_id,ls.expected,ls.charge_units,
                ar.status,ar.revision AS attendance_revision,
                sb.units AS balance_units,sb.revision AS balance_revision
            FROM lesson_students ls
            JOIN lessons l ON l.org_id=ls.org_id AND l.id=ls.lesson_id
            JOIN attendance_records ar ON ar.org_id=ls.org_id
                AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
            LEFT JOIN LATERAL (
                SELECT b.units,b.revision FROM student_balances b
                WHERE b.org_id=ls.org_id AND b.student_id=ls.student_id FOR UPDATE
            ) sb ON TRUE
            WHERE ls.org_id=%s AND ls.lesson_id=%s AND ls.student_id=%s
                AND (%s OR sb.revision IS NOT NULL)
            FOR UPDATE OF ar''', (org_id, lesson_id, student_id, allow_unreviewed_balance)).fetchone()

    def _teacher_lesson_allowed(self, db, actor, lesson_id, class_id):
        self._require_kind(actor, 'user')
        if 'teacher' not in actor['roles']:
            raise Problem(403, 'teacher_required', '需要教师身份')
        allowed = db.execute('''SELECT 1 FROM effective_lesson_teachers lt
            LEFT JOIN teacher_classes tc ON tc.org_id=lt.org_id AND tc.user_id=lt.user_id AND tc.class_id=%s
            WHERE lt.org_id=%s AND lt.user_id=%s AND lt.lesson_id=%s
              AND (lt.is_substitute OR tc.class_id IS NOT NULL OR EXISTS (SELECT 1 FROM lesson_teachers retained
                      WHERE retained.org_id=lt.org_id AND retained.lesson_id=lt.lesson_id
                        AND retained.user_id=lt.user_id AND retained.handover_retained))''',
            (class_id, actor['org_id'], actor['id'], lesson_id)).fetchone()
        if not allowed:
            raise Problem(403, 'lesson_scope', '只能操作本人授课班级的本节课')

    @staticmethod
    def _require_missing(fact, expected_revision):
        if not fact['expected'] or fact['status'] != 'missing':
            raise Problem(409, 'attendance_conflict', '仅能为应到且未签到、未请假的学生操作')
        if fact['attendance_revision'] != expected_revision:
            raise Problem(409, 'attendance_changed', '签到资料已更新，请刷新后重新核对')

    @staticmethod
    def _event(db, actor, fact, kind, reference, reason, occurred_at, now):
        event_id = uid()
        db.execute('''INSERT INTO attendance_events
            (id,org_id,lesson_id,student_id,kind,event_ref,actor_type,actor_id,reason,occurred_at,recorded_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (event_id, actor['org_id'], fact['lesson_id'], fact['student_id'], kind,
             reference, actor['kind'], actor['id'], reason, occurred_at, now))
        return event_id

    def _debit(self, db, actor, fact, kind, source_ref, previous_revision, now, reason):
        if fact['charge_units'] == 0:
            return fact['balance_units'], fact['balance_revision']
        if fact['balance_units'] is None:
            raise Problem(409, 'balance_unreviewed', '该学生课时余额待核对，请由管理员确认后再办理扣课签到')
        delta = -fact['charge_units']
        units = fact['balance_units'] + delta
        if not MIN_UNITS <= units <= MAX_UNITS:
            raise Problem(409, 'balance_limit', '扣课后余额超出允许范围，请先核对')
        db.execute('''UPDATE student_balances SET units=%s,revision=%s,updated_at=%s
            WHERE org_id=%s AND student_id=%s AND revision=%s''',
            (units, previous_revision + 1, now, actor['org_id'], fact['student_id'], previous_revision))
        db.execute('''INSERT INTO balance_ledger
            (id,org_id,student_id,kind,source_event_id,previous_units,units_delta,units,
             previous_revision,revision,actor_type,actor_id,reason,created_at)
            VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
            (uid(), actor['org_id'], fact['student_id'], kind, source_ref,
             fact['balance_units'], delta, units, previous_revision, previous_revision + 1,
             actor['kind'], actor['id'], reason, now))
        return units, previous_revision + 1

    def login(self, organization, login, password, source, *, activation_password=None):
        now = self.clock()
        buckets = [('ip:' + token_digest(source), 30), ('account:' + token_digest(login), 5)]
        result, failure = None, None
        with self.connect() as connection:
            with connection.transaction():
                db = connection
                db.execute('DELETE FROM runtime_login_limits WHERE window_start<%s AND blocked_until<%s', (now - 86400, now))
                # Serialize concurrent attempts before reading either counter, including the first failure.
                for bucket,_ in sorted(buckets):
                    db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',('runtime-login-limit:'+bucket,))
                limits = [(bucket, maximum, db.execute('SELECT * FROM runtime_login_limits WHERE bucket=%s', (bucket,)).fetchone()) for bucket, maximum in buckets]
                if any(row and row['blocked_until'] > now for _, _, row in limits):
                    failure = Problem(429, 'login_limited', '尝试过于频繁，请稍后再试')
                else:
                    candidates = db.execute('''SELECT u.* FROM organizations o JOIN users u ON u.org_id=o.id
                        WHERE u.login=%s AND (%s='' OR o.slug=%s) AND u.active=TRUE
                        ORDER BY u.org_id LIMIT 9 FOR UPDATE OF u''', (login, organization, organization)).fetchall()
                    if not candidates or len(candidates) > 8:
                        verify_password(password, None, enforce_length=False)
                        candidates = []
                    matches = []
                    for row in candidates:
                        credential = db.execute('SELECT password_hash FROM user_credentials WHERE org_id=%s AND user_id=%s',
                                                (row['org_id'], row['id'])).fetchone()
                        if verify_password(password, credential['password_hash'] if credential else None,
                                           enforce_length=False):
                            activating = row['password_reset_required'] and (row['activation_expires_at'] or 0)>now
                            # Give existing users a way to sign in and replace
                            # their original password after rolling out activation.
                            can_reuse = row['legacy_password'] or not is_blocked_password(password)
                            if (activation_password is not None and activating) or (
                                    activation_password is None and not row['password_reset_required'] and can_reuse):
                                matches.append(row)
                    if len(matches) != 1:
                        for bucket, maximum, row in limits:
                            fresh = not row or now - row['window_start'] >= 300
                            count, start = (1, now) if fresh else (row['failures'] + 1, row['window_start'])
                            blocked = now + 300 if count >= maximum else 0
                            db.execute('''INSERT INTO runtime_login_limits VALUES(%s,%s,%s,%s)
                                ON CONFLICT(bucket) DO UPDATE SET failures=excluded.failures,
                                window_start=excluded.window_start,blocked_until=excluded.blocked_until''', (bucket, count, start, blocked))
                        failure = Problem(401, 'invalid_login', '账号或密码不正确')
                    else:
                        user = matches[0]
                        if activation_password is not None:
                            validate_new_password(activation_password)
                            if activation_password == password:
                                raise Problem(422,'same_password','个人密码不能与激活码相同')
                            key = user['org_id'],user['id']
                            db.execute('UPDATE user_credentials SET password_hash=%s,changed_at=%s WHERE org_id=%s AND user_id=%s',
                                       (password_hash(activation_password,enforce_length=False),now,*key))
                            db.execute('UPDATE users SET password_reset_required=FALSE,legacy_password=FALSE,activation_expires_at=NULL WHERE org_id=%s AND id=%s',key)
                            self._revoke_user_sessions(db,*key,now)
                        db.execute('DELETE FROM runtime_login_limits WHERE bucket=%s', (buckets[1][0],))
                        db.execute('DELETE FROM auth_sessions WHERE expires_at<=%s', (now,))
                        db.execute('''DELETE FROM auth_sessions WHERE token_hash IN
                            (SELECT token_hash FROM auth_sessions WHERE org_id=%s AND user_id=%s
                             ORDER BY created_at DESC,token_hash DESC OFFSET 4)''', (user['org_id'], user['id']))
                        token = new_token('user')
                        db.execute('INSERT INTO auth_sessions VALUES(%s,%s,%s,%s,%s,%s,NULL)',
                                   (uid(), user['org_id'], user['id'], token_digest(token), now, now + 8 * 3600))
                        result = {'access_token': token, 'token_type': 'Bearer', 'expires_at': now + 8 * 3600}
        if failure:
            raise failure
        return result

    @staticmethod
    def _require_admin(actor, *, read_only=False):
        allowed = {'admin', 'owner'} if read_only else {'admin'}
        if actor['kind'] != 'user' or not allowed & actor['roles']:
            raise Problem(403, 'admin_required', '仅管理员可以执行此操作')

    def admin_students(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            rows = db.execute('''SELECT s.id,s.name,s.external_ref,s.active,
                    coalesce(ec.annual_only,FALSE) AS annual_fee_class,
                    COALESCE(ec.class_ids,'{}') AS class_ids,
                    COALESCE(ec.class_names,'{}') AS class_names,
                    COALESCE(ec.course_names,'{}') AS course_names,
                    (ec.class_ids)[1] AS class_id,(ec.class_names)[1] AS class_name,
                    CASE WHEN shared.other_campus THEN NULL ELSE sb.units END AS balance_units,
                    CASE WHEN shared.other_campus THEN NULL ELSE sb.revision END AS balance_revision,
                    NOT shared.other_campus AS editable,
                    COALESCE(sv.version,0) AS version,fp.model_version AS face_model_version,
                    (fp.id IS NOT NULL) AS face_registered,
                    s.active AND fp.avatar_consent_ref IS NOT NULL AND fp.avatar_ciphertext IS NOT NULL AS face_avatar
                FROM students s
                LEFT JOIN LATERAL (
                    SELECT bool_and(EXISTS(SELECT 1 FROM annual_program_classes ac WHERE ac.org_id=c.org_id AND ac.class_id=c.id)) AS annual_only,
                        array_agg(e.class_id ORDER BY c.name,c.id) AS class_ids,
                        array_agg(c.name ORDER BY c.name,c.id) AS class_names,
                        array_agg(co.name ORDER BY c.name,c.id) AS course_names
                    FROM student_class_enrollments e
                    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                    JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                    WHERE e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL
                      AND (%s::text IS NULL OR c.campus_id=%s)
                 ) ec ON TRUE
                CROSS JOIN LATERAL (SELECT %s::text IS NOT NULL AND EXISTS(
                    SELECT 1 FROM student_class_enrollments e JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                    WHERE e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL
                    AND c.campus_id IS DISTINCT FROM %s
                ) AS other_campus) shared
                LEFT JOIN student_balances sb ON sb.org_id=s.org_id AND sb.student_id=s.id
                LEFT JOIN student_versions sv ON sv.org_id=s.org_id AND sv.student_id=s.id
                LEFT JOIN face_profiles fp ON fp.org_id=s.org_id AND fp.student_id=s.id AND fp.active=TRUE
                WHERE s.org_id=%s AND s.archived_at IS NULL AND (%s::text IS NULL OR ec.class_ids IS NOT NULL)
                ORDER BY s.active DESC,s.name,s.id''',
                (actor.get('campus_id'), actor.get('campus_id'), actor.get('campus_id'),
                 actor.get('campus_id'), actor['org_id'], actor.get('campus_id'))).fetchall()
            if 'owner' in actor['roles']:
                for row in rows:
                    row['face_avatar'] = False
            return {'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def _future_roster_candidates(self, db, actor, student_id, lock=False, *, class_id=None):
        self._require_campus_operations(actor, read_only=not lock)
        if class_id is None:
            self._scope_student_write(db, actor, student_id)
        else:
            self._scope_record(db, actor, 'classes', class_id)
        student_query = '''SELECT id,name,external_ref,active FROM students
            WHERE org_id=%s AND id=%s'''
        if lock:
            student_query += ' FOR UPDATE'
        student = db.execute(student_query, (actor['org_id'], student_id)).fetchone()
        if not student:
            raise Problem(404, 'student_missing', '未找到学生')
        if not student['active']:
            raise Problem(409, 'student_inactive', '学生已停用，请先核对学籍状态')
        enrollments = db.execute('''SELECT e.class_id,c.name AS class_name
            FROM student_class_enrollments e JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
            WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL ORDER BY c.name,c.id''',
            (actor['org_id'], student_id)).fetchall()
        student.update(class_ids=[row['class_id'] for row in enrollments],
                       class_names=[row['class_name'] for row in enrollments])
        now = self.clock()
        lesson_query = '''SELECT l.id,l.class_id,l.starts_at,l.ends_at,c.name AS class_name,
                cr.charge_units AS default_charge_units,cr.revision AS charge_rule_revision
            FROM student_class_enrollments e
            JOIN lessons l ON l.org_id=e.org_id AND l.class_id=e.class_id
            JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
            LEFT JOIN lesson_charge_rules cr ON cr.org_id=l.org_id AND cr.lesson_id=l.id
            WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL
              AND l.state='scheduled' AND l.starts_at>%s
              AND (e.roster_from IS NULL OR l.starts_at>=e.roster_from)
              AND (%s::text IS NULL OR l.class_id=%s)
            ORDER BY l.starts_at,l.id'''
        if lock:
            lesson_query += ' FOR UPDATE OF l'
        lessons = db.execute(lesson_query, (actor['org_id'], student_id, now, class_id, class_id)).fetchall()
        return {'student': dict(student), 'server_time': now,
                **self._roster_plan(db, actor, student_id, lessons)}

    @staticmethod
    def _roster_plan(db, actor, student_id, lessons):
        ready, skipped, already = [], [], []
        for lesson in lessons:
            roster = db.execute('''SELECT student_id,charge_units FROM lesson_students
                WHERE org_id=%s AND lesson_id=%s ORDER BY student_id''',
                (actor['org_id'], lesson['id'])).fetchall()
            existing = next((row for row in roster if row['student_id'] == student_id), None)
            base = {'lesson_id': lesson['id'], 'class_id': lesson['class_id'],
                    'class_name': lesson['class_name'], 'starts_at': lesson['starts_at'],
                    'ends_at': lesson['ends_at'],
                    'charge_rule_revision': lesson['charge_rule_revision'] or 0}
            if existing:
                already.append(dict(base, charge_units=existing['charge_units']))
                continue
            if not roster:
                if lesson['default_charge_units'] is None:
                    skipped.append(dict(base, reason='no_charge_rule', observed_charge_units=[]))
                else:
                    ready.append(dict(base, charge_units=lesson['default_charge_units']))
                continue
            charge_units = sorted({row['charge_units'] for row in roster})
            if len(charge_units) != 1:
                skipped.append(dict(base, reason='mixed_charge_rule',
                                    observed_charge_units=charge_units))
                continue
            ready.append(dict(base, charge_units=charge_units[0]))
        return {'ready_lessons': ready, 'skipped_lessons': skipped,
                'already_present_lessons': already,
                'ready_count': len(ready), 'skipped_count': len(skipped),
                'already_present_count': len(already)}

    def _remove_pristine_future_rosters(self, db, org_id, student_id, class_id, now, *,
                                        starts_from=None, ends_before=None, finalized_ranges=(), preview=False):
        first = now + 1 if starts_from is None else starts_from
        rows = db.execute('''SELECT l.id,l.starts_at,ar.status,ar.revision,ar.last_event_id,
                EXISTS(SELECT 1 FROM lesson_student_temporary_transfers t WHERE t.org_id=ls.org_id
                    AND (t.target_lesson_id=ls.lesson_id OR t.source_lesson_id=ls.lesson_id)
                    AND t.student_id=ls.student_id) AS temporary_transfer,
                EXISTS(SELECT 1 FROM attendance_events ev WHERE ev.org_id=ls.org_id
                    AND ev.lesson_id=ls.lesson_id AND ev.student_id=ls.student_id) AS has_events
            FROM lessons l
            JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
            JOIN attendance_records ar ON ar.org_id=ls.org_id
                AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
            WHERE l.org_id=%s AND l.class_id=%s AND ls.student_id=%s
              AND l.state='scheduled' AND l.starts_at>=%s AND (%s::bigint IS NULL OR l.starts_at<%s)
            ORDER BY l.starts_at,l.id FOR UPDATE OF l,ls,ar''',
            (org_id, class_id, student_id, first, ends_before, ends_before)).fetchall()
        removed, retained, finalized = [], [], []
        for row in rows:
            if (row['status'] != 'missing' or row['revision'] != 0 or row['last_event_id']
                    or row['temporary_transfer'] or row['has_events']):
                retained.append(row['id'])
                continue
            if any(start <= row['starts_at'] < end for start, end in finalized_ranges):
                finalized.append(row['id'])
                continue
            if preview:
                removed.append(row['id'])
                continue
            db.execute('''DELETE FROM attendance_records
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s''',
                (org_id, row['id'], student_id))
            db.execute('''DELETE FROM lesson_students
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s''',
                (org_id, row['id'], student_id))
            removed.append(row['id'])
        if preview:
            return dict(removed_lesson_ids=removed,retained_processed_lesson_ids=retained,
                        retained_finalized_lesson_ids=finalized,
                        lessons=[{k:r[k] for k in ('id','starts_at','status','temporary_transfer','revision')} for r in rows])
        return {'removed_lesson_ids': removed, 'retained_processed_lesson_ids': retained,
                'retained_finalized_lesson_ids': finalized}

    def admin_set_lesson_charge_rule(self, token, lesson_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_set_lesson_charge_rule',
                                  {'lesson_id': lesson_id, **data})
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_record(db, actor, "lessons", lesson_id)
            self._lock_command(db, actor, reference)
            lesson = db.execute('''SELECT id,class_id,starts_at,state FROM lessons
                WHERE org_id=%s AND id=%s FOR UPDATE''',
                (actor['org_id'], lesson_id)).fetchone()
            if not lesson:
                raise Problem(404, 'lesson_missing', '未找到课次')
            now = self.clock()
            if lesson['state'] != 'scheduled' or lesson['starts_at'] <= now:
                raise Problem(409, 'lesson_not_editable', '只能设置尚未开始且未取消课次的扣课规则')
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if db.execute('SELECT 1 FROM annual_program_classes WHERE org_id=%s AND class_id=%s',
                          (actor['org_id'], lesson['class_id'])).fetchone():
                raise Problem(409, 'annual_class_charge', '年费班签到只记出勤，扣课规则固定为 0')
            if not 0 < data['charge_units'] <= MAX_UNITS or data['expected_revision'] < 0:
                raise Problem(422, 'invalid_charge_rule', '扣课单位或规则版本不正确')
            roster = db.execute('''SELECT student_id,charge_units FROM lesson_students
                WHERE org_id=%s AND lesson_id=%s ORDER BY student_id FOR UPDATE''',
                (actor['org_id'], lesson_id)).fetchall()
            attendance = db.execute('''SELECT student_id,status,revision,last_event_id
                FROM attendance_records WHERE org_id=%s AND lesson_id=%s
                ORDER BY student_id FOR UPDATE''', (actor['org_id'], lesson_id)).fetchall()
            if any(row['status'] != 'missing' or row['revision'] != 0 or row['last_event_id']
                   for row in attendance):
                raise Problem(409, 'attendance_conflict', '已有学生签到资料经过处理，不能修改扣课规则')
            observed = sorted({row['charge_units'] for row in roster})
            rule = db.execute('''SELECT charge_units,revision FROM lesson_charge_rules
                WHERE org_id=%s AND lesson_id=%s FOR UPDATE''',
                (actor['org_id'], lesson_id)).fetchone()
            current_revision = rule['revision'] if rule else 0
            if current_revision != data['expected_revision']:
                raise Problem(409, 'charge_rule_changed', '扣课规则已被其他操作更新，请刷新后重新核对')
            if len(observed) == 1:
                raise Problem(409, 'charge_rule_consistent', '现有名单扣课单位已经一致，无需统一修改')
            revision = current_revision + 1
            db.execute('''INSERT INTO lesson_charge_rules
                (org_id,lesson_id,charge_units,revision,updated_at) VALUES(%s,%s,%s,%s,%s)
                ON CONFLICT(org_id,lesson_id) DO UPDATE SET charge_units=EXCLUDED.charge_units,
                revision=EXCLUDED.revision,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], lesson_id, data['charge_units'], revision, now))
            updated = len(roster) if len(observed) > 1 else 0
            if updated:
                db.execute('''UPDATE lesson_students SET charge_units=%s
                    WHERE org_id=%s AND lesson_id=%s''',
                    (data['charge_units'], actor['org_id'], lesson_id))
            response = {'accepted': True, 'duplicate': False, 'lesson_id': lesson_id,
                        'charge_units': data['charge_units'],
                        'previous_charge_units': observed,
                        'previous_default_charge_units': rule['charge_units'] if rule else None,
                        'previous_revision': current_revision, 'charge_rule_revision': revision,
                        'roster_students_updated': updated, 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_lesson_charge_rule_changed', lesson_id,
                        {'previous_charge_units': observed,
                         'previous_default_charge_units': rule['charge_units'] if rule else None,
                         'charge_units': data['charge_units'], 'previous_revision': current_revision,
                         'charge_rule_revision': revision, 'roster_students_updated': updated,
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_future_lessons(self, token, student_id):
        def run(db, actor):
            return self._future_roster_candidates(db, actor, student_id)
        return self.command(token, 'user', run)

    def admin_sync_future_lessons(self, token, student_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_sync_future_lessons',
                                  {'student_id': student_id, 'command_ref': reference})
        def run(db, actor):
            self._require_campus_operations(actor)
            self._lock_command(db, actor, reference)
            # Recheck current student state even when returning a stored receipt.
            preview = self._future_roster_candidates(db, actor, student_id, lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = preview['server_time']
            synced = preview['ready_lessons']
            for lesson in synced:
                db.execute('''INSERT INTO lesson_students
                    (org_id,class_id,lesson_id,student_id,expected,charge_units)
                    VALUES(%s,%s,%s,%s,TRUE,%s)''',
                    (actor['org_id'], lesson['class_id'], lesson['lesson_id'],
                     student_id, lesson['charge_units']))
                db.execute('''INSERT INTO attendance_records
                    (org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                    VALUES(%s,%s,%s,'missing',0,NULL,%s)''',
                    (actor['org_id'], lesson['lesson_id'], student_id, now))
            response = {'accepted': True, 'duplicate': False, 'student_id': student_id,
                        'student': preview['student'], 'server_time': now,
                        'synced_lessons': synced, 'synced_count': len(synced),
                        'skipped_lessons': preview['skipped_lessons'],
                        'skipped_count': preview['skipped_count'],
                        'already_present_lessons': preview['already_present_lessons'],
                        'already_present_count': preview['already_present_count'],
                        'lesson_rosters_changed': bool(synced), 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_student_future_rosters_synced', student_id,
                        {'class_ids': preview['student']['class_ids'],
                         'synced_lesson_ids': [row['lesson_id'] for row in synced],
                         'synced_count': len(synced),
                         'skipped_lessons': preview['skipped_lessons'],
                         'already_present_lesson_ids': [
                             row['lesson_id'] for row in preview['already_present_lessons']],
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def _reviewer_registration_actor(self, db, actor, campus_id):
        if 'performance_reviewer' not in actor['roles']:
            raise Problem(403, 'performance_reviewer_required', '仅绩效审核员可以跨校区办理登记')
        if not campus_id:
            raise Problem(422, 'registration_campus_required', '请先选择办理校区')
        self._campus_exists(db, actor['org_id'], campus_id)
        return dict(actor, campus_id=campus_id)

    def reviewer_registration_options(self, token, kind, campus_id=None):
        def run(db, actor):
            if 'performance_reviewer' not in actor['roles']:
                raise Problem(403, 'performance_reviewer_required', '仅绩效审核员可以跨校区办理登记')
            org_id = actor['org_id']
            campuses = db.execute('SELECT id,name FROM campuses WHERE org_id=%s ORDER BY name,id', (org_id,)).fetchall()
            result = {'campuses': campuses}
            if not campus_id:
                return result
            self._campus_exists(db, org_id, campus_id)
            scope = (org_id, campus_id)
            result['classes'] = db.execute('''SELECT c.id,c.name,c.campus_id,c.course_id,
                    co.name AS course_name,co.active AS course_active,co.unit_price_cents
                FROM classes c JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                WHERE c.org_id=%s AND c.campus_id=%s AND c.archived_at IS NULL ORDER BY c.name,c.id''', scope).fetchall()
            result['teachers'] = db.execute('''SELECT u.id,u.display_name,u.login,%s::text AS campus_id
                FROM users u
                JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
                LEFT JOIN teacher_campuses cp ON cp.org_id=u.org_id AND cp.user_id=u.id
                WHERE u.org_id=%s AND u.active AND (cp.campus_id=%s OR EXISTS (
                    SELECT 1 FROM teacher_classes tc JOIN classes c
                      ON c.org_id=tc.org_id AND c.id=tc.class_id
                    WHERE tc.org_id=u.org_id AND tc.user_id=u.id
                      AND c.campus_id=%s AND c.archived_at IS NULL))
                GROUP BY u.id ORDER BY u.display_name,u.id''',
                (campus_id, org_id, campus_id, campus_id)).fetchall()
            if kind == 'renewal':
                result['students'] = db.execute('''SELECT s.id,s.name,s.external_ref,s.active,
                        array_agg(c.id ORDER BY c.name,c.id) AS class_ids,
                        array_agg(c.name ORDER BY c.name,c.id) AS class_names,
                        CASE WHEN NOT shared.other_campus THEN b.units END AS balance_units,
                        CASE WHEN NOT shared.other_campus THEN b.revision END AS balance_revision
                    FROM students s JOIN student_class_enrollments e ON e.org_id=s.org_id AND e.student_id=s.id
                        AND e.left_at IS NULL
                    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id AND c.archived_at IS NULL
                    LEFT JOIN student_balances b ON b.org_id=s.org_id AND b.student_id=s.id
                    CROSS JOIN LATERAL (SELECT EXISTS (
                        SELECT 1 FROM student_class_enrollments x JOIN classes y ON y.org_id=x.org_id AND y.id=x.class_id
                        WHERE x.org_id=s.org_id AND x.student_id=s.id AND x.left_at IS NULL
                            AND y.campus_id IS DISTINCT FROM c.campus_id) AS other_campus) shared
                    WHERE s.org_id=%s AND c.campus_id=%s AND s.active AND s.archived_at IS NULL
                    GROUP BY s.id,b.units,b.revision,shared.other_campus ORDER BY s.name,s.id''', scope).fetchall()
            return result
        return self.command(token, 'user', run)

    @staticmethod
    def _check_shared_reference(db, actor, data, campus_id, *, enrollment):
        # Check the other registration type only within the permitted campus.
        org, source = actor['org_id'], data['source_ref'].strip()
        if not campus_id or not source:
            return
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                   (json.dumps(['registration-source',org,campus_id,source]),))
        query = ("SELECT 1 FROM renewal_records WHERE org_id=%s AND campus_id=%s AND source_ref=%s"
                 if enrollment else """SELECT 1 FROM enrollment_records e JOIN classes c
                     ON c.org_id=e.org_id AND c.id=e.class_id
                     WHERE e.org_id=%s AND c.campus_id=%s AND e.source_ref=%s""")
        if db.execute(query,(org,campus_id,source)).fetchone() and data.get('shared_source_confirmed') is not True:
            kind = '续费' if enrollment else '纳新'
            raise Problem(409,'shared_registration_source',f'本校区已有一笔{kind}使用这个凭证编号。请核对原单，避免重复登记。')

    def admin_create_student(self, token, data, *, check_only=False):
        reference = data['command_ref']
        gifted_units = data.get('gifted_units', 0)
        digest = registration_digest('admin_create_student', data)
        def run(db, actor):
            if 'performance_reviewer' in actor['roles']:
                actor = self._reviewer_registration_actor(db, actor, data.get('campus_id'))
            elif 'campus_admin' not in actor['roles'] or not actor.get('campus_id'):
                raise Problem(403, 'campus_admin_required', '仅校区管理员可登记本校区纳新')
            elif data.get('campus_id'):
                self._require_campus_match(actor, data['campus_id'])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            class_row = self._entry_class(db, actor, data['class_id'], False)
            prior = self._prior(db, actor, reference, digest)
            if check_only:
                return {'found':bool(prior),'receipt':prior}
            if prior:
                return prior
            linked = data.get('linked_student_id')
            if linked:
                info = self._course_accounts(db,actor,linked)
                source = next(r for r in info['items'] if r['id']==linked)
                if info['version']!=data.get('account_version') or source['name']!=data['name'].strip():
                    raise Problem(409,'account_changed','关联档案已变化，请重新核对学生和课程')
            if (type(gifted_units) is not int or not 0 <= gifted_units <= MAX_UNITS
                    or data['opening_units'] - gifted_units < MIN_UNITS):
                raise Problem(422, 'invalid_gifted_units', '请核对购买、赠送和期初入账课时')
            if not data['name'].strip() or not data['external_ref'].strip():
                raise Problem(422, 'invalid_student', '请填写学生姓名和学号')
            referral = (data.get('recommended_teacher_id'), data.get('trial_teacher_id'))
            if not all(referral):
                raise Problem(422, 'enrollment_teachers_required', '请填写推荐教师和体验课教师')
            if all(referral):
                self._scope_teachers(db, actor, referral)
                teachers = db.execute('''SELECT u.id FROM users u JOIN roles r
                    ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
                    WHERE u.org_id=%s AND u.active AND u.id=ANY(%s)''',
                    (actor['org_id'], list(referral))).fetchall()
                if {row['id'] for row in teachers} != set(referral):
                    raise Problem(422, 'enrollment_teachers_invalid', '请选择在用的教师账号')
            if not data['source_ref'].strip():
                raise Problem(422, 'invalid_source_ref', '请填写业务来源编号')
            grade = (data.get('grade') or '').strip()
            contact = (data.get('contact') or '').strip()
            if not grade or len(grade) > 40 or not contact or len(contact) > 40:
                raise Problem(422, 'enrollment_contact_required', '请填写学生年级和联系电话')
            if db.execute('SELECT 1 FROM students WHERE org_id=%s AND external_ref=%s',
                          (actor['org_id'], data['external_ref'])).fetchone():
                raise Problem(409, 'external_ref_conflict', '该学号已存在，请核对后再登记')
            if db.execute('SELECT 1 FROM enrollment_records WHERE org_id=%s AND source_ref=%s',
                          (actor['org_id'], data['source_ref'])).fetchone():
                raise Problem(409, 'source_ref_conflict', '该业务来源编号已登记，请核对后更换')
            now = self.clock()
            if data['occurred_at'] > now + 120:
                raise Problem(409, 'enrollment_clock', '招新时间超前，请核对业务发生时间')
            paid_on = self._receipt_date(data,now)
            self._check_shared_reference(db,actor,data,actor['campus_id'],enrollment=True)
            student_id, enrollment_id = uid(), uid()
            db.execute('''INSERT INTO students(id,org_id,name,external_ref,active)
                VALUES(%s,%s,%s,%s,TRUE)''',
                (student_id, actor['org_id'], data['name'], data['external_ref']))
            db.execute('''INSERT INTO student_class_enrollments
                (id,org_id,student_id,class_id,joined_at,left_at,created_at)
                VALUES(%s,%s,%s,%s,%s,NULL,%s)''',
                (uid(), actor['org_id'], student_id, data['class_id'], data['occurred_at'], now))
            ledger_id = self._write_opening_balance(db, actor, student_id, data['opening_units'],
                                                    data['source_ref'], enrollment_id, data['reason'], now)
            db.execute('''INSERT INTO enrollment_records
                (id,org_id,student_id,class_id,occurred_at,source_ref,actor_id,created_at,
                 recommended_teacher_id,trial_teacher_id,workbench_grade,workbench_contact,gifted_units)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (enrollment_id, actor['org_id'], student_id, data['class_id'],
                 data['occurred_at'], data['source_ref'], actor['id'], now, *referral, grade, contact, gifted_units))
            amount, note = data.get('amount_cents'), data.get('payment_note','').strip()
            if amount is not None:
                if type(amount) is not int or not 0 <= amount <= 1000000000 or (amount == 0 and not note):
                    raise Problem(422,'payment_invalid','请核对实收金额，零元须填写原因')
                db.execute("""INSERT INTO enrollment_payments
                           (enrollment_id,org_id,amount_cents,note,recorded_by,recorded_at,paid_on)
                           VALUES(%s,%s,%s,%s,%s,%s,%s)""",
                           (enrollment_id,actor['org_id'],amount,note,actor['id'],now,paid_on))
            self._record_enrollment_bonus(db, actor, enrollment_id, data['occurred_at'])
            roster = self._entry_roster(db, actor, data['class_id'], now, student_id=student_id,
                                        occurred_at=data['occurred_at'])
            added = roster['added_lessons']
            response = {'accepted': True, 'duplicate': False, 'student_id': student_id,
                        'enrollment_id': enrollment_id, 'ledger_id': ledger_id,
                        'class_id': data['class_id'], 'class_name': class_row['name'],
                        'name': data['name'], 'external_ref': data['external_ref'],
                        'opening_units': data['opening_units'], 'gifted_units': gifted_units,
                        'balance_units': data['opening_units'], 'balance_revision': 1,
                        'occurred_at': data['occurred_at'], 'source_ref': data['source_ref'],
                        'lesson_rosters_changed': bool(added), 'lesson_count': added, 'lesson_details': roster['lesson_details'],
                        'amount_cents': amount, 'paid_on':paid_on, 'audited': True}
            if linked:
                self._link_course_account(db,actor,linked,student_id,info)
                self._audit(db,actor,'course_account_link',linked,{'target_id':student_id,'enrollment_id':enrollment_id},now)
            self._audit(db, actor, 'admin_student_enrolled', enrollment_id,
                        {'student_id': student_id, 'class_id': data['class_id'],
                         'name': data['name'], 'external_ref': data['external_ref'],
                         'opening_units': data['opening_units'], 'gifted_units': gifted_units,
                         'occurred_at': data['occurred_at'],
                         'source_ref': data['source_ref'], 'reason': data['reason'],
                         'amount_cents':amount,'paid_on':paid_on,'shared_source_confirmed':bool(data.get('shared_source_confirmed')),
                         'lesson_rosters_changed': bool(added)}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_update_student(self, token, student_id, data):
        return self.command(token, 'user', lambda db, actor: self._update_student(db, actor, student_id, data))

    def _update_student(self, db, actor, student_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_update_student', {'student_id': student_id, **data})
        self._require_campus_operations(actor)
        self._lock_command(db, actor, reference)
        student = db.execute('''SELECT id,name,external_ref,active FROM students
            WHERE org_id=%s AND id=%s FOR UPDATE''',
            (actor['org_id'], student_id)).fetchone()
        if not student:
            raise Problem(404, 'student_missing', '未找到学生')
        class_ids = data['class_ids']
        if not class_ids or len(set(class_ids)) != len(class_ids):
            raise Problem(422, 'invalid_classes', '请至少选择一个班级，且不能重复')
        target_classes = db.execute('''SELECT id,name FROM classes
            WHERE org_id=%s AND id=ANY(%s) ORDER BY name,id FOR UPDATE''',
            (actor['org_id'], class_ids)).fetchall()
        if len(target_classes) != len(class_ids):
            raise Problem(404, 'class_missing', '未找到目标班级')
        self._scope_student_write(db, actor, student_id)
        for class_id in class_ids:
            self._scope_record(db, actor, 'classes', class_id)
        prior = self._prior(db, actor, reference, digest)
        if prior:
            return prior
        name, external_ref = data['name'].strip(), data['external_ref'].strip()
        if not name or not external_ref or not data['reason'].strip():
            raise Problem(422, 'invalid_student', '请完整填写学生资料、班级、学籍状态和操作原因')
        version_row = db.execute('''SELECT version FROM student_versions
            WHERE org_id=%s AND student_id=%s FOR UPDATE''',
            (actor['org_id'], student_id)).fetchone()
        current_version = version_row['version'] if version_row else 0
        if current_version != data['expected_version']:
            raise Problem(409, 'student_changed', '学生资料已被其他操作更新，请刷新后重新核对')
        if db.execute('''SELECT 1 FROM students WHERE org_id=%s AND external_ref=%s AND id<>%s''',
                      (actor['org_id'], external_ref, student_id)).fetchone():
            raise Problem(409, 'external_ref_conflict', '该学号已属于其他学生')
        current = db.execute('''SELECT class_id FROM student_class_enrollments
            WHERE org_id=%s AND student_id=%s AND left_at IS NULL ORDER BY class_id FOR UPDATE''',
            (actor['org_id'], student_id)).fetchall()
        previous_ids = [row['class_id'] for row in current]
        target_ids = sorted(class_ids)
        removed_ids = sorted(set(previous_ids) - set(target_ids))
        added_ids = sorted(set(target_ids) - set(previous_ids))
        deactivated = student['active'] and not data['active']
        reactivated = not student['active'] and data['active']
        if deactivated:
            removed_ids = previous_ids
            added_ids = []
        if added_ids and db.execute("""SELECT 1 FROM student_long_absences
            WHERE org_id=%s AND student_id=%s AND source_class_id=ANY(%s) AND status='approved'""",
            (actor['org_id'], student_id, added_ids)).fetchone():
            raise Problem(409, 'student_long_absence', '该学生已设为长期不来，请在「长期不来学生」中恢复上课')
        removed = {'removed_lesson_ids': [], 'retained_processed_lesson_ids': []}
        now = self.clock()
        for removed_id in removed_ids:
            result = self._remove_pristine_future_rosters(
                db, actor['org_id'], student_id, removed_id, now)
            removed['removed_lesson_ids'].extend(result['removed_lesson_ids'])
            removed['retained_processed_lesson_ids'].extend(result['retained_processed_lesson_ids'])
            db.execute('''UPDATE student_class_enrollments SET left_at=%s
                WHERE org_id=%s AND student_id=%s AND class_id=%s AND left_at IS NULL''',
                (now, actor['org_id'], student_id, removed_id))
        for added_id in added_ids:
            db.execute('''INSERT INTO student_class_enrollments
                (id,org_id,student_id,class_id,joined_at,left_at,created_at)
                VALUES(%s,%s,%s,%s,%s,NULL,%s)''',
                (uid(), actor['org_id'], student_id, added_id, now, now))
        db.execute('''UPDATE students SET name=%s,external_ref=%s,active=%s
            WHERE org_id=%s AND id=%s''',
            (name, external_ref, data['active'], actor['org_id'], student_id))
        version = current_version + 1
        db.execute('''INSERT INTO student_versions(org_id,student_id,version,updated_at)
            VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,student_id) DO UPDATE
            SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
            (actor['org_id'], student_id, version, now))
        added = {'ready_lessons': [], 'skipped_lessons': [], 'already_present_lessons': []}
        if data['active'] and (added_ids or reactivated):
            candidates = self._future_roster_candidates(db, actor, student_id, lock=True)
            for lesson in candidates['ready_lessons']:
                db.execute('''INSERT INTO lesson_students
                    (org_id,class_id,lesson_id,student_id,expected,charge_units)
                    VALUES(%s,%s,%s,%s,TRUE,%s)''',
                    (actor['org_id'], lesson['class_id'], lesson['lesson_id'],
                     student_id, lesson['charge_units']))
                db.execute('''INSERT INTO attendance_records
                    (org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                    VALUES(%s,%s,%s,'missing',0,NULL,%s)''',
                    (actor['org_id'], lesson['lesson_id'], student_id, now))
            added = candidates
        active_ids = target_ids if data['active'] else []
        response = {'accepted': True, 'duplicate': False, 'student_id': student_id,
                    'name': name, 'external_ref': external_ref, 'active': data['active'],
                    'previous_class_ids': previous_ids, 'class_ids': active_ids,
                    'class_names': [row['name'] for row in target_classes] if data['active'] else [],
                    'class_id': active_ids[0] if active_ids else None,
                    'previous_active': student['active'],
                    'previous_version': current_version, 'version': version,
                    'removed_future_lesson_ids': removed['removed_lesson_ids'],
                    'removed_future_count': len(removed['removed_lesson_ids']),
                    'retained_processed_lesson_ids': removed['retained_processed_lesson_ids'],
                    'retained_processed_count': len(removed['retained_processed_lesson_ids']),
                    'added_future_lessons': added['ready_lessons'],
                    'added_future_count': len(added['ready_lessons']),
                    'skipped_future_lessons': added['skipped_lessons'],
                    'skipped_future_count': len(added['skipped_lessons']),
                    'already_present_count': len(added['already_present_lessons']),
                    'balance_changed': False, 'history_changed': False, 'audited': True}
        self._audit(db, actor, 'admin_student_updated', student_id,
                    {'previous': dict(student), 'name': name, 'external_ref': external_ref,
                     'active': data['active'], 'previous_class_ids': previous_ids,
                     'class_ids': active_ids, 'previous_version': current_version, 'version': version,
                     'reason': data['reason'],
                     'removed_future_lesson_ids': removed['removed_lesson_ids'],
                     'retained_processed_lesson_ids': removed['retained_processed_lesson_ids'],
                     'added_future_lesson_ids': [row['lesson_id'] for row in added['ready_lessons']],
                     'skipped_future_count': len(added['skipped_lessons']),
                     'balance_changed': False, 'history_changed': False}, now)
        self._save_command(db, actor, reference, digest, response, now)
        return response

    def admin_renewal(self, token, data, *, check_only=False):
        reference = data['command_ref']
        gifted_units = data.get('gifted_units', 0)
        digest = registration_digest('admin_renewal', data)
        def run(db, actor):
            if 'performance_reviewer' in actor['roles']:
                actor = self._reviewer_registration_actor(db, actor, data.get('campus_id'))
            else:
                self._require_campus_operations(actor)
            self._scope_student_write(db, actor, data["student_id"])
            self._lock_command(db, actor, reference)
            student = db.execute('''SELECT s.name,s.active,sb.units,sb.revision
                FROM students s
                JOIN student_balances sb ON sb.org_id=s.org_id AND sb.student_id=s.id
                WHERE s.org_id=%s AND s.id=%s FOR NO KEY UPDATE OF s,sb''',
                (actor['org_id'], data['student_id'])).fetchone()
            if not student:
                raise Problem(404, 'student_missing', '未找到学生或课时余额')
            self._scope_student_write(db, actor, data['student_id'])
            if not student['active']:
                raise Problem(409, 'student_inactive', '学生已停用，请先核对学籍状态')
            course = db.execute('''SELECT co.id,co.name,co.unit_price_cents AS current_unit_price_cents
                FROM courses co WHERE co.org_id=%s AND co.id=%s AND co.active=TRUE
                  AND EXISTS(SELECT 1 FROM student_class_enrollments e
                    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                    WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL AND c.course_id=co.id)''',
                (actor['org_id'], data['course_id'], actor['org_id'], data['student_id'])).fetchone()
            if not course:
                raise Problem(409, 'course_scope', '学生未报读该课程，或课程已停用')
            campus_rows = db.execute("""SELECT DISTINCT c.campus_id FROM student_class_enrollments e
                JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL AND c.course_id=%s""",
                (actor['org_id'], data['student_id'], data['course_id'])).fetchall()
            eligible = {row['campus_id'] for row in campus_rows}
            campus_id = data.get('campus_id') or actor.get('campus_id')
            if campus_id is None and len(eligible) == 1:
                campus_id = next(iter(eligible))
            if campus_id not in eligible or (campus_id is None and len(eligible) > 1):
                raise Problem(409, 'renewal_campus_required', '请选择该课程对应的收费校区')
            self._require_campus_match(actor, campus_id)
            # Permission and current student state are rechecked even for retries.
            prior = self._prior(db, actor, reference, digest)
            if check_only:
                return {'found':bool(prior),'receipt':prior}
            if prior:
                return prior
            if type(gifted_units) is not int or not 0 <= gifted_units <= data['units_added']:
                raise Problem(422, 'invalid_gifted_units', '赠送课时须在零和总入账课时之间')
            if gifted_units == data['units_added'] and data['amount_cents'] > 0:
                raise Problem(422, 'gifted_renewal_amount', '全部为赠送课时时，实收金额应为 0 元')
            if not data['source_ref'].strip():
                raise Problem(422, 'invalid_source_ref', '请填写业务来源编号')
            if (type(data['amount_cents']) is not int or not 0 <= data['amount_cents'] <= 100000000 or
                    type(data['unit_price_cents']) is not int or not 0 <= data['unit_price_cents'] <= 100000000):
                raise Problem(422, 'invalid_renewal_price', '实收金额和成交单价必须是非负整数分')
            if db.execute('SELECT 1 FROM renewal_records WHERE org_id=%s AND source_ref=%s',
                          (actor['org_id'], data['source_ref'])).fetchone():
                raise Problem(409, 'source_ref_conflict', '该业务来源编号已登记，请核对后更换')
            now = self.clock()
            if data['occurred_at'] > now + 120:
                raise Problem(409, 'renewal_clock', '续费时间超前，请核对业务发生时间')
            paid_on = self._receipt_date(data,now)
            self._check_shared_reference(db,actor,data,campus_id,enrollment=False)
            units = student['units'] + data['units_added']
            if not MIN_UNITS <= units <= MAX_UNITS:
                raise Problem(409, 'balance_limit', '续费后余额超出允许范围，请核对课时')
            followup_teacher = data.get('followup_teacher_id') if data['amount_cents'] > 0 else None
            if data['amount_cents'] > 0 and not followup_teacher:
                raise Problem(422, 'renewal_followup_required', '请为实收续费选择跟进老师')
            rule = self._reward_rule(db, actor, campus_id, data['occurred_at']) if followup_teacher else None
            awaiting_rule = bool(followup_teacher and not rule and actor.get('owner_manages_operations'))
            bonus = (rule['renewal_cents'] if rule else
                     RENEWAL_BONUS_CENTS if followup_teacher and not awaiting_rule else 0)
            if followup_teacher:
                if not db.execute("""SELECT 1 FROM users u JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
                    WHERE u.org_id=%s AND u.id=%s AND u.active AND r.role='teacher' AND (
                      EXISTS (SELECT 1 FROM teacher_campuses cp
                        WHERE cp.org_id=u.org_id AND cp.user_id=u.id AND cp.campus_id=%s)
                      OR EXISTS (SELECT 1 FROM teacher_classes tc JOIN classes c
                        ON c.org_id=tc.org_id AND c.id=tc.class_id
                        WHERE tc.org_id=u.org_id AND tc.user_id=u.id
                          AND c.campus_id IS NOT DISTINCT FROM %s AND c.archived_at IS NULL))""",
                    (actor['org_id'], followup_teacher, campus_id, campus_id)).fetchone():
                    raise Problem(422, 'renewal_followup_invalid', '请选择在用的教师账号')
                bonus_month = datetime.fromtimestamp(data['occurred_at'], CHINA_TZ).date().isoformat()[:7]
                self._lock_workbench_payroll(db, actor['org_id'], bonus_month)
            renewal_id, ledger_id = uid(), uid()
            revision = student['revision'] + 1
            db.execute('''INSERT INTO renewal_records
                (id,org_id,student_id,course_id,units_added,amount_cents,unit_price_cents,
                 occurred_at,source_ref,actor_id,reason,created_at,campus_id,followup_teacher_id,renewal_bonus_cents,gifted_units,rule_id,paid_on)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (renewal_id, actor['org_id'], data['student_id'], data['course_id'], data['units_added'],
                 data['amount_cents'], data['unit_price_cents'], data['occurred_at'],
                 data['source_ref'], actor['id'], data['reason'], now, campus_id, followup_teacher, bonus, gifted_units,rule and rule['id'],paid_on))
            if awaiting_rule:
                db.execute('INSERT INTO pending_renewal_rules(renewal_id) VALUES(%s)', (renewal_id,))
            db.execute('''UPDATE low_hours_followups SET closed_at=%s,renewal_id=%s
                WHERE org_id=%s AND student_id=%s AND closed_at IS NULL''',
                (now, renewal_id, actor['org_id'], data['student_id']))
            db.execute('''UPDATE student_balances SET units=%s,revision=%s,updated_at=%s
                WHERE org_id=%s AND student_id=%s AND revision=%s''',
                (units, revision, now, actor['org_id'], data['student_id'], student['revision']))
            db.execute('''INSERT INTO balance_ledger
                (id,org_id,student_id,kind,source_event_id,previous_units,units_delta,units,
                 previous_revision,revision,actor_type,actor_id,reason,created_at)
                VALUES(%s,%s,%s,'renewal',%s,%s,%s,%s,%s,%s,'user',%s,%s,%s)''',
                (ledger_id, actor['org_id'], data['student_id'], renewal_id, student['units'],
                 data['units_added'], units, student['revision'], revision, actor['id'],
                 data['reason'], now))
            bindings = db.execute('''SELECT id FROM parent_student_bindings
                WHERE org_id=%s AND student_id=%s AND unbound_at IS NULL ORDER BY id''',
                (actor['org_id'], data['student_id'])).fetchall()
            for binding in bindings:
                payload = {'student_name': student['name'], 'course_id': course['id'],
                           'course_name': course['name'], 'units_added': data['units_added'], 'gifted_units': gifted_units,
                           'amount_cents': data['amount_cents'], 'balance_units': units,
                           'occurred_at': data['occurred_at'], 'source_ref': data['source_ref']}
                db.execute('''INSERT INTO notification_outbox
                    (id,org_id,binding_id,student_id,kind,source_event_id,payload,status,
                     attempts,next_attempt_at,created_at)
                    VALUES(%s,%s,%s,%s,'renewal',%s,%s,'pending',0,%s,%s)''',
                    (uid(), actor['org_id'], binding['id'], data['student_id'], renewal_id,
                     Jsonb(payload), now, now))
            response = {'accepted': True, 'duplicate': False, 'renewal_id': renewal_id,
                        'ledger_id': ledger_id, 'student_id': data['student_id'],
                        'course_id': course['id'], 'course_name': course['name'],
                        'units_added': data['units_added'], 'gifted_units': gifted_units, 'amount_cents': data['amount_cents'],
                        'unit_price_cents': data['unit_price_cents'],
                        'previous_balance_units': student['units'], 'balance_units': units,
                        'balance_revision': revision, 'occurred_at': data['occurred_at'],
                        'source_ref': data['source_ref'], 'campus_id': campus_id, 'paid_on':paid_on, 'notification_tasks': len(bindings),
                        'followup_teacher_id': followup_teacher, 'renewal_bonus_cents': bonus,
                        'notification_status': 'pending' if bindings else 'no_active_bindings',
                        'wechat_sending_enabled': False, 'audited': True}
            self._audit(db, actor, 'admin_renewal_recorded', renewal_id,
                        {'student_id': data['student_id'], 'course_id': course['id'],
                         'units_added': data['units_added'], 'gifted_units': gifted_units, 'amount_cents': data['amount_cents'],
                         'unit_price_cents': data['unit_price_cents'],
                         'previous_balance_units': student['units'], 'balance_units': units,
                         'occurred_at': data['occurred_at'], 'source_ref': data['source_ref'],
                         'paid_on':paid_on,'shared_source_confirmed':bool(data.get('shared_source_confirmed')),
                         'reason': data['reason'], 'notification_tasks': len(bindings)}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    @staticmethod
    def _course_values(data):
        name = data['name'].strip()
        content = data['content'].strip()
        price = data['unit_price_cents']
        if not name or len(name) > 80 or not content or len(content) > 2000:
            raise Problem(422, 'invalid_course', '请填写课程名称、课程内容，并控制在允许长度内')
        if type(price) is not int or not 0 <= price <= 100000000:
            raise Problem(422, 'invalid_course_price', '课程单价必须是非负整数分，且不超过 1000000 元')
        if not data['reason'].strip():
            raise Problem(422, 'invalid_course_reason', '请填写操作原因')
        return name, content, price

    @staticmethod
    def _lock_course_catalog(db, org_id):
        # courses has no version column; serialize catalog writes without adding a table.
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))',
                   ('course-catalog:' + org_id,))

    def admin_courses(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            rows = db.execute('''SELECT co.id,co.name,co.content,co.unit_price_cents,co.active,co.created_at,
                    fee.rate_cents AS teaching_fee_cents,COALESCE(fee.version,0) AS teaching_fee_version,
                    fee.effective_at AS teaching_fee_effective_at,
                    current_fee.rate_cents AS current_teaching_fee_cents,
                    (SELECT count(*) FROM classes c WHERE c.org_id=co.org_id AND c.course_id=co.id AND (%s::text IS NULL OR c.campus_id=%s)) AS class_count
                FROM courses co LEFT JOIN LATERAL (
                    SELECT rate_cents,version,effective_at FROM course_teaching_fee_rates
                    WHERE org_id=co.org_id AND course_id=co.id ORDER BY version DESC LIMIT 1
                ) fee ON TRUE LEFT JOIN LATERAL (
                    SELECT rate_cents FROM course_teaching_fee_rates
                    WHERE org_id=co.org_id AND course_id=co.id AND effective_at<=%s
                    ORDER BY effective_at DESC,version DESC LIMIT 1
                ) current_fee ON TRUE WHERE co.org_id=%s
                ORDER BY co.active DESC,co.name,co.id''',
                (actor.get('campus_id'), actor.get('campus_id'), self.clock(), actor['org_id'])).fetchall()
            return {'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def admin_set_course_teaching_fee(self, token, course_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_set_course_teaching_fee', dict(data, course_id=course_id))
        def run(db, actor):
            if not self._owner_manages_org(actor):
                self._require_admin(actor)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = self.clock()
            result = self._write_course_teaching_fee(db, actor, course_id, data, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    @staticmethod
    def _course_fee_proposal_digest(course_id, data):
        return canonical_digest('course_fee_proposal', dict(data, course_id=course_id))

    @staticmethod
    def _course_fee_effective_at(effective_date, now):
        if not effective_date:
            return now + 1
        try:
            selected = datetime.strptime(effective_date, '%Y-%m-%d').replace(tzinfo=CHINA_TZ)
            if selected.date().isoformat() != effective_date:
                raise ValueError()
        except (TypeError, ValueError):
            raise Problem(422, 'fee_effective_date', '请选择有效的费率生效日期') from None
        if selected.date() < datetime.fromtimestamp(now, CHINA_TZ).date():
            raise Problem(422, 'fee_effective_date', '生效日期须为今天或未来日期')
        return max(int(selected.timestamp()), now + 1)

    def _write_course_teaching_fee(self, db, actor, course_id, data, now):
        org_id = actor['org_id']
        if not db.execute('SELECT 1 FROM courses WHERE org_id=%s AND id=%s FOR UPDATE',
                          (org_id, course_id)).fetchone():
            raise Problem(404, 'course_missing', '未找到课程')
        previous = db.execute('''SELECT rate_cents,version FROM course_teaching_fee_rates
            WHERE org_id=%s AND course_id=%s ORDER BY version DESC LIMIT 1''',
            (org_id, course_id)).fetchone()
        version = previous['version'] if previous else 0
        if version != data['expected_version']:
            raise Problem(409, 'course_fee_changed', '课时费规则已更新，请刷新后重试')
        rate = data['rate_cents']
        effective_at = self._course_fee_effective_at(data.get('effective_date'), now)
        db.execute('''INSERT INTO course_teaching_fee_rates(org_id,course_id,version,effective_at,rate_cents)
            VALUES(%s,%s,%s,%s,%s)''', (org_id, course_id, version + 1, effective_at, rate))
        result = {'course_id': course_id, 'rate_cents': rate, 'version': version + 1,
                  'effective_at': effective_at, 'duplicate': False}
        self._audit(db, actor, 'course_teaching_fee_changed', course_id,
                    {**result, 'previous_rate_cents': previous['rate_cents'] if previous else None,
                     'reason': data['reason']}, now)
        return result

    def admin_create_course(self, token, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_create_course', data)
        def run(db, actor):
            if 'campus_admin' not in actor['roles']:
                if actor.get('managed_access') or actor.get('staff_role'):
                    raise Problem(403, 'campus_admin_required', '仅校区管理员可以新建课程')
                self._require_admin(actor)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            name, content, price = self._course_values(data)
            self._lock_course_catalog(db, actor['org_id'])
            if db.execute('SELECT 1 FROM courses WHERE org_id=%s AND name=%s',
                          (actor['org_id'], name)).fetchone():
                raise Problem(409, 'course_name_conflict', '该课程名称已存在')
            now, course_id = self.clock(), uid()
            db.execute('''INSERT INTO courses(id,org_id,name,content,unit_price_cents,active,created_at)
                VALUES(%s,%s,%s,%s,%s,TRUE,%s)''',
                       (course_id, actor['org_id'], name, content, price, now))
            response = {'accepted': True, 'duplicate': False, 'course_id': course_id,
                        'name': name, 'content': content, 'unit_price_cents': price,
                        'active': True, 'class_count': 0, 'balance_changed': False,
                        'history_changed': False, 'historical_renewals_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_course_created', course_id,
                        {'name': name, 'content': content, 'unit_price_cents': price,
                         'active': True, 'reason': data['reason'], 'campus_id': actor.get('campus_id'),
                         'balance_changed': False,
                         'history_changed': False, 'historical_renewals_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_update_course(self, token, course_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_update_course', {'course_id': course_id, **data})
        def run(db, actor):
            if not self._owner_manages_org(actor):
                self._require_admin(actor)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            name, content, price = self._course_values(data)
            if type(data['active']) is not bool:
                raise Problem(422, 'invalid_course_status', '课程状态必须是启用或停用')
            self._lock_course_catalog(db, actor['org_id'])
            course = db.execute('''SELECT id,name,content,unit_price_cents,active FROM courses
                WHERE org_id=%s AND id=%s FOR UPDATE''', (actor['org_id'], course_id)).fetchone()
            if not course:
                raise Problem(404, 'course_missing', '未找到课程')
            if db.execute('SELECT 1 FROM courses WHERE org_id=%s AND name=%s AND id<>%s',
                          (actor['org_id'], name, course_id)).fetchone():
                raise Problem(409, 'course_name_conflict', '该课程名称已存在')
            now = self.clock()
            db.execute('''UPDATE courses SET name=%s,content=%s,unit_price_cents=%s,active=%s
                WHERE org_id=%s AND id=%s''',
                       (name, content, price, data['active'], actor['org_id'], course_id))
            response = {'accepted': True, 'duplicate': False, 'course_id': course_id,
                        'previous_name': course['name'], 'previous_content': course['content'],
                        'previous_unit_price_cents': course['unit_price_cents'],
                        'previous_active': course['active'], 'name': name, 'content': content,
                        'unit_price_cents': price, 'active': data['active'],
                        'balance_changed': False, 'history_changed': False,
                        'historical_renewals_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_course_updated', course_id,
                        {'previous': dict(course), 'name': name, 'content': content,
                         'unit_price_cents': price, 'active': data['active'],
                         'reason': data['reason'], 'balance_changed': False,
                         'history_changed': False, 'historical_renewals_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_classes(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            if 'owner' not in actor['roles']:
                self._lock_lesson_schedule(db, actor['org_id'])
                self._apply_due_handovers(db,actor['org_id'],self.clock())
            rows = db.execute('''SELECT c.id,c.name,c.course_id,c.campus_id,c.joint_teaching,c.transfer_capacity,co.name AS course_name,
                    (SELECT json_build_object('id',h.id,'effective_at',h.effective_at,'status',h.status,
                        'blocked_reason',h.blocked_reason,'outgoing',src.display_name,'incoming',dest.display_name)
                     FROM class_handovers h JOIN users src ON src.id=h.outgoing_id AND src.org_id=h.org_id
                     JOIN users dest ON dest.id=h.incoming_id AND dest.org_id=h.org_id
                     WHERE h.org_id=c.org_id AND h.class_id=c.id AND h.status IN ('pending','blocked')) AS handover,
                    ap.name AS annual_program_name,ap.annual_fee_cents,
                    co.content AS course_content,co.unit_price_cents,co.active AS course_active,
                    COALESCE(cv.version,0) AS version,
                    (SELECT count(*) FROM student_class_enrollments e
                        WHERE e.org_id=c.org_id AND e.class_id=c.id AND e.left_at IS NULL) AS student_count,
                    (SELECT count(*) FROM student_class_enrollments e JOIN students s
                        ON s.org_id=e.org_id AND s.id=e.student_id
                        WHERE e.org_id=c.org_id AND e.class_id=c.id AND e.left_at IS NULL AND s.active=TRUE) AS active_student_count,
                    COALESCE(teachers.ids,'{}') AS teacher_ids, COALESCE(teachers.names,'{}') AS teacher_names
                FROM classes c JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN LATERAL (
                    SELECT array_agg(tc.user_id ORDER BY tc.user_id) AS ids,
                           array_agg(u.display_name ORDER BY tc.user_id) AS names
                    FROM teacher_classes tc LEFT JOIN users u ON u.org_id=tc.org_id AND u.id=tc.user_id
                    WHERE tc.org_id=c.org_id AND tc.class_id=c.id
                ) teachers ON TRUE
                LEFT JOIN annual_program_classes ac ON ac.org_id=c.org_id AND ac.class_id=c.id
                LEFT JOIN annual_programs ap ON ap.org_id=ac.org_id AND ap.id=ac.program_id
                LEFT JOIN class_versions cv ON cv.org_id=c.org_id AND cv.class_id=c.id
                WHERE c.org_id=%s AND c.archived_at IS NULL AND (%s::text IS NULL OR c.campus_id=%s) ORDER BY c.name,c.id''',
                (actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def admin_create_class(self, token, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_create_class', data)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            self._lock_lesson_schedule(db, actor['org_id'])
            course = db.execute('SELECT id,name FROM courses WHERE org_id=%s AND id=%s AND active=TRUE',
                                (actor['org_id'], data['course_id'])).fetchone()
            if not course:
                raise Problem(404, 'course_missing', '未找到有效课程')
            name = data['name'].strip()
            if not name or not data['reason'].strip():
                raise Problem(422, 'invalid_class', '请填写班级名称、课程和操作原因')
            if db.execute('SELECT 1 FROM classes WHERE org_id=%s AND name=%s',
                          (actor['org_id'], name)).fetchone():
                raise Problem(409, 'class_name_conflict', '该班级名称已存在')
            now, class_id = self.clock(), uid()
            campus_id = data.get('campus_id') or actor.get('campus_id')
            self._require_campus_match(actor, campus_id)
            if campus_id:
                self._campus_exists(db, actor['org_id'], campus_id)
            elif actor.get('managed_access'):
                raise Problem(422, 'class_campus_required', '新班级须选择校区')
            db.execute('''INSERT INTO classes(id,org_id,name,course_id,created_at,campus_id,transfer_capacity)
                       VALUES(%s,%s,%s,%s,%s,%s,%s)''',
                       (class_id, actor['org_id'], name, course['id'], now, campus_id,data.get('transfer_capacity')))
            response = {'accepted': True, 'duplicate': False, 'class_id': class_id,
                        'name': name, 'course_id': course['id'], 'course_name': course['name'], 'version': 0,
                        'student_count': 0, 'active_student_count': 0, 'teacher_ids': [],
                        'transfer_capacity': data.get('transfer_capacity'),
                        'balance_changed': False, 'history_changed': False, 'audited': True}
            if data.get('schedule'):
                response.update(self._start_class_schedule(db, actor, class_id, campus_id, data['schedule'], now))
            self._audit(db, actor, 'admin_class_created', class_id,
                        {'name': name, 'course_id': course['id'], 'course_name': course['name'], 'version': 0,
                         'reason': data['reason'], 'schedule_id': response.get('schedule_id'),
                         'transfer_capacity': data.get('transfer_capacity'),
                         'schedule_mode': response.get('schedule_mode'), 'teacher_ids': response['teacher_ids'],
                         'balance_changed': False,
                         'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def preview_class_schedule(self, token, data):
        def run(db, actor):
            self._require_campus_operations(actor)
            campus_id = data.get('campus_id') or actor.get('campus_id')
            self._require_campus_match(actor, campus_id)
            if campus_id:
                self._campus_exists(db, actor['org_id'], campus_id)
            elif actor.get('managed_access'):
                raise Problem(422, 'class_campus_required', '新班级须选择校区')
            if not data.get('schedule'):
                raise Problem(422,'invalid_class_schedule','请先填写上课时间')
            if not db.execute('SELECT 1 FROM courses WHERE org_id=%s AND id=%s AND active',
                              (actor['org_id'],data['course_id'])).fetchone():
                raise Problem(404,'course_missing','未找到有效课程')
            return self._start_class_schedule(db,actor,None,campus_id,data['schedule'],self.clock())
        return self.command(token,'user',run)

    def _start_class_schedule(self, db, actor, class_id, campus_id, schedule, now):
        try:
            first = date.fromisoformat(schedule['first_date'])
            starts_at = datetime.fromisoformat(first.isoformat() + 'T' + schedule['start_time']).replace(tzinfo=CHINA_TZ)
            ends_at = datetime.fromisoformat(first.isoformat() + 'T' + schedule['end_time']).replace(tzinfo=CHINA_TZ)
        except ValueError:
            raise Problem(422, 'invalid_class_schedule', '请填写有效的首节课日期和起止时间') from None
        duration = (ends_at - starts_at) // timedelta(minutes=1)
        if starts_at.timestamp() <= now or not 1 <= duration <= 720:
            raise Problem(422, 'invalid_class_schedule', '首节课须在未来，结束时间须比开始时间晚且时长不超过 12 小时')
        teacher_id, second_id = schedule['teacher_id'], schedule.get('second_teacher_id')
        mode = schedule.get('mode') or 'single'
        if (mode not in {'single', 'joint', 'alternating'}
                or (mode == 'single' and second_id)
                or (mode != 'single' and (not second_id or second_id == teacher_id))):
            raise Problem(422, 'invalid_schedule_teachers', '双教师排课须选择两名不同的教师')
        interval = schedule['interval_weeks']
        if mode == 'alternating' and (interval != 1 or first.toordinal() > date.max.toordinal() - 7):
            raise Problem(422, 'invalid_class_schedule', '每周轮换需要连续两周的有效日期')
        teacher_ids = [teacher_id, second_id] if second_id else [teacher_id]
        org_id = actor['org_id']
        self._scope_teachers(db, actor, teacher_ids)
        teachers = db.execute('''SELECT u.id,u.display_name,cp.campus_id FROM users u
            JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
            LEFT JOIN teacher_campuses cp ON cp.org_id=u.org_id AND cp.user_id=u.id
            WHERE u.org_id=%s AND u.id=ANY(%s) AND r.role='teacher' AND u.active
            ORDER BY u.id FOR UPDATE OF u''', (org_id, teacher_ids)).fetchall()
        if len(teachers) != len(teacher_ids):
            raise Problem(409, 'teacher_scope', '请选择在用的教师账号')
        if second_id and campus_id and any(teacher['campus_id'] != campus_id for teacher in teachers):
            raise Problem(409, 'teacher_scope', '两位教师都须属于班级所在校区')
        if first.toordinal()>date.max.toordinal()-27 or interval not in (1,2):
            raise Problem(422, 'invalid_class_schedule', '请核对首节课日期和间隔')
        # Include regular slots beyond the rolling timetable without creating lessons during preview.
        projected = set()
        for assigned_id in teacher_ids:
            self._materialize_regular_lessons(db,org_id,first,first+timedelta(days=27),now,
                                             teacher_id=assigned_id,projected=projected)
        names = {row['id']:row['display_name'] for row in teachers}
        preview = []
        for week in range(0,4,interval):
            day = first + timedelta(weeks=week)
            starts = int(starts_at.timestamp()) + week*604800
            ends = starts + duration*60
            assigned = [teacher_ids[week%2]] if mode=='alternating' else teacher_ids
            conflicts = []
            for person in assigned:
                try:
                    self._require_teacher_availability(db,org_id,[person],starts,ends)
                except Problem as error:
                    if error.code!='teacher_time_conflict':
                        raise
                    conflicts.append(names[person])
                else:
                    if any(person in ids and a<ends and b>starts for a,b,ids in projected):
                        conflicts.append(names[person])
            preview.append({'date':day.isoformat(),'teachers':[names[p] for p in assigned],
                            'conflicts':conflicts})
        if class_id is None:
            return {'items':preview}
        clash = next((row for row in preview if row['conflicts']),None)
        if clash:
            raise Problem(409,'teacher_time_conflict',clash['date']+' · '+'、'.join(clash['conflicts'])+' 已有其他课堂')
        if mode == 'joint':
            db.execute('UPDATE classes SET joint_teaching=TRUE WHERE org_id=%s AND id=%s', (org_id, class_id))
        last = date.fromordinal(min(date.max.toordinal(), first.toordinal() + REGULAR_SCHEDULE_DAYS - 1))
        for assigned_id in teacher_ids:
            self._materialize_regular_lessons(db, org_id, first, last, now, teacher_id=assigned_id)
            db.execute('INSERT INTO teacher_classes (org_id,user_id,class_id) VALUES(%s,%s,%s)',
                       (org_id, assigned_id, class_id))
        if mode == 'alternating':
            templates = [(first, 2, teacher_id, None), (first + timedelta(days=7), 2, second_id, None)]
        else:
            templates = [(first, interval, teacher_id, second_id)]
        schedule_ids = []
        for anchor, frequency, primary_id, co_teacher_id in templates:
            schedule_id = uid()
            schedule_ids.append(schedule_id)
            db.execute('''INSERT INTO class_schedule_templates
                (id,org_id,class_id,weekday,interval_weeks,anchor_date,start_time,end_time,duration_minutes,
                 end_day_offset,effective_date,teacher_id,automatic_charge_units,co_teacher_id)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,0,%s,%s,%s,%s)''',
                (schedule_id, org_id, class_id, anchor.isoweekday(), frequency, anchor.isoformat(),
                 schedule['start_time'], schedule['end_time'], duration, anchor.isoformat(), primary_id,
                 self.regular_charge_units, co_teacher_id))
        self._materialize_regular_lessons(db, org_id, first, last, now, class_id=class_id,
                                          strict_teacher_conflicts=True)
        return {'schedule_id': schedule_ids[0], 'schedule_ids': schedule_ids, 'schedule_mode': mode,
                'first_lesson_date': first.isoformat(), 'teacher_ids': teacher_ids}

    def admin_update_class(self, token, class_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_update_class', {'class_id': class_id, **data})
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_record(db, actor, 'classes', class_id)
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            class_row = db.execute('''SELECT c.id,c.name,c.course_id,c.transfer_capacity,co.name AS course_name
                FROM classes c JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                WHERE c.org_id=%s AND c.id=%s FOR UPDATE OF c''', (actor['org_id'], class_id)).fetchone()
            if not class_row:
                raise Problem(404, 'class_missing', '未找到班级')
            course = db.execute('''SELECT id,name,active FROM courses
                WHERE org_id=%s AND id=%s AND (active=TRUE OR id=%s)''',
                                (actor['org_id'], data['course_id'], class_row['course_id'])).fetchone()
            if not course or (not course['active'] and course['id'] != class_row['course_id']):
                raise Problem(404, 'course_missing', '未找到有效课程')
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            name = data['name'].strip()
            if not name or not data['reason'].strip():
                raise Problem(422, 'invalid_class', '请填写班级名称、课程和操作原因')
            version_row = db.execute('''SELECT version FROM class_versions
                WHERE org_id=%s AND class_id=%s FOR UPDATE''', (actor['org_id'], class_id)).fetchone()
            current_version = version_row['version'] if version_row else 0
            if current_version != data['expected_version']:
                raise Problem(409, 'class_changed', '班级资料已被其他操作更新，请刷新后重新核对')
            if db.execute('SELECT 1 FROM classes WHERE org_id=%s AND name=%s AND id<>%s',
                          (actor['org_id'], name, class_id)).fetchone():
                raise Problem(409, 'class_name_conflict', '该班级名称已存在')
            now, version = self.clock(), current_version + 1
            if course['id'] != class_row['course_id']:
                db.execute('''INSERT INTO lesson_fee_courses(org_id,lesson_id,course_id)
                    SELECT org_id,id,%s FROM lessons WHERE org_id=%s AND class_id=%s AND starts_at<=%s
                    ON CONFLICT(org_id,lesson_id) DO NOTHING''',
                    (class_row['course_id'], actor['org_id'], class_id, now))
            capacity = data.get('transfer_capacity',class_row['transfer_capacity'])
            db.execute('UPDATE classes SET name=%s,course_id=%s,transfer_capacity=%s WHERE org_id=%s AND id=%s',
                       (name, course['id'], capacity, actor['org_id'], class_id))
            db.execute('''INSERT INTO class_versions(org_id,class_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,class_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], class_id, version, now))
            response = {'accepted': True, 'duplicate': False, 'class_id': class_id,
                        'previous_name': class_row['name'], 'previous_course_id': class_row['course_id'],
                        'previous_course_name': class_row['course_name'], 'course_id': course['id'],
                        'previous_transfer_capacity': class_row['transfer_capacity'], 'transfer_capacity': capacity,
                        'name': name, 'course_name': course['name'],
                        'previous_version': current_version, 'version': version,
                        'balance_changed': False, 'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_class_updated', class_id,
                        {'previous_name': class_row['name'], 'previous_course_id': class_row['course_id'],
                         'previous_course_name': class_row['course_name'], 'course_id': course['id'],
                         'previous_transfer_capacity': class_row['transfer_capacity'], 'transfer_capacity': capacity,
                         'name': name, 'course_name': course['name'], 'previous_version': current_version,
                         'version': version, 'reason': data['reason'],
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_accounts(self, token):
        def run(db, actor):
            self._require_account_operations(actor, read_only=True)
            include_staff = bool({'owner', 'account_admin'} & actor['roles'])
            rows = db.execute('''SELECT u.id,u.login,u.display_name,u.active,cp.id AS campus_id,cp.name AS campus_name,
                    access.role AS staff_role,base.is_teacher,u.activation_expires_at,u.legacy_password,u.password_reset_required,
                    COALESCE(uv.version,0) AS version,(c.user_id IS NOT NULL) AS password_configured,
                    COALESCE((SELECT array_agg(tc.class_id ORDER BY tc.class_id)
                        FROM teacher_classes tc JOIN classes c ON c.org_id=tc.org_id AND c.id=tc.class_id
                        WHERE tc.org_id=u.org_id AND tc.user_id=u.id AND (%s::text IS NULL OR c.campus_id=%s)),'{}') AS class_ids
                FROM users u
                LEFT JOIN teacher_campuses tc ON tc.org_id=u.org_id AND tc.user_id=u.id
                LEFT JOIN campuses cp ON cp.org_id=tc.org_id AND cp.id=tc.campus_id
                LEFT JOIN user_versions uv ON uv.org_id=u.org_id AND uv.user_id=u.id
                LEFT JOIN user_credentials c ON c.org_id=u.org_id AND c.user_id=u.id
                LEFT JOIN organization_staff_access access ON access.org_id=u.org_id AND access.user_id=u.id
                CROSS JOIN LATERAL (SELECT EXISTS(SELECT 1 FROM roles r
                    WHERE r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher') AS is_teacher) base
                WHERE u.org_id=%s AND (%s::text IS NULL OR cp.id=%s)
                  AND (base.is_teacher OR %s)
                  AND (%s OR (%s AND access.role IS NOT NULL) OR NOT EXISTS(
                      SELECT 1 FROM roles r WHERE r.org_id=u.org_id AND r.user_id=u.id AND r.role='admin'))
                ORDER BY u.active DESC,u.display_name,u.id''', (actor.get('campus_id'), actor.get('campus_id'), actor['org_id'],
                 actor.get('campus_id'), actor.get('campus_id'), include_staff,
                 bool(actor.get('owner_manages_operations')), include_staff)).fetchall()
            owner = self._owner_manages_org(actor)
            return {'items': [dict(row, editable=self._can_edit_managed_account(actor, row['staff_role'])
                                    and (not owner or row['staff_role'] is not None),
                                    can_transfer=owner and row['is_teacher'] and row['staff_role'] != 'owner')
                              for row in rows]}
        return self.command(token, 'user', run)

    def admin_campuses(self, token):
        def run(db, actor):
            self._require_account_operations(actor, read_only=True)
            return {'items': db.execute('SELECT id,name FROM campuses WHERE org_id=%s AND (%s::text IS NULL OR id=%s) ORDER BY name,id',
                                        (actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()}
        return self.command(token, 'user', run)

    def admin_create_campus(self, token, name):
        def run(db, actor):
            self._require_account_operations(actor, organization_wide=True)
            name_to_save = name.strip()
            if not name_to_save:
                raise Problem(422, 'invalid_campus', '请填写校区名称')
            row = db.execute('''INSERT INTO campuses(id,org_id,name) VALUES(%s,%s,%s)
                ON CONFLICT(org_id,name) DO NOTHING RETURNING id,name''',
                (uid(), actor['org_id'], name_to_save)).fetchone()
            if not row:
                raise Problem(409, 'campus_exists', '该校区名称已存在')
            self._audit(db, actor, 'campus_created', row['id'], {'name': row['name']}, self.clock())
            return row
        return self.command(token, 'user', run)

    @staticmethod
    def _set_teacher_campus(db, org_id, user_id, campus_id):
        campus = db.execute('SELECT id,name FROM campuses WHERE org_id=%s AND id=%s',
                            (org_id, campus_id)).fetchone()
        if not campus:
            raise Problem(404, 'campus_missing', '未找到本机构的校区')
        db.execute('''INSERT INTO teacher_campuses VALUES(%s,%s,%s)
            ON CONFLICT(org_id,user_id) DO UPDATE SET campus_id=EXCLUDED.campus_id''',
            (org_id, user_id, campus_id))
        return campus

    def admin_set_teacher_campus(self, token, user_id, campus_id):
        def run(db, actor):
            self._require_account_operations(actor, organization_wide=True)
            self._require_campus_match(actor, campus_id)
            self._lock_managed_account(db, actor, user_id, teacher_only=True)
            campus = self._set_teacher_campus(db, actor['org_id'], user_id, campus_id)
            self._audit(db, actor, 'teacher_campus_set', user_id, {'campus_id': campus_id}, self.clock())
            return {'campus_id': campus_id, 'campus_name': campus['name']}
        return self.command(token, 'user', run)

    def admin_create_account(self, token, data):
        return self.command(token, 'user', lambda db, actor: self._create_teacher_account(db, actor, data))

    def _create_teacher_account(self, db, actor, data, *, from_staff_request=False):
        reference = data['command_ref']
        action = 'admin_create_account'
        legacy_digest = canonical_digest(action, data)
        self._require_account_operations(actor, organization_wide=not actor.get('owner_manages_operations'))
        if self._owner_manages_org(actor) and not from_staff_request:
            raise Problem(403, 'campus_admin_required', '请由校区管理员开通本校区教师账号')
        self._require_campus_match(actor, data.get('campus_id'))
        digest = account_password_command_digest(action, data, actor)
        self._lock_command(db, actor, reference)
        prior = self._prior(db, actor, reference, digest, legacy_digest=legacy_digest)
        if prior:
            return prior
        try:
            login = identifier(data['login'])
            hashed, code = account_secret(data.get('password'))
        except (AttributeError, ValueError):
            raise Problem(422, 'invalid_account', '账号或密码格式不正确') from None
        display_name, reason = data['display_name'].strip(), data['reason'].strip()
        if not display_name or not reason:
            raise Problem(422, 'invalid_account', '请填写教师姓名和操作原因')
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('runtime-login:' + login,))
        if db.execute('SELECT 1 FROM users WHERE login=%s', (login,)).fetchone():
            raise Problem(409, 'login_exists', '这个登录账号已被使用')
        now, user_id = self.clock(), uid()
        db.execute('''INSERT INTO users(id,org_id,login,display_name,active,created_at,password_reset_required)
            VALUES(%s,%s,%s,%s,TRUE,%s,FALSE)''',
            (user_id, actor['org_id'], login, display_name, now))
        db.execute('INSERT INTO roles VALUES(%s,%s,\'teacher\')',
                   (actor['org_id'], user_id))
        db.execute('INSERT INTO user_credentials VALUES(%s,%s,%s,%s)',
                   (actor['org_id'], user_id, hashed, now))
        db.execute('INSERT INTO user_versions VALUES(%s,%s,0,%s)',
                   (actor['org_id'], user_id, now))
        response = {'accepted': True, 'duplicate': False, 'user_id': user_id,
                    'login': login, 'display_name': display_name, 'active': True,
                    'roles': ['teacher'], 'version': 0, 'class_ids': [],
                    'password_returned': False, 'balance_changed': False,
                    'history_changed': False, 'audited': True}
        if data.get('campus_id'):
            campus = self._set_teacher_campus(db, actor['org_id'], user_id, data['campus_id'])
            response.update(campus_id=campus['id'], campus_name=campus['name'])
        self._audit(db, actor, 'admin_teacher_account_created', user_id,
                    {'login': login, 'display_name': display_name, 'roles': ['teacher'],
                     'active': True, 'version': 0, 'reason': reason,
                     'campus_id': data.get('campus_id'), 'password_recorded': False,
                     'history_changed': False}, now)
        self._save_command(db, actor, reference, digest, response, now)
        return dict(response,**activation_receipt(db,actor['org_id'],user_id,now,code))

    def _lock_managed_account(self, db, actor, user_id, *, teacher_only=False):
        account = db.execute('''SELECT u.id,u.login,u.display_name,u.active,
                ARRAY(SELECT r.role FROM roles r WHERE r.org_id=u.org_id AND r.user_id=u.id) AS roles
            FROM users u
            WHERE u.org_id=%s AND u.id=%s FOR UPDATE OF u''',
            (actor['org_id'], user_id)).fetchone()
        if not account:
            raise Problem(404, 'teacher_account_missing', '未找到可管理的教师账号')
        staff = db.execute("SELECT role FROM organization_staff_access WHERE org_id=%s AND user_id=%s",
                           (actor['org_id'], user_id)).fetchone()
        role = staff['role'] if staff else None
        if role in {'owner', 'account_admin'} and actor.get('owner_manages_operations'):
            raise Problem(404, 'teacher_account_missing', '未找到可管理的账号')
        if role == 'owner' or (not actor.get('owner_manages_operations') and 'admin' in account['roles'] and
                (role is None or 'account_admin' not in actor['roles'])):
            raise Problem(404, 'teacher_account_missing', '未找到可管理的账号')
        if 'teacher' not in account['roles'] and (teacher_only or not self._can_manage_organization(actor)):
            raise Problem(404, 'teacher_account_missing', '未找到可管理的账号')
        if not self._can_edit_managed_account(actor, role):
            raise Problem(403, 'staff_account_protected', '此账号须由管理员管理')
        if self._owner_manages_org(actor) and role is None and not teacher_only:
            raise Problem(403, 'campus_admin_required', '普通教师账号由所属校区管理')
        if actor.get('campus_id') is not None and not db.execute(
                'SELECT 1 FROM teacher_campuses WHERE org_id=%s AND user_id=%s AND campus_id=%s',
                (actor['org_id'], user_id, actor['campus_id'])).fetchone():
            raise Problem(404, 'teacher_account_missing', '本校区找不到该教师')
        version = db.execute('SELECT version FROM user_versions WHERE org_id=%s AND user_id=%s',
                             (actor['org_id'], user_id)).fetchone()
        return dict(account, version=version['version'] if version else 0, staff_role=role)

    @staticmethod
    def _revoke_user_sessions(db, org_id, user_id, now):
        count = db.execute('''SELECT count(*) AS n FROM auth_sessions
            WHERE org_id=%s AND user_id=%s AND revoked_at IS NULL AND expires_at>%s''',
            (org_id, user_id, now)).fetchone()['n']
        db.execute('''UPDATE auth_sessions SET revoked_at=%s
            WHERE org_id=%s AND user_id=%s AND revoked_at IS NULL''',
            (now, org_id, user_id))
        return count

    def admin_update_account_profile(self, token, user_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_update_account_profile', dict(data, user_id=user_id))

        def run(db, actor):
            self._require_account_operations(actor, organization_wide=not actor.get('owner_manages_operations'))
            org_id = actor['org_id']
            login = identifier(data['login'])
            display_name, reason = data['display_name'].strip(), data['reason'].strip()
            if not display_name or not reason:
                raise Problem(422, 'invalid_account', '请填写姓名和操作原因')
            self._lock_command(db, actor, reference)
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('runtime-login:' + login,))
            account = self._lock_managed_account(db, actor, user_id)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if account['version'] != data['expected_version']:
                raise Problem(409, 'account_changed', '账号已被其他操作更新，请刷新后重新核对')
            login_changed = login != account['login']
            if login_changed and db.execute('SELECT 1 FROM users WHERE login=%s', (login,)).fetchone():
                raise Problem(409, 'login_exists', '这个登录账号已被使用')
            now, version = self.clock(), account['version'] + 1
            db.execute('UPDATE users SET login=%s,display_name=%s WHERE org_id=%s AND id=%s',
                       (login, display_name, org_id, user_id))
            db.execute('''INSERT INTO user_versions(org_id,user_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,user_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (org_id, user_id, version, now))
            revoked = self._revoke_user_sessions(db, org_id, user_id, now) if login_changed else 0
            response = {'accepted': True, 'duplicate': False, 'user_id': user_id,
                        'login': login, 'display_name': display_name, 'version': version,
                        'sessions_revoked': revoked, 'audited': True}
            self._audit(db, actor, 'admin_account_profile_changed', user_id,
                        {'previous_login': account['login'], 'login': login, 'display_name': display_name,
                         'version': version, 'sessions_revoked': revoked, 'reason': reason}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    @staticmethod
    def _account_plan_duties(db, org, user_id):
        return db.execute("""SELECT a.campus_id,c.name,a.kind FROM (
            SELECT campus_id,'周计划' AS kind FROM workbench_weekly_plan_leads WHERE org_id=%s AND user_id=%s
            UNION ALL SELECT campus_id,'校区月报与月计划' FROM workbench_campus_leads WHERE org_id=%s AND user_id=%s
            ) a JOIN campuses c ON c.id=a.campus_id AND c.org_id=%s ORDER BY c.name,a.kind""",
            (org,user_id,org,user_id,org)).fetchall()

    def account_handoff(self, token, user_id):
        def run(db,actor):
            self._require_account_operations(actor, organization_wide=not actor.get('owner_manages_operations'))
            user = self._lock_managed_account(db,actor,user_id)
            org,now,campus = actor['org_id'],self.clock(),actor.get('campus_id')
            classes = db.execute("""SELECT c.id,c.name,c.campus_id,
                (SELECT count(*) FROM lessons l JOIN effective_lesson_teachers lt
                    ON lt.org_id=l.org_id AND lt.lesson_id=l.id AND lt.user_id=t.user_id
                    WHERE l.org_id=c.org_id AND l.class_id=c.id AND l.state='scheduled' AND l.starts_at>%s) AS future,
                (SELECT count(*) FROM wechat_parent_applications p WHERE p.org_id=c.org_id AND p.class_id=c.id
                    AND p.status='pending' AND p.created_at>%s) AS bindings,
                EXISTS(SELECT 1 FROM class_schedule_templates st WHERE st.org_id=c.org_id AND st.class_id=c.id
                    AND t.user_id IN (st.teacher_id,st.co_teacher_id)) AS has_template
                FROM teacher_classes t JOIN classes c ON c.org_id=t.org_id AND c.id=t.class_id
                WHERE t.org_id=%s AND t.user_id=%s ORDER BY c.name,c.id""",
                (now,now-APPLICATION_LIFETIME,org,user_id)).fetchall()
            substitutes = db.execute("""SELECT l.campus_id,l.starts_at,c.name FROM lesson_substitutions s
                JOIN lessons l ON l.org_id=s.org_id AND l.id=s.lesson_id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                WHERE s.org_id=%s AND s.user_id=%s AND l.state='scheduled' AND l.ends_at>%s
                ORDER BY l.starts_at""",(org,user_id,now)).fetchall()
            handovers = db.execute("""SELECT h.campus_id,c.name,h.effective_at AS starts_at,'待接手班级' AS kind
                FROM class_handovers h JOIN classes c ON c.org_id=h.org_id AND c.id=h.class_id
                WHERE h.org_id=%s AND h.incoming_id=%s AND h.status='pending'
                UNION ALL SELECT l.campus_id,c.name,l.starts_at,'交接保留课次'
                FROM lesson_teachers t JOIN lessons l ON l.org_id=t.org_id AND l.id=t.lesson_id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                WHERE t.org_id=%s AND t.user_id=%s AND t.handover_retained AND l.state='scheduled'
                  AND l.ends_at>%s ORDER BY starts_at""",(org,user_id,org,user_id,now)).fetchall()
            duties = self._account_plan_duties(db,org,user_id)
            pending = db.execute("""SELECT count(*) AS total FROM (
                SELECT campus_id FROM student_class_requests WHERE org_id=%s AND requester_id=%s AND status='pending'
                UNION ALL SELECT campus_id FROM attendance_fix_requests WHERE org_id=%s AND requester_id=%s AND status='pending'
                UNION ALL SELECT campus_id FROM student_long_absences WHERE org_id=%s AND requester_id=%s AND status='pending'
                UNION ALL SELECT host_campus_id FROM cross_campus_lesson_requests
                    WHERE org_id=%s AND (requester_id=%s OR teacher_id=%s) AND status='pending'
                ) a WHERE %s::text IS NULL OR a.campus_id=%s""",
                (org,user_id,org,user_id,org,user_id,org,user_id,user_id,campus,campus)).fetchone()['total']
            def visible(rows):
                return [row for row in rows if not campus or row['campus_id']==campus]
            all_items = classes + substitutes + duties + handovers
            return dict(version=user['version'],classes=visible(classes),substitutes=visible(substitutes),
                        duties=visible(duties),handovers=visible(handovers),outside=len(all_items)-len(visible(all_items)),
                        pending=pending,blocked=bool(all_items),active=user['active'])
        return self.command(token,'user',run)

    def admin_set_account_status(self, token, user_id, data):
        payload = dict(data, user_id=user_id)
        reference = data['command_ref']
        digest = canonical_digest('admin_set_account_status', payload)
        def run(db, actor):
            self._require_account_operations(actor, organization_wide=not actor.get('owner_manages_operations'))
            if self._can_manage_organization(actor):
                self._lock_account_administration(db, actor)
            self._lock_command(db, actor, reference)
            account = self._lock_managed_account(db, actor, user_id)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if account['version'] != data['expected_version']:
                raise Problem(409, 'account_changed', '账号已被其他操作更新，请刷新后重新核对')
            if account['active'] == data['active']:
                raise Problem(409, 'account_state_unchanged', '账号已经处于该状态')
            if not data['active'] and account['staff_role'] == 'account_admin':
                self._require_other_administrator(db, actor['org_id'], user_id)
            if not data['active'] and db.execute('''SELECT 1 FROM teacher_classes
                WHERE org_id=%s AND user_id=%s LIMIT 1''', (actor['org_id'], user_id)).fetchone():
                raise Problem(409, 'teaching_handoff_required', '该教师仍有任课班级，请先完成任课交接')
            now = self.clock()
            if not data['active'] and db.execute("""SELECT 1 FROM class_handovers
                    WHERE org_id=%s AND incoming_id=%s AND status='pending'
                    UNION ALL SELECT 1 FROM lesson_teachers t JOIN lessons l ON l.org_id=t.org_id AND l.id=t.lesson_id
                    WHERE t.org_id=%s AND t.user_id=%s AND t.handover_retained AND l.state='scheduled' AND l.ends_at>%s""",
                    (actor['org_id'],user_id,actor['org_id'],user_id,now)).fetchone():
                raise Problem(409,'teaching_handoff_required','该教师仍有待接手班级或交接保留课次，请先核对')
            if not data['active'] and db.execute('''SELECT 1 FROM lesson_substitutions s JOIN lessons l
                ON l.org_id=s.org_id AND l.id=s.lesson_id
                WHERE s.org_id=%s AND s.user_id=%s AND l.state='scheduled' AND l.ends_at>%s LIMIT 1''',
                (actor['org_id'], user_id, now)).fetchone():
                raise Problem(409, 'teaching_handoff_required', '该教师仍有待完成的代课，请先调整代课安排')
            if not data['active'] and self._account_plan_duties(db,actor['org_id'],user_id):
                raise Problem(409,'plan_handoff_required','请先移交校区周计划或月度填报责任')
            db.execute('UPDATE users SET active=%s WHERE org_id=%s AND id=%s',
                       (data['active'], actor['org_id'], user_id))
            version = account['version'] + 1
            db.execute('''INSERT INTO user_versions(org_id,user_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,user_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], user_id, version, now))
            revoked = self._revoke_user_sessions(db, actor['org_id'], user_id, now)
            response = {'accepted': True, 'duplicate': False, 'user_id': user_id,
                        'login': account['login'], 'display_name': account['display_name'],
                        'active': data['active'], 'previous_version': account['version'],
                        'version': version, 'sessions_revoked': revoked,
                        'assignments_changed': False, 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_teacher_account_status_changed', user_id,
                        {'active': data['active'], 'previous_version': account['version'],
                         'version': version, 'sessions_revoked': revoked,
                         'reason': data['reason'], 'assignments_changed': False,
                         'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_reset_account_password(self, token, user_id, data):
        operator_password = data.get('operator_password')
        payload = {k:data[k] for k in ('command_ref','expected_version','reason')}
        payload.update(user_id=user_id,password=None)
        reference = data['command_ref']
        action = 'admin_reset_account_password'
        legacy_digest = canonical_digest(action, payload)
        def run(db, actor):
            self._require_account_operations(actor, organization_wide=not actor.get('owner_manages_operations'))
            if data.get('password') is not None:
                raise Problem(422,'activation_required','请使用一次性激活码，不可代设密码')
            _lock_staff_roles(db,actor['org_id'])
            actor = self.authenticate(db,token,'user')
            self._require_account_operations(actor, organization_wide=not actor.get('owner_manages_operations'))
            digest = account_password_command_digest(action, payload, actor)
            self._lock_command(db, actor, reference)
            account = self._lock_managed_account(db, actor, user_id)
            if user_id==actor['id']:
                raise Problem(403,'self_reset','请在个人资料中修改自己的密码')
            error = self._confirm_password(db,actor,operator_password)
            if error:
                return error
            if is_blocked_password(operator_password):
                raise Problem(403,'operator_upgrade_required','请先在个人资料中修改自己的常用密码')
            prior = self._prior(db, actor, reference, digest, legacy_digest=legacy_digest)
            if prior:
                return prior
            if account['version'] != data['expected_version']:
                raise Problem(409, 'account_changed', '账号已被其他操作更新，请刷新后重新核对')
            if account['staff_role']=='account_admin':
                self._require_other_administrator(db,actor['org_id'],user_id)
            hashed,code = account_secret(None)
            now = self.clock()
            db.execute('''INSERT INTO user_credentials(org_id,user_id,password_hash,changed_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,user_id) DO UPDATE
                SET password_hash=EXCLUDED.password_hash,changed_at=EXCLUDED.changed_at''',
                (actor['org_id'], user_id, hashed, now))
            db.execute('UPDATE users SET password_reset_required=FALSE,legacy_password=FALSE,activation_expires_at=NULL WHERE org_id=%s AND id=%s',
                       (actor['org_id'], user_id))
            version = account['version'] + 1
            db.execute('''INSERT INTO user_versions(org_id,user_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,user_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], user_id, version, now))
            revoked = self._revoke_user_sessions(db, actor['org_id'], user_id, now)
            response = {'accepted': True, 'duplicate': False, 'user_id': user_id,
                        'login': account['login'], 'display_name': account['display_name'],
                        'active': account['active'], 'previous_version': account['version'],
                        'version': version, 'password_changed': True,
                        'password_returned': False, 'sessions_revoked': revoked,
                        'balance_changed': False, 'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_teacher_password_reset', user_id,
                        {'previous_version': account['version'], 'version': version,
                         'password_changed': True, 'password_recorded': False,
                         'sessions_revoked': revoked, 'reason': data['reason'],
                         'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return dict(response,**activation_receipt(db,actor['org_id'],user_id,now,code))
        result = self.command(token,'user',run)
        if isinstance(result,Problem):
            raise result
        return result

    def admin_teachers(self, token, campus_id=None):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            if campus_id:
                self._require_campus_match(actor, campus_id)
                rows = db.execute('''SELECT u.id,u.display_name,u.login,%s::text AS campus_id,
                        COALESCE(array_agg(DISTINCT tc.class_id)
                            FILTER (WHERE tc.class_id IS NOT NULL AND cl.campus_id=%s), '{}') AS class_ids
                    FROM users u JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
                      AND r.role='teacher'
                    LEFT JOIN teacher_classes tc ON tc.org_id=u.org_id AND tc.user_id=u.id
                    LEFT JOIN classes cl ON cl.org_id=tc.org_id AND cl.id=tc.class_id
                    WHERE u.org_id=%s AND u.active=TRUE AND (
                      EXISTS (SELECT 1 FROM teacher_campuses cp
                        WHERE cp.org_id=u.org_id AND cp.user_id=u.id AND cp.campus_id=%s)
                      OR EXISTS (SELECT 1 FROM teacher_classes tc2 JOIN classes c2
                        ON c2.org_id=tc2.org_id AND c2.id=tc2.class_id
                        WHERE tc2.org_id=u.org_id AND tc2.user_id=u.id
                          AND c2.campus_id=%s AND c2.archived_at IS NULL))
                    GROUP BY u.id ORDER BY u.display_name,u.id''',
                    (campus_id, campus_id, actor['org_id'], campus_id, campus_id)).fetchall()
                return {'items': [dict(row) for row in rows]}
            rows = db.execute('''SELECT u.id,u.display_name,u.login,cp.campus_id,
                    array_agg(tc.class_id ORDER BY tc.class_id)
                        FILTER (WHERE tc.class_id IS NOT NULL AND (%s::text IS NULL OR cl.campus_id=%s)) AS class_ids
                FROM users u JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
                LEFT JOIN teacher_classes tc ON tc.org_id=u.org_id AND tc.user_id=u.id
                LEFT JOIN classes cl ON cl.org_id=tc.org_id AND cl.id=tc.class_id
                LEFT JOIN teacher_campuses cp ON cp.org_id=u.org_id AND cp.user_id=u.id
                WHERE u.org_id=%s AND u.active=TRUE AND r.role='teacher'
                  AND (%s::text IS NULL OR cp.campus_id=%s)
                GROUP BY u.id,cp.campus_id ORDER BY u.display_name,u.id''', (actor.get('campus_id'), actor.get('campus_id'), actor['org_id'],
                 actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def _handover_plan(self, db, org, class_id, campus, outgoing, incoming, effective, now):
        cls = db.execute("""SELECT name,COALESCE(v.version,0) AS version FROM classes c
            LEFT JOIN class_versions v ON v.org_id=c.org_id AND v.class_id=c.id
            WHERE c.org_id=%s AND c.id=%s AND c.campus_id=%s AND c.archived_at IS NULL FOR UPDATE OF c""",
            (org,class_id,campus)).fetchone()
        if not cls:
            raise Problem(409,'handover_class','班级已归档或校区已变化')
        current = db.execute("""SELECT t.user_id,u.display_name FROM teacher_classes t
            JOIN users u ON u.org_id=t.org_id AND u.id=t.user_id
            WHERE t.org_id=%s AND t.class_id=%s ORDER BY t.user_id""",(org,class_id)).fetchall()
        names = {r['user_id']:r['display_name'] for r in current}
        if outgoing not in names or incoming in names:
            raise Problem(409,'handover_teacher','请核对当前任课，接手人不能是本班现任老师')
        teacher = db.execute("""SELECT u.display_name FROM users u
            JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
            JOIN teacher_campuses tc ON tc.org_id=u.org_id AND tc.user_id=u.id
            WHERE u.org_id=%s AND u.id=%s AND tc.campus_id=%s AND u.active FOR UPDATE OF u""",
            (org,incoming,campus)).fetchone()
        if not teacher:
            raise Problem(409,'handover_incoming','接手人须为本校区在用教师')
        templates = db.execute("""SELECT id,teacher_id,co_teacher_id,weekday,start_time,end_time,
                interval_weeks,anchor_date,effective_date,end_day_offset
            FROM class_schedule_templates WHERE org_id=%s AND class_id=%s
              AND (teacher_id=%s OR co_teacher_id=%s) ORDER BY id FOR UPDATE""",
            (org,class_id,outgoing,outgoing)).fetchall()
        rows = db.execute("""SELECT l.id,l.starts_at,l.ends_at,lt.is_co_teacher,
                COALESCE(v.version,0) AS version,
                (SELECT count(*) FROM lesson_students roster WHERE roster.org_id=l.org_id
                    AND roster.lesson_id=l.id AND roster.expected) AS expected_count,
                EXISTS(SELECT 1 FROM attendance_records a WHERE a.org_id=l.org_id AND a.lesson_id=l.id
                    AND (a.status<>'missing' OR a.revision<>0 OR a.last_event_id IS NOT NULL)) AS processed,
                EXISTS(SELECT 1 FROM lesson_substitutions s WHERE s.org_id=l.org_id AND s.lesson_id=l.id) AS substitute,
                EXISTS(SELECT 1 FROM cross_campus_lesson_requests p WHERE p.org_id=l.org_id
                    AND p.lesson_id=l.id AND p.status='pending') AS pending,
                EXISTS(SELECT 1 FROM lesson_teacher_fee_overrides f WHERE f.org_id=l.org_id
                    AND f.lesson_id=l.id AND f.user_id IN (%s,%s)) AS special,
                EXISTS(SELECT 1 FROM lesson_flexible_checkins f WHERE f.org_id=l.org_id AND f.lesson_id=l.id) AS flexible,
                EXISTS(SELECT 1 FROM lesson_teachers t WHERE t.org_id=l.org_id AND t.lesson_id=l.id
                    AND t.user_id=%s) AS already_teaching
            FROM lessons l JOIN lesson_teachers lt ON lt.org_id=l.org_id AND lt.lesson_id=l.id
            LEFT JOIN lesson_versions v ON v.org_id=l.org_id AND v.lesson_id=l.id
            WHERE l.org_id=%s AND l.class_id=%s AND lt.user_id=%s AND l.state='scheduled'
              AND l.ends_at>%s ORDER BY l.starts_at,l.id FOR UPDATE OF l""",
            (outgoing,incoming,incoming,org,class_id,outgoing,now)).fetchall()
        changed, blocked = [], False
        for row in rows:
            if row['starts_at']<=now:
                reason='已开始'
            elif row['starts_at']<effective:
                reason='生效日前'
            elif row['processed']:
                reason='已有考勤处理'
            elif row['pending']:
                reason='跨校代课待确认'
            elif row['substitute']:
                reason='已有代课'
            elif row['special']:
                reason='已有单节特殊费率'
            elif row['already_teaching']:
                reason='接手人已在本节任课'
            else:
                reason=None
                if not row['flexible']:
                    try:
                        self._require_teacher_availability(db,org,[incoming],row['starts_at'],row['ends_at'],row['id'])
                    except Problem as error:
                        if error.code!='teacher_time_conflict':
                            raise
                        reason='接手人撞课'
                        blocked=True
                if not reason:
                    changed.append(row['id'])
            row['retain_reason']=reason
        return dict(class_name=cls['name'],version=cls['version'],outgoing=names[outgoing],
                    incoming=teacher['display_name'],templates=templates,items=rows,changed=changed,blocked=blocked)

    def _apply_handover(self, db, job, plan, now):
        org,key,old,new = job['org_id'],job['class_id'],job['outgoing_id'],job['incoming_id']
        if plan['blocked']:
            raise Problem(409,'handover_conflict','接手人有课次冲突，请重新预览')
        db.execute('INSERT INTO teacher_classes(org_id,user_id,class_id) VALUES(%s,%s,%s)',(org,new,key))
        db.execute("""UPDATE class_schedule_templates SET
            teacher_id=CASE WHEN teacher_id=%s THEN %s ELSE teacher_id END,
            co_teacher_id=CASE WHEN co_teacher_id=%s THEN %s ELSE co_teacher_id END
            WHERE org_id=%s AND class_id=%s AND (teacher_id=%s OR co_teacher_id=%s)""",
            (old,new,old,new,org,key,old,old))
        for row in plan['items']:
            if row['retain_reason']:
                # The outgoing teacher keeps only this lesson, never the new class roster.
                db.execute("""UPDATE lesson_teachers SET handover_retained=TRUE
                    WHERE org_id=%s AND lesson_id=%s AND user_id=%s""",(org,row['id'],old))
                continue
            db.execute("""UPDATE lesson_teachers SET user_id=%s,teacher_name=%s,handover_retained=FALSE
                WHERE org_id=%s AND lesson_id=%s AND user_id=%s""",(new,plan['incoming'],org,row['id'],old))
            db.execute("""INSERT INTO lesson_versions VALUES(%s,%s,1,%s) ON CONFLICT(org_id,lesson_id)
                DO UPDATE SET version=lesson_versions.version+1,updated_at=EXCLUDED.updated_at""",(org,row['id'],now))
        db.execute('DELETE FROM teacher_classes WHERE org_id=%s AND user_id=%s AND class_id=%s',(org,old,key))
        db.execute("""INSERT INTO class_versions VALUES(%s,%s,1,%s) ON CONFLICT(org_id,class_id)
            DO UPDATE SET version=class_versions.version+1,updated_at=EXCLUDED.updated_at""",(org,key,now))
        db.execute("UPDATE class_handovers SET status='applied' WHERE id=%s",(job['id'],))
        self._audit(db,dict(org_id=org,id=job['created_by'],kind='user'),'class_handover_applied',key,
                    dict(handover_id=job['id'],outgoing_id=old,incoming_id=new,changed=plan['changed'],
                         retained={r['id']:r['retain_reason'] for r in plan['items'] if r['retain_reason']}),now)

    def _apply_due_handovers(self,db,org,now):
        # The caller holds the school schedule lock. Re-read exceptions at activation.
        jobs=db.execute("""SELECT * FROM class_handovers WHERE org_id=%s AND status='pending'
            AND effective_at<=%s ORDER BY effective_at,id FOR UPDATE""",(org,now)).fetchall()
        for job in jobs:
            try:
                with db.transaction():
                    plan=self._handover_plan(db,org,job['class_id'],job['campus_id'],job['outgoing_id'],
                                             job['incoming_id'],job['effective_at'],now)
                    self._apply_handover(db,job,plan,now)
            except Problem as error:
                db.execute("UPDATE class_handovers SET status='blocked',blocked_reason=%s WHERE id=%s",
                           (error.message,job['id']))
                self._audit(db,dict(org_id=org,id=None,kind='system'),'class_handover_blocked',job['class_id'],
                            dict(handover_id=job['id'],code=error.code),now)

    def class_handover(self,token,class_id,data,action):
        def run(db,actor):
            self._require_campus_operations(actor)
            org=actor['org_id']
            self._scope_record(db,actor,'classes',class_id)
            if action!='preview':
                if not data['reason'].strip():
                    raise Problem(422,'handover_reason','请填写交接或撤销原因')
                ref=data['command_ref']
                self._lock_command(db,actor,ref)
                digest=canonical_digest('handover_'+action,dict(data,class_id=class_id))
                prior=self._prior(db,actor,ref,digest)
                if prior:
                    return prior
            self._lock_lesson_schedule(db,org)
            now=self.clock()
            cls=db.execute('SELECT campus_id FROM classes WHERE org_id=%s AND id=%s FOR UPDATE',
                           (org,class_id)).fetchone()
            if not cls or not cls['campus_id']:
                raise Problem(409,'handover_campus','请先核对班级校区')
            campus=cls['campus_id']
            self._require_campus_match(actor,campus)
            job=db.execute("""SELECT * FROM class_handovers WHERE org_id=%s AND class_id=%s
                AND status IN ('pending','blocked') FOR UPDATE""",(org,class_id)).fetchone()
            if action=='cancel':
                if not job or job['id']!=data['handover_id']:
                    raise Problem(409,'handover_changed','交接状态已变化，请刷新列表')
                db.execute("UPDATE class_handovers SET status='cancelled' WHERE id=%s",(job['id'],))
                result=dict(duplicate=False,status='cancelled',handover_id=job['id'])
            else:
                if job:
                    raise Problem(409,'handover_pending','本班已有交接计划，请刷新后核对')
                try:
                    day=date.fromisoformat(data['effective_date'])
                    if day.isoformat()!=data['effective_date'] or day<datetime.fromtimestamp(now,CHINA_TZ).date():
                        raise ValueError()
                except (ValueError,TypeError):
                    raise Problem(422,'handover_date','生效日期须为今天或以后') from None
                effective=int(datetime.combine(day,datetime.min.time(),CHINA_TZ).timestamp())
                old,new=data['outgoing_id'],data['incoming_id']
                plan=self._handover_plan(db,org,class_id,campus,old,new,effective,now)
                if plan['version']!=data['expected_version']:
                    raise Problem(409,'class_changed','班级已更新，请刷新列表')
                key=canonical_digest('handover_preview',[org,campus,class_id,old,new,effective,plan])
                if action=='preview':
                    return dict(plan,preview_key=key)
                if key!=data['preview_key'] or plan['blocked']:
                    raise Problem(409,'handover_changed','课表或例外课次已变化，请重新预览并核对冲突')
                job=db.execute("""INSERT INTO class_handovers(id,org_id,campus_id,class_id,outgoing_id,incoming_id,
                    effective_at,created_by,created_at,reason,status) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'pending')
                    RETURNING *""",(uid(),org,campus,class_id,old,new,effective,actor['id'],now,data['reason'])).fetchone()
                if effective<=now:
                    self._apply_handover(db,job,plan,now)
                result=dict(duplicate=False,status='applied' if effective<=now else 'pending',handover_id=job['id'],
                            effective_at=effective,changed=plan['changed'])
            self._audit(db,actor,'class_handover_'+action,class_id,dict(result,reason=data['reason']),now)
            self._save_command(db,actor,ref,digest,result,now)
            return result
        return self.command(token,'user',run)

    def admin_set_class_teacher(self, token, class_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_set_class_teacher', {'class_id': class_id, **data})
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_record(db, actor, 'classes', class_id)
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            class_row = db.execute('SELECT id,name,joint_teaching FROM classes WHERE org_id=%s AND id=%s FOR UPDATE',
                                   (actor['org_id'], class_id)).fetchone()
            if not class_row:
                raise Problem(404, 'class_missing', '未找到班级')
            teacher_ids = sorted(set(data['teacher_ids']))
            self._scope_teachers(db, actor, teacher_ids)
            if len(teacher_ids) != len(data['teacher_ids']):
                raise Problem(422, 'invalid_teachers', '教师不能重复')
            teachers = []
            if teacher_ids:
                teachers = db.execute('''SELECT u.id,u.display_name FROM users u
                    JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
                    WHERE u.org_id=%s AND u.id=ANY(%s) AND u.active=TRUE AND r.role='teacher'
                    ORDER BY u.id FOR UPDATE OF u''',
                    (actor['org_id'], teacher_ids)).fetchall()
                if len(teachers) != len(teacher_ids):
                    raise Problem(409, 'teacher_scope', '教师不存在、已停用或没有教师角色')
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if db.execute("""SELECT 1 FROM class_handovers WHERE org_id=%s AND class_id=%s
                    AND status IN ('pending','blocked')""",(actor['org_id'],class_id)).fetchone():
                raise Problem(409,'handover_pending','请先核对或撤销本班的交接计划')
            scheduled = db.execute('''SELECT u.display_name
                FROM class_schedule_templates st
                JOIN users u ON u.org_id=st.org_id AND u.id IN (st.teacher_id,st.co_teacher_id)
                WHERE st.org_id=%s AND st.class_id=%s AND NOT (u.id=ANY(%s))
                ORDER BY u.id,st.id FOR UPDATE OF st''', (actor['org_id'], class_id, teacher_ids)).fetchall()
            if scheduled:
                names = list(dict.fromkeys(row['display_name'] for row in scheduled))
                raise Problem(409, 'schedule_teacher_conflict',
                              '排课模板仍引用教师：' + '、'.join(names) + '；请先调整模板')
            if class_row['joint_teaching'] and len(teacher_ids) != 2:
                raise Problem(422, 'invalid_schedule_teachers', '共同授课班级须设置两名任课教师')
            version_row = db.execute('''SELECT version FROM class_versions
                WHERE org_id=%s AND class_id=%s FOR UPDATE''', (actor['org_id'], class_id)).fetchone()
            current_version = version_row['version'] if version_row else 0
            if current_version != data['expected_version']:
                raise Problem(409, 'class_changed', '班级任课已被其他操作更新，请刷新后重新核对')
            previous = db.execute('''SELECT user_id FROM teacher_classes
                WHERE org_id=%s AND class_id=%s ORDER BY user_id''',
                (actor['org_id'], class_id)).fetchall()
            now = self.clock()
            future = db.execute('''SELECT id,schedule_id,starts_at,ends_at FROM lessons WHERE org_id=%s AND class_id=%s
                AND state='scheduled' AND starts_at>%s ORDER BY starts_at,id FOR UPDATE''',
                (actor['org_id'], class_id, now)).fetchall()
            updated, retained, exceptions = [], [], []
            teacher_by_id = {row['id']: row for row in teachers}
            for lesson in future:
                if db.execute("""SELECT 1 FROM lesson_teachers WHERE org_id=%s AND lesson_id=%s
                        AND handover_retained""", (actor['org_id'],lesson['id'])).fetchone():
                    exceptions.append(lesson['id'])
                    continue
                processed = db.execute('''SELECT 1 FROM attendance_records
                    WHERE org_id=%s AND lesson_id=%s AND
                      (status<>'missing' OR revision<>0 OR last_event_id IS NOT NULL) LIMIT 1''',
                    (actor['org_id'], lesson['id'])).fetchone()
                if processed:
                    retained.append(lesson['id'])
                    continue
                # Keep both original slots intact for single-lesson exceptions and pending approvals.
                if db.execute('''SELECT 1 FROM lesson_substitutions WHERE org_id=%s AND lesson_id=%s
                        UNION ALL SELECT 1 FROM cross_campus_lesson_requests
                        WHERE org_id=%s AND lesson_id=%s AND status='pending' ''',
                        (actor['org_id'], lesson['id'], actor['org_id'], lesson['id'])).fetchone():
                    if db.execute('''SELECT 1 FROM lesson_teachers
                            WHERE org_id=%s AND lesson_id=%s AND NOT (user_id=ANY(%s))''',
                            (actor['org_id'], lesson['id'], teacher_ids)).fetchone():
                        day = datetime.fromtimestamp(lesson['starts_at'], CHINA_TZ).strftime('%m月%d日 %H:%M')
                        raise Problem(409, 'handover_substitute_conflict',
                                      day+' 有代课安排或待确认申请，请保留原教师或先处理这节代课')
                    exceptions.append(lesson['id'])
                    continue
                assigned, co_teacher = None, None
                if lesson['schedule_id']:
                    scheduled_teacher = db.execute('''SELECT teacher_id,co_teacher_id FROM class_schedule_templates
                        WHERE org_id=%s AND id=%s''',
                        (actor['org_id'], lesson['schedule_id'])).fetchone()
                    if scheduled_teacher:
                        assigned = teacher_by_id.get(scheduled_teacher['teacher_id'])
                        co_teacher = teacher_by_id.get(scheduled_teacher['co_teacher_id'])
                elif teachers:
                    assigned = teachers[0]
                    if class_row['joint_teaching']:
                        co_teacher = teachers[1]
                if assigned:
                    assigned_ids = [assigned['id'], co_teacher['id']] if co_teacher else [assigned['id']]
                    self._require_teacher_availability(db, actor['org_id'], assigned_ids,
                                                       lesson['starts_at'], lesson['ends_at'], lesson['id'],
                                                       substitutes_only=not co_teacher)
                previous_slots = db.execute('''SELECT user_id FROM lesson_teachers
                    WHERE org_id=%s AND lesson_id=%s ORDER BY is_co_teacher,user_id''',
                    (actor['org_id'], lesson['id'])).fetchall()
                new_slots = [teacher['id'] for teacher in (assigned, co_teacher) if teacher]
                if [r['user_id'] for r in previous_slots] != new_slots:
                    db.execute('''INSERT INTO lesson_versions VALUES(%s,%s,1,%s)
                        ON CONFLICT(org_id,lesson_id) DO UPDATE
                        SET version=lesson_versions.version+1,updated_at=EXCLUDED.updated_at''',
                        (actor['org_id'], lesson['id'], now))
                db.execute('DELETE FROM lesson_teachers WHERE org_id=%s AND lesson_id=%s',
                           (actor['org_id'], lesson['id']))
                self._insert_lesson_teachers(db, actor['org_id'], lesson['id'], assigned, co_teacher)
                updated.append(lesson['id'])
            db.execute('DELETE FROM teacher_classes WHERE org_id=%s AND class_id=%s',
                       (actor['org_id'], class_id))
            for teacher in teachers:
                db.execute('INSERT INTO teacher_classes VALUES(%s,%s,%s)',
                           (actor['org_id'], teacher['id'], class_id))
            version = current_version + 1
            db.execute('''INSERT INTO class_versions(org_id,class_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,class_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], class_id, version, now))
            response = {'accepted': True, 'duplicate': False, 'class_id': class_id,
                        'class_name': class_row['name'],
                        'previous_teacher_ids': [row['user_id'] for row in previous],
                        'teacher_ids': teacher_ids,
                        'teacher_names': [row['display_name'] for row in teachers],
                        'teacher_id': teacher_ids[0] if teacher_ids else None,
                        'previous_version': current_version, 'version': version,
                        'future_lessons_updated': len(updated), 'updated_future_lesson_ids': updated,
                        'processed_future_lessons_retained': len(retained),
                        'retained_substitution_lesson_ids': exceptions,
                        'retained_processed_lesson_ids': retained,
                        'balance_changed': False, 'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_class_teacher_changed', class_id,
                        {'previous_teacher_ids': [row['user_id'] for row in previous],
                         'teacher_ids': teacher_ids, 'previous_version': current_version, 'version': version,
                         'reason': data['reason'], 'updated_future_lesson_ids': updated,
                         'retained_processed_lesson_ids': retained,
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    @staticmethod
    def _schedule_values(data):
        for key in ('weekday', 'interval_weeks', 'duration_minutes', 'end_day_offset'):
            if type(data[key]) is not int:
                raise Problem(422, 'invalid_schedule', '排课星期、周期间隔和时长必须是整数')
        if not 1 <= data['weekday'] <= 7 or data['interval_weeks'] not in (1, 2):
            raise Problem(422, 'invalid_schedule', '星期须为 1 至 7，周期间隔仅支持每周或隔周')
        if data['end_day_offset'] not in (0, 1):
            raise Problem(422, 'invalid_schedule', '结束日期仅支持当天或次日')
        try:
            anchor = datetime.strptime(data['anchor_date'], '%Y-%m-%d').date()
            effective = datetime.strptime(data['effective_date'], '%Y-%m-%d').date()
            if anchor.isoformat() != data['anchor_date'] or effective.isoformat() != data['effective_date']:
                raise ValueError()
        except (TypeError, ValueError):
            raise Problem(422, 'invalid_schedule_date', '锚点日期和生效日期格式应为 YYYY-MM-DD') from None
        try:
            start = datetime.strptime(data['start_time'], '%H:%M')
            end = datetime.strptime(data['end_time'], '%H:%M')
            if start.strftime('%H:%M') != data['start_time'] or end.strftime('%H:%M') != data['end_time']:
                raise ValueError()
        except (TypeError, ValueError):
            raise Problem(422, 'invalid_schedule_time', '开始和结束时间格式应为 HH:MM') from None
        start_minutes = start.hour * 60 + start.minute
        end_minutes = end.hour * 60 + end.minute + data['end_day_offset'] * 1440
        duration = end_minutes - start_minutes
        if not 1 <= duration <= 720 or duration != data['duration_minutes']:
            raise Problem(422, 'schedule_duration_mismatch', '结束时间与开始时间的时长不符，且须在 1 至 720 分钟内')
        if anchor.isoweekday() != data['weekday']:
            raise Problem(422, 'schedule_anchor_weekday', '锚点日期的星期必须与排课星期一致')
        if not data['reason'].strip():
            raise Problem(422, 'invalid_schedule_reason', '请填写排课操作原因')
        return {'weekday': data['weekday'], 'interval_weeks': data['interval_weeks'],
                'anchor_date': data['anchor_date'], 'start_time': data['start_time'],
                'end_time': data['end_time'], 'duration_minutes': duration,
                'end_day_offset': data['end_day_offset'], 'effective_date': data['effective_date']}

    @staticmethod
    def _schedule_class(db, actor, class_id, require_active_course=False):
        class_row = db.execute('''SELECT c.id,c.name,c.campus_id,co.name AS course_name,co.active AS course_active
            FROM classes c JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
            WHERE c.org_id=%s AND c.id=%s FOR UPDATE OF c''', (actor['org_id'], class_id)).fetchone()
        if not class_row:
            raise Problem(404, 'class_missing', '未找到排课班级')
        if require_active_course and not class_row['course_active']:
            raise Problem(409, 'course_inactive', '课程已停用，不能新增排课模板')
        RuntimeStore._require_campus_match(actor, class_row['campus_id'])
        return class_row

    @staticmethod
    def _schedule_teacher(db, actor, class_id, teacher_id):
        RuntimeStore._scope_teachers(db, actor, [teacher_id])
        teacher = db.execute('''SELECT u.id,u.display_name FROM users u
            JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
            JOIN teacher_classes tc ON tc.org_id=u.org_id AND tc.user_id=u.id
            WHERE u.org_id=%s AND u.id=%s AND tc.class_id=%s
              AND u.active=TRUE AND r.role='teacher' FOR UPDATE OF u''',
            (actor['org_id'], teacher_id, class_id)).fetchone()
        if not teacher:
            raise Problem(409, 'teacher_scope', '排课教师必须在职且已授权给该班级')
        return teacher

    def _class_co_teacher(self, db, actor, class_id, teacher_id):
        rows = db.execute('''SELECT t.user_id FROM classes c LEFT JOIN teacher_classes t
            ON t.org_id=c.org_id AND t.class_id=c.id AND t.user_id<>%s
            WHERE c.org_id=%s AND c.id=%s AND c.joint_teaching''',
            (teacher_id, actor['org_id'], class_id)).fetchall()
        if not rows:
            return None
        if len(rows) != 1 or rows[0]['user_id'] is None:
            raise Problem(409, 'invalid_schedule_teachers', '请先为共同授课班级核对两位任课教师')
        return self._schedule_teacher(db, actor, class_id, rows[0]['user_id'])

    @staticmethod
    def _schedule_duplicate(db, org_id, class_id, values, exclude_id=None):
        row = db.execute('''SELECT id FROM class_schedule_templates
            WHERE org_id=%s AND class_id=%s AND weekday=%s AND interval_weeks=%s
              AND anchor_date=%s AND start_time=%s AND end_time=%s AND end_day_offset=%s
              AND effective_date=%s AND (%s::text IS NULL OR id<>%s)''',
            (org_id, class_id, values['weekday'], values['interval_weeks'], values['anchor_date'],
             values['start_time'], values['end_time'], values['end_day_offset'],
             values['effective_date'], exclude_id, exclude_id)).fetchone()
        if row:
            raise Problem(409, 'schedule_conflict', '该班级已有相同的每周排课模板')

    def admin_schedule_templates(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            rows = db.execute('''SELECT st.id,st.class_id,st.weekday,st.interval_weeks,st.anchor_date,
                    st.start_time,st.end_time,st.duration_minutes,st.end_day_offset,st.effective_date,
                    st.teacher_id,st.co_teacher_id,(st.automatic_charge_units IS NOT NULL) AS automatic,
                    c.name AS class_name,co.name AS course_name,co.active AS course_active,
                    u.display_name AS teacher_name,partner.display_name AS co_teacher_name,
                    (SELECT count(*) FROM lessons l WHERE l.org_id=st.org_id AND l.schedule_id=st.id) AS linked_lesson_count
                FROM class_schedule_templates st
                JOIN classes c ON c.org_id=st.org_id AND c.id=st.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                JOIN users u ON u.org_id=st.org_id AND u.id=st.teacher_id
                LEFT JOIN users partner ON partner.org_id=st.org_id AND partner.id=st.co_teacher_id
                WHERE st.org_id=%s AND (%s::text IS NULL OR c.campus_id=%s)
                ORDER BY c.name,st.weekday,st.start_time,st.anchor_date,st.id''', (actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'items': [dict(row) for row in rows], 'timezone': 'Asia/Shanghai'}
        return self.command(token, 'user', run)

    def admin_create_schedule_template(self, token, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_create_schedule_template', data)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            values = self._schedule_values(data)
            class_row = self._schedule_class(db, actor, data['class_id'], True)
            teacher = self._schedule_teacher(db, actor, data['class_id'], data['teacher_id'])
            co_teacher = self._class_co_teacher(db, actor, data['class_id'], teacher['id'])
            self._schedule_duplicate(db, actor['org_id'], data['class_id'], values)
            schedule_id, now = uid(), self.clock()
            db.execute('''INSERT INTO class_schedule_templates
                (id,org_id,class_id,weekday,interval_weeks,anchor_date,start_time,end_time,
                 duration_minutes,end_day_offset,effective_date,teacher_id,co_teacher_id)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (schedule_id, actor['org_id'], data['class_id'], values['weekday'],
                 values['interval_weeks'], values['anchor_date'], values['start_time'],
                 values['end_time'], values['duration_minutes'], values['end_day_offset'],
                 values['effective_date'], teacher['id'], co_teacher['id'] if co_teacher else None))
            response = {'accepted': True, 'duplicate': False, 'schedule_id': schedule_id,
                        'class_id': class_row['id'], 'class_name': class_row['name'],
                        'course_name': class_row['course_name'], 'teacher_id': teacher['id'],
                        'teacher_name': teacher['display_name'], **values, 'linked_lesson_count': 0,
                        'existing_lessons_changed': False, 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_schedule_template_created', schedule_id,
                        {'class_id': class_row['id'], 'teacher_id': teacher['id'], **values,
                         'reason': data['reason'], 'existing_lessons_changed': False,
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_update_schedule_template(self, token, schedule_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_update_schedule_template', {'schedule_id': schedule_id, **data})
        def run(db, actor):
            self._require_campus_operations(actor)
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            existing = db.execute('''SELECT class_id FROM class_schedule_templates
                WHERE org_id=%s AND id=%s''', (actor['org_id'], schedule_id)).fetchone()
            if not existing:
                raise Problem(404, 'schedule_missing', '未找到排课模板')
            values = self._schedule_values(data)
            # Class identity is immutable so existing lesson.schedule_id links stay meaningful.
            class_row = self._schedule_class(db, actor, existing['class_id'])
            teacher = self._schedule_teacher(db, actor, existing['class_id'], data['teacher_id'])
            current = db.execute('''SELECT * FROM class_schedule_templates
                WHERE org_id=%s AND id=%s FOR UPDATE''', (actor['org_id'], schedule_id)).fetchone()
            if not current:
                raise Problem(404, 'schedule_missing', '未找到排课模板')
            if teacher['id'] == current['co_teacher_id']:
                raise Problem(422, 'invalid_schedule_teachers', '请选择与共同授课教师不同的任课教师')
            self._schedule_duplicate(db, actor['org_id'], existing['class_id'], values, schedule_id)
            db.execute('''UPDATE class_schedule_templates SET weekday=%s,interval_weeks=%s,
                anchor_date=%s,start_time=%s,end_time=%s,duration_minutes=%s,end_day_offset=%s,
                effective_date=%s,teacher_id=%s WHERE org_id=%s AND id=%s''',
                (values['weekday'], values['interval_weeks'], values['anchor_date'], values['start_time'],
                 values['end_time'], values['duration_minutes'], values['end_day_offset'],
                 values['effective_date'], teacher['id'], actor['org_id'], schedule_id))
            linked = db.execute('''SELECT count(*) AS n FROM lessons
                WHERE org_id=%s AND schedule_id=%s''', (actor['org_id'], schedule_id)).fetchone()['n']
            now = self.clock()
            response = {'accepted': True, 'duplicate': False, 'schedule_id': schedule_id,
                        'class_id': class_row['id'], 'class_name': class_row['name'],
                        'course_name': class_row['course_name'], 'teacher_id': teacher['id'],
                        'teacher_name': teacher['display_name'], 'previous': dict(current), **values,
                        'linked_lesson_count': linked, 'existing_lessons_changed': False,
                        'balance_changed': False, 'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_schedule_template_updated', schedule_id,
                        {'previous': dict(current), 'class_id': class_row['id'],
                         'teacher_id': teacher['id'], **values, 'reason': data['reason'],
                         'linked_lesson_count': linked, 'existing_lessons_changed': False,
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_delete_schedule_template(self, token, schedule_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_delete_schedule_template', {'schedule_id': schedule_id, **data})
        def run(db, actor):
            self._require_campus_operations(actor)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            existing = db.execute('''SELECT class_id FROM class_schedule_templates
                WHERE org_id=%s AND id=%s''', (actor['org_id'], schedule_id)).fetchone()
            if not existing:
                raise Problem(404, 'schedule_missing', '未找到排课模板')
            class_row = self._schedule_class(db, actor, existing['class_id'])
            current = db.execute('''SELECT * FROM class_schedule_templates
                WHERE org_id=%s AND id=%s FOR UPDATE''', (actor['org_id'], schedule_id)).fetchone()
            if not current:
                raise Problem(404, 'schedule_missing', '未找到排课模板')
            linked = db.execute('''SELECT count(*) AS n FROM lessons
                WHERE org_id=%s AND schedule_id=%s''', (actor['org_id'], schedule_id)).fetchone()['n']
            if linked:
                raise Problem(409, 'schedule_in_use', '该模板已被课次引用，不能删除；可编辑模板，已有课次保持不变')
            if not data['reason'].strip():
                raise Problem(422, 'invalid_schedule_reason', '请填写删除原因')
            now = self.clock()
            db.execute('DELETE FROM class_schedule_templates WHERE org_id=%s AND id=%s',
                       (actor['org_id'], schedule_id))
            response = {'accepted': True, 'duplicate': False, 'deleted': True,
                        'schedule_id': schedule_id, 'class_id': class_row['id'],
                        'class_name': class_row['name'], 'previous': dict(current),
                        'linked_lesson_count': 0, 'existing_lessons_changed': False,
                        'balance_changed': False, 'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_schedule_template_deleted', schedule_id,
                        {'previous': dict(current), 'reason': data['reason'],
                         'existing_lessons_changed': False, 'balance_changed': False,
                         'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_lessons(self, token, day=None):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            try:
                selected = (datetime.strptime(day, '%Y-%m-%d').date() if day is not None
                            else datetime.fromtimestamp(self.clock(), CHINA_TZ).date())
                if day is not None and selected.isoformat() != day:
                    raise ValueError()
            except (TypeError, ValueError):
                raise Problem(422, 'invalid_date', '日期格式应为 YYYY-MM-DD') from None
            if 'owner' not in actor['roles']:
                self._ensure_regular_schedule_day(db, actor, selected)
            start = int(datetime.combine(selected, datetime.min.time(), CHINA_TZ).timestamp())
            rows = db.execute('''SELECT l.id,l.class_id,l.starts_at,l.ends_at,l.state,
                    c.name AS class_name,co.name AS course_name,cr.charge_units,
                    f.lesson_id IS NOT NULL AS flexible_checkin,
                    cr.revision AS charge_rule_revision,COALESCE(lv.version,0) AS version,
                    (SELECT string_agg(u.display_name,'、' ORDER BY u.display_name,u.id)
                     FROM effective_lesson_teachers lt JOIN users u ON u.org_id=lt.org_id AND u.id=lt.user_id
                     WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id) AS teacher_names,
                    ARRAY(SELECT lt.user_id FROM lesson_teachers lt
                          WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id) AS original_teacher_ids,
                    (SELECT json_agg(json_build_object('id',lt.user_id,'name',lt.teacher_name,
                             'co',lt.is_co_teacher) ORDER BY lt.is_co_teacher,lt.user_id)
                     FROM lesson_teachers lt WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id) AS original_teachers,
                    (SELECT s.replaced_teacher_id FROM lesson_substitutions s
                     WHERE s.org_id=l.org_id AND s.lesson_id=l.id) AS replaced_teacher_id,
                    (SELECT lt.teacher_name FROM lesson_teachers lt
                     WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id AND lt.is_co_teacher
                     LIMIT 1) AS co_teacher_name,
                    (SELECT lt.teacher_name FROM lesson_teachers lt
                     WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id AND NOT lt.is_co_teacher
                     ORDER BY lt.user_id LIMIT 1) AS primary_teacher_name,
                    (SELECT s.user_id FROM lesson_substitutions s
                     WHERE s.org_id=l.org_id AND s.lesson_id=l.id) AS substitute_id,
                    (SELECT u.display_name FROM lesson_substitutions s JOIN users u
                     ON u.org_id=s.org_id AND u.id=s.user_id
                     WHERE s.org_id=l.org_id AND s.lesson_id=l.id) AS substitute_name,
                    (SELECT f.rate_cents FROM lesson_substitutions s JOIN lesson_teacher_fee_overrides f
                     ON f.org_id=s.org_id AND f.lesson_id=s.lesson_id AND f.user_id=s.user_id
                     WHERE s.org_id=l.org_id AND s.lesson_id=l.id) AS substitute_rate_cents,
                    count(ls.student_id) FILTER (WHERE ls.expected) AS expected_count,
                    count(ls.student_id) FILTER (WHERE ar.status='arrived') AS arrived_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='leave') AS leave_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='missing') AS missing_count,
                    count(ar.student_id) FILTER (WHERE (ar.status<>'missing' OR ar.revision<>0
                        OR ar.last_event_id IS NOT NULL) AND COALESCE(ae.kind,'') NOT IN
                            ('temporary_transfer','temporary_transfer_reverted')) AS processed_count
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN lesson_flexible_checkins f ON f.org_id=l.org_id AND f.lesson_id=l.id
                LEFT JOIN lesson_charge_rules cr ON cr.org_id=l.org_id AND cr.lesson_id=l.id
                LEFT JOIN lesson_versions lv ON lv.org_id=l.org_id AND lv.lesson_id=l.id
                LEFT JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
                LEFT JOIN attendance_records ar ON ar.org_id=ls.org_id
                    AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
                LEFT JOIN attendance_events ae ON ae.org_id=ar.org_id AND ae.id=ar.last_event_id
                WHERE l.org_id=%s AND c.archived_at IS NULL AND l.starts_at<%s
                  AND (l.starts_at>=%s OR (f.lesson_id IS NOT NULL AND l.ends_at>%s))
                  AND (%s::text IS NULL OR l.campus_id=%s)
                GROUP BY l.id,c.id,co.id,cr.org_id,cr.lesson_id,lv.org_id,lv.lesson_id,f.lesson_id
                ORDER BY l.starts_at,l.id''',
                (actor['org_id'], start+86400, start, start, actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'date': selected.isoformat(), 'timezone': 'Asia/Shanghai',
                    'server_time': self.clock(), 'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def admin_lesson(self, token, lesson_id):
        """Return the complete roster for an administrator's cancelled-lesson review."""
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            self._scope_record(db, actor, 'lessons', lesson_id)
            lesson = db.execute('''SELECT l.id,l.org_id,l.class_id,l.starts_at,l.ends_at,l.state,
                    l.created_at,c.name AS class_name,co.name AS course_name,COALESCE(lv.version,0) AS version
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN lesson_versions lv ON lv.org_id=l.org_id AND lv.lesson_id=l.id
                WHERE l.org_id=%s AND l.id=%s''', (actor['org_id'], lesson_id)).fetchone()
            if not lesson:
                raise Problem(404, 'lesson_missing', '未找到该课次')
            students = db.execute('''SELECT ls.student_id,s.name,s.external_ref,ls.expected,ls.charge_units,
                    ar.status,ar.revision AS attendance_revision,sb.units AS balance_units,
                    sb.revision AS balance_revision,s.active AND fp.avatar_consent_ref IS NOT NULL AND fp.avatar_ciphertext IS NOT NULL AS face_avatar
                FROM lesson_students ls JOIN students s ON s.org_id=ls.org_id AND s.id=ls.student_id
                JOIN attendance_records ar ON ar.org_id=ls.org_id AND ar.lesson_id=ls.lesson_id
                    AND ar.student_id=ls.student_id
                LEFT JOIN student_balances sb ON sb.org_id=ls.org_id AND sb.student_id=ls.student_id
                LEFT JOIN face_profiles fp ON fp.org_id=ls.org_id AND fp.student_id=ls.student_id AND fp.active
                WHERE ls.org_id=%s AND ls.lesson_id=%s ORDER BY s.name,s.id''',
                (actor['org_id'], lesson_id)).fetchall()
            if actor.get('campus_id'):
                students = [dict(row, balance_units=None, balance_revision=None) for row in students]
            if 'owner' in actor['roles']:
                for row in students:
                    row['face_avatar'] = False
            return {'lesson': dict(lesson), 'students': [dict(row) for row in students],
                    'server_time': self.clock()}
        return self.command(token, 'user', run)

    def admin_cancelled_correction(self, token, lesson_id, kind, data):
        """Resolve a pre-cancellation attendance conflict without reopening the lesson.

        Arrival uses the original roster charge and debits the server exactly once;
        leave never debits. The cancelled lesson remains excluded from reports.
        """
        if kind not in {'makeup', 'leave'}:
            raise ValueError('Unsupported correction')
        reference = data['event_ref']
        payload = dict(data, lesson_id=lesson_id, kind=kind)
        digest = canonical_digest('admin_cancelled_' + kind, payload)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_record(db, actor, 'lessons', lesson_id)
            self._lock_command(db, actor, reference)
            fact = self._lesson_student(db, actor['org_id'], lesson_id, data['student_id'],
                                        allow_unreviewed_balance=True)
            if not fact:
                raise Problem(404, 'lesson_student_missing', '未找到该课堂学生')
            prior = self._prior(db, actor, reference, digest)
            if prior:
                if actor.get('campus_id'):
                    return dict(prior, balance_units=None, balance_revision=None)
                return prior
            if fact['state'] != 'cancelled':
                raise Problem(409, 'lesson_not_cancelled', '仅取消课次的签到冲突可由管理员在此处理')
            self._require_missing(fact, data['expected_revision'])
            now = self.clock()
            event_id = self._event(db, actor, fact, kind, reference, data['reason'], now, now)
            db.execute('''UPDATE attendance_records SET status=%s,revision=%s,last_event_id=%s,updated_at=%s
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s AND revision=%s''',
                ('arrived' if kind == 'makeup' else 'leave', data['expected_revision'] + 1,
                 event_id, now, actor['org_id'], lesson_id, data['student_id'], data['expected_revision']))
            units = fact['balance_units']
            balance_revision = fact['balance_revision']
            if kind == 'makeup':
                units, balance_revision = self._debit(db, actor, fact, 'makeup', reference,
                                                      balance_revision, now, data['reason'])
            response = dict(accepted=True, duplicate=False, event_id=event_id,
                            event_ref=reference, lesson_id=lesson_id, student_id=data['student_id'],
                            status='arrived' if kind == 'makeup' else 'leave',
                            attendance_revision=data['expected_revision'] + 1,
                            balance_revision=balance_revision, balance_units=units,
                            cancelled_lesson=True, report_excluded=True)
            if actor.get('campus_id'):
                response.update(balance_units=None, balance_revision=None)
            self._audit(db, actor, 'admin_cancelled_' + kind, event_id,
                        {'lesson_id': lesson_id, 'student_id': data['student_id'],
                         'reason': data['reason'], 'cancelled_lesson': True,
                         'report_excluded': True}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def extend_regular_schedule(self):
        now = self.clock()
        today = datetime.fromtimestamp(now, CHINA_TZ).date()
        with self.connect() as db:
            orgs = db.execute('''SELECT org_id FROM class_schedule_templates WHERE automatic_charge_units IS NOT NULL
                UNION SELECT org_id FROM class_handovers WHERE status='pending' AND effective_at<=%s
                ORDER BY org_id''',(now,)).fetchall()
            for org in orgs:
                with db.transaction():
                    self._lock_lesson_schedule(db, org['org_id'])
                    self._apply_due_handovers(db,org['org_id'],now)
                    self._materialize_regular_lessons(db, org['org_id'], today,
                                                      today + timedelta(days=REGULAR_SCHEDULE_DAYS - 1), now)
                db.commit()

    def _materialize_regular_lessons(self, db, org_id, first, last, now, *,
                                     class_id=None, campus_id=None, teacher_id=None, strict_teacher_conflicts=False, projected=None):
        templates = db.execute('''SELECT st.*,c.campus_id,u.display_name,partner.display_name AS co_teacher_name,
                CASE WHEN ac.class_id IS NOT NULL THEN 0 ELSE st.automatic_charge_units END AS charge_units
            FROM class_schedule_templates st
            JOIN classes c ON c.org_id=st.org_id AND c.id=st.class_id
            LEFT JOIN annual_program_classes ac ON ac.org_id=c.org_id AND ac.class_id=c.id
            JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
            JOIN users u ON u.org_id=st.org_id AND u.id=st.teacher_id AND u.active
            JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
            JOIN teacher_classes tc ON tc.org_id=st.org_id AND tc.class_id=st.class_id AND tc.user_id=u.id
            LEFT JOIN users partner ON partner.org_id=st.org_id AND partner.id=st.co_teacher_id AND partner.active
            LEFT JOIN roles pr ON pr.org_id=partner.org_id AND pr.user_id=partner.id AND pr.role='teacher'
            LEFT JOIN teacher_classes pc ON pc.org_id=st.org_id AND pc.class_id=st.class_id AND pc.user_id=partner.id
            WHERE st.org_id=%s AND c.archived_at IS NULL AND st.automatic_charge_units IS NOT NULL
              AND (%s::text IS NULL OR st.class_id=%s)
              AND (%s::text IS NULL OR c.campus_id=%s)
              AND (%s::text IS NULL OR st.teacher_id=%s OR st.co_teacher_id=%s)
              AND (st.co_teacher_id IS NULL OR (pr.user_id IS NOT NULL AND pc.user_id IS NOT NULL))
            ORDER BY st.id''', (org_id, class_id, class_id, campus_id, campus_id,
                                 teacher_id, teacher_id, teacher_id)).fetchall()
        created = 0
        for template in templates:
            teacher = {'id': template['teacher_id'], 'display_name': template['display_name']}
            co_teacher = ({'id': template['co_teacher_id'], 'display_name': template['co_teacher_name']}
                          if template['co_teacher_id'] else None)
            teacher_ids = [teacher['id'], co_teacher['id']] if co_teacher else [teacher['id']]
            anchor = date.fromisoformat(template['anchor_date']).toordinal()
            eligible = max(first.toordinal(), anchor, date.fromisoformat(template['effective_date']).toordinal())
            period = template['interval_weeks'] * 7
            for ordinal in range(eligible + (anchor - eligible) % period, last.toordinal() + 1, period):
                day = date.fromordinal(ordinal).isoformat()
                starts = int(datetime.fromisoformat(day + 'T' + template['start_time'])
                             .replace(tzinfo=CHINA_TZ).timestamp())
                if starts <= now:
                    continue
                ends = starts + template['duration_minutes'] * 60
                # The occurrence identity uses the original date. Moving or cancelling
                # a lesson keeps this identity and suppresses its regular slot.
                lesson_id = hashlib.sha256((template['id'] + ':' + day).encode()).hexdigest()[:32]
                if db.execute('''SELECT 1 FROM lessons WHERE org_id=%s AND
                    (id=%s OR (class_id=%s AND starts_at=%s)) LIMIT 1''',
                              (org_id, lesson_id, template['class_id'], starts)).fetchone():
                    continue
                if projected is not None:
                    projected.add((starts,ends,tuple(teacher_ids)))
                    continue
                try:
                    self._require_teacher_availability(db, org_id, teacher_ids, starts, ends,
                                                       substitutes_only=not (strict_teacher_conflicts or co_teacher))
                except Problem as error:
                    if strict_teacher_conflicts or error.code != 'teacher_time_conflict':
                        raise
                    continue
                class_row = {'id': template['class_id'], 'campus_id': template['campus_id']}
                students = self._insert_scheduled_lesson(db, org_id, class_row, teacher, template['id'], lesson_id,
                                                         starts, ends, template['charge_units'], now,
                                                         co_teacher=co_teacher)
                self._audit(db, {'org_id': org_id, 'kind': 'system', 'id': None},
                            'regular_lesson_created', lesson_id,
                            {'schedule_id': template['id'], 'class_id': template['class_id'],
                             'teacher_id': teacher['id'], 'teacher_ids': teacher_ids,
                             'starts_at': starts, 'ends_at': ends,
                             'roster_count': len(students)}, now)
                created += 1
        return created

    def _ensure_regular_schedule_day(self, db, actor, selected, *, teacher_id=None):
        now = self.clock()
        if selected < datetime.fromtimestamp(now, CHINA_TZ).date():
            return
        self._lock_lesson_schedule(db, actor['org_id'])
        self._apply_due_handovers(db,actor['org_id'],now)
        self._materialize_regular_lessons(db, actor['org_id'], selected, selected, now,
                                          campus_id=actor.get('campus_id'), teacher_id=teacher_id)

    @staticmethod
    def _insert_scheduled_lesson(db, org_id, class_row, teacher, schedule_id, lesson_id,
                                 starts_at, ends_at, charge_units, now, *, co_teacher=None):
        students = db.execute('''SELECT s.id FROM student_class_enrollments e
            JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id
            WHERE e.org_id=%s AND e.class_id=%s AND e.left_at IS NULL AND s.active=TRUE
              AND (e.roster_from IS NULL OR e.roster_from<=%s) ORDER BY s.id''',
            (org_id, class_row['id'], starts_at)).fetchall()
        db.execute('''INSERT INTO lessons(id,org_id,class_id,schedule_id,starts_at,ends_at,state,created_at,campus_id)
            VALUES(%s,%s,%s,%s,%s,%s,'scheduled',%s,%s)''',
            (lesson_id, org_id, class_row['id'], schedule_id, starts_at,
             ends_at, now, class_row['campus_id']))
        db.execute('''INSERT INTO lesson_versions(org_id,lesson_id,version,updated_at)
            VALUES(%s,%s,0,%s)''', (org_id, lesson_id, now))
        db.execute('''INSERT INTO lesson_charge_rules
            (org_id,lesson_id,charge_units,revision,updated_at) VALUES(%s,%s,%s,1,%s)''',
            (org_id, lesson_id, charge_units, now))
        RuntimeStore._insert_lesson_teachers(db, org_id, lesson_id, teacher, co_teacher)
        for student in students:
            db.execute('''INSERT INTO lesson_students
                (org_id,class_id,lesson_id,student_id,expected,charge_units)
                VALUES(%s,%s,%s,%s,TRUE,%s)''',
                (org_id, class_row['id'], lesson_id, student['id'], charge_units))
            db.execute('''INSERT INTO attendance_records
                (org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                VALUES(%s,%s,%s,'missing',0,NULL,%s)''',
                (org_id, lesson_id, student['id'], now))
        return students

    @staticmethod
    def _insert_lesson_teachers(db, org_id, lesson_id, teacher, co_teacher):
        for assigned, is_co_teacher in ((teacher, False), (co_teacher, True)):
            if assigned:
                db.execute('''INSERT INTO lesson_teachers
                    (org_id,lesson_id,user_id,teacher_name,is_co_teacher) VALUES(%s,%s,%s,%s,%s)''',
                    (org_id, lesson_id, assigned['id'], assigned['display_name'], is_co_teacher))

    def admin_create_lesson(self, token, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_create_lesson', data)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            self._scope_record(db, actor, 'classes', data['class_id'])
            self._scope_teachers(db, actor, [data['teacher_id']])
            class_row = db.execute('''SELECT c.id,c.name,co.name AS course_name,co.active AS course_active,c.campus_id,
                EXISTS(SELECT 1 FROM annual_program_classes ac WHERE ac.org_id=c.org_id AND ac.class_id=c.id) AS annual_fee_class
                FROM classes c
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                WHERE c.org_id=%s AND c.id=%s FOR UPDATE OF c''',
                (actor['org_id'], data['class_id'])).fetchone()
            if not class_row:
                raise Problem(404, 'class_missing', '未找到开课班级')
            if not class_row['course_active']:
                raise Problem(409, 'course_inactive', '课程已停用，不能新建课次；历史课次不受影响')
            teacher = db.execute('''SELECT u.id,u.display_name FROM users u
                JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id
                JOIN teacher_classes tc ON tc.org_id=u.org_id AND tc.user_id=u.id
                WHERE u.org_id=%s AND u.id=%s AND tc.class_id=%s
                  AND u.active=TRUE AND r.role='teacher' FOR UPDATE OF u''',
                (actor['org_id'], data['teacher_id'], data['class_id'])).fetchone()
            if not teacher:
                raise Problem(409, 'teacher_scope', '教师未获得该班级授权或已停用')
            schedule_id, co_teacher = data.get('schedule_id'), None
            if schedule_id is not None:
                schedule = db.execute('''SELECT teacher_id,co_teacher_id FROM class_schedule_templates
                    WHERE org_id=%s AND id=%s AND class_id=%s''',
                    (actor['org_id'], schedule_id, data['class_id'])).fetchone()
                if not schedule or schedule['teacher_id'] != teacher['id']:
                    raise Problem(409, 'schedule_teacher_mismatch', '课次教师必须与所选排课模板一致')
                if schedule['co_teacher_id']:
                    co_teacher = self._schedule_teacher(db, actor, data['class_id'], schedule['co_teacher_id'])
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if not co_teacher:
                co_teacher = self._class_co_teacher(db, actor, data['class_id'], teacher['id'])
            now = self.clock()
            if data['starts_at'] <= now:
                raise Problem(409, 'lesson_clock', '只能创建尚未开始的未来课次')
            if not 0 < data['ends_at'] - data['starts_at'] <= 12 * 3600:
                raise Problem(422, 'invalid_lesson_time', '结束时间必须晚于开始时间，且时长不能超过 12 小时')
            teacher_ids = [teacher['id'], co_teacher['id']] if co_teacher else [teacher['id']]
            self._require_teacher_availability(db, actor['org_id'], teacher_ids,
                                               data['starts_at'], data['ends_at'], substitutes_only=not co_teacher)
            if not class_row['annual_fee_class'] and not 0 < data['charge_units'] <= MAX_UNITS:
                raise Problem(422, 'invalid_charge_rule', '扣课单位必须是正整数')
            charge_units = 0 if class_row['annual_fee_class'] else data['charge_units']
            selected = datetime.fromtimestamp(data['starts_at'], CHINA_TZ).date()
            if co_teacher:
                for teacher_id in teacher_ids:
                    self._materialize_regular_lessons(db, actor['org_id'], selected, selected, now,
                                                      teacher_id=teacher_id)
                self._require_teacher_availability(db, actor['org_id'], teacher_ids,
                                                   data['starts_at'], data['ends_at'])
            self._materialize_regular_lessons(db, actor['org_id'], selected, selected, now,
                                              class_id=data['class_id'])
            if db.execute('''SELECT 1 FROM lessons WHERE org_id=%s AND class_id=%s
                AND starts_at=%s AND state='scheduled' ''',
                          (actor['org_id'], data['class_id'], data['starts_at'])).fetchone():
                raise Problem(409, 'lesson_time_conflict', '该班级在同一时间已有课次')
            lesson_id = uid()
            students = self._insert_scheduled_lesson(
                db, actor['org_id'], class_row, teacher, schedule_id, lesson_id,
                data['starts_at'], data['ends_at'], charge_units, now, co_teacher=co_teacher)
            response = {'accepted': True, 'duplicate': False, 'lesson_id': lesson_id,
                        'class_id': data['class_id'], 'class_name': class_row['name'],
                        'course_name': class_row['course_name'], 'teacher_id': teacher['id'],
                        'teacher_name': teacher['display_name'], 'starts_at': data['starts_at'],
                        'teacher_names': '、'.join(t['display_name'] for t in (teacher, co_teacher) if t),
                        'ends_at': data['ends_at'], 'state': 'scheduled', 'version': 0,
                        'charge_units': charge_units, 'charge_rule_revision': 1,
                        'roster_count': len(students), 'attendance_created': len(students),
                        'processed_count': 0, 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_lesson_created', lesson_id,
                        {'class_id': data['class_id'], 'teacher_id': teacher['id'],
                         'starts_at': data['starts_at'], 'ends_at': data['ends_at'],
                         'charge_units': charge_units,
                         'roster_student_ids': [row['id'] for row in students],
                         'balance_changed': False, 'history_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    @staticmethod
    def _require_pristine_future_lesson(db, actor, lesson, now):
        if lesson['state'] != 'scheduled' or lesson['starts_at'] <= now:
            raise Problem(409, 'lesson_not_editable', '只能调整尚未开始的有效课次')
        processed = db.execute('''SELECT count(*) AS n FROM attendance_records a
            LEFT JOIN attendance_events e ON e.org_id=a.org_id AND e.id=a.last_event_id
            WHERE a.org_id=%s AND a.lesson_id=%s AND
              (a.status<>'missing' OR a.revision<>0 OR a.last_event_id IS NOT NULL)
              AND COALESCE(e.kind,'') NOT IN ('temporary_transfer','temporary_transfer_reverted')''',
            (actor['org_id'], lesson['id'])).fetchone()['n']
        if processed:
            raise Problem(409, 'lesson_attendance_conflict',
                          '课次已有签到、请假或撤销痕迹，请保留原课次并人工核对')
        return processed

    @staticmethod
    def _lock_lesson_schedule(db, org_id):
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
                   ('runtime-substitution:' + org_id,))

    @staticmethod
    def _require_teacher_availability(db, org_id, teacher_ids, starts_at, ends_at,
                                      lesson_id='', *, substitutes_only=False):
        if db.execute('''SELECT 1 FROM effective_lesson_teachers t JOIN lessons l
            ON l.org_id=t.org_id AND l.id=t.lesson_id
            WHERE t.org_id=%s AND t.user_id=ANY(%s) AND l.id<>%s AND l.state='scheduled'
              AND l.starts_at<%s AND l.ends_at>%s AND (NOT %s OR t.is_substitute)
              AND NOT EXISTS (SELECT 1 FROM lesson_flexible_checkins f
                  WHERE f.org_id=l.org_id AND f.lesson_id=l.id) LIMIT 1''',
            (org_id, teacher_ids, lesson_id, ends_at, starts_at, substitutes_only)).fetchone():
            raise Problem(409, 'teacher_time_conflict', '教师在此时段已有其他课堂')

    @staticmethod
    def _replacement_slot(db, org_id, lesson_id, requested, *, legacy=False):
        rows = db.execute('''SELECT user_id,is_co_teacher FROM lesson_teachers
            WHERE org_id=%s AND lesson_id=%s ORDER BY is_co_teacher,user_id''',
            (org_id,lesson_id)).fetchall()
        if requested is not None and not any(row['user_id']==requested for row in rows):
            raise Problem(409, 'replacement_changed', '原任课教师已变化，请刷新课表后重新选择')
        if requested is None and len(rows) > 1 and not legacy:
            raise Problem(409, 'replacement_required', '共同授课时请选择本次被替换的教师')
        # Existing substitutions and pending requests created before the upgrade target the primary.
        return requested or next((r['user_id'] for r in rows if not r['is_co_teacher']), None)

    def set_substitute_fee(self, token, lesson_id, data):
        ref = data['command_ref']
        digest = canonical_digest('set_substitute_fee', dict(data, lesson_id=lesson_id))
        def run(db, actor):
            if not self._owner_manages_org(actor):
                raise Problem(403, 'owner_required', '仅老板可确认本节代课费')
            org = actor['org_id']
            self._lock_command(db, actor, ref)
            prior = self._prior(db, actor, ref, digest)
            if prior:
                return prior
            self._lock_lesson_schedule(db, org)
            lesson = db.execute("""SELECT l.id,l.starts_at,l.state,COALESCE(v.version,0) AS version,s.user_id
                FROM lessons l JOIN lesson_substitutions s ON s.org_id=l.org_id AND s.lesson_id=l.id
                LEFT JOIN lesson_versions v ON v.org_id=l.org_id AND v.lesson_id=l.id
                WHERE l.org_id=%s AND l.id=%s FOR UPDATE OF l""", (org,lesson_id)).fetchone()
            if not lesson or lesson['user_id'] != data['teacher_id'] or lesson['version'] != data['expected_version']:
                raise Problem(409, 'lesson_changed', '代课安排已变化，请刷新后重试')
            now = self.clock()
            self._require_pristine_future_lesson(db, actor, lesson, now)
            self._lock_workbench_payroll(db, org, datetime.fromtimestamp(lesson['starts_at'], CHINA_TZ).strftime('%Y-%m'))
            rate, reason = data['rate_cents'], data['reason'].strip()
            if not reason or (rate is not None and (type(rate) is not int or not 0 <= rate <= 100000000)):
                raise Problem(422, 'invalid_substitute_fee', '请核对费率和调整原因')
            key = (org, lesson_id, lesson['user_id'])
            previous = db.execute("""SELECT rate_cents FROM lesson_teacher_fee_overrides
                WHERE org_id=%s AND lesson_id=%s AND user_id=%s FOR UPDATE""", key).fetchone()
            old_rate = previous['rate_cents'] if previous else None
            if rate == old_rate:
                raise Problem(409, 'fee_unchanged', '本节代课费率没有变化')
            if rate is None:
                db.execute("""DELETE FROM lesson_teacher_fee_overrides
                    WHERE org_id=%s AND lesson_id=%s AND user_id=%s""", key)
            else:
                db.execute("""INSERT INTO lesson_teacher_fee_overrides
                    (org_id,lesson_id,user_id,rate_cents,reason,set_by,updated_at) VALUES(%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT(org_id,lesson_id,user_id) DO UPDATE SET rate_cents=EXCLUDED.rate_cents,
                    reason=EXCLUDED.reason,set_by=EXCLUDED.set_by,updated_at=EXCLUDED.updated_at""",
                    (*key,rate,reason,actor['id'],now))
            version = db.execute("""INSERT INTO lesson_versions VALUES(%s,%s,1,%s)
                ON CONFLICT(org_id,lesson_id) DO UPDATE SET version=lesson_versions.version+1,
                updated_at=EXCLUDED.updated_at RETURNING version""",(org,lesson_id,now)).fetchone()['version']
            result = dict(lesson_id=lesson_id,teacher_id=lesson['user_id'],rate_cents=rate,version=version,duplicate=False)
            self._audit(db,actor,'set_substitute_fee',lesson_id,dict(result,previous_rate_cents=old_rate,reason=reason),now)
            self._save_command(db,actor,ref,digest,result,now)
            return result
        return self.command(token,'user',run)

    def admin_substitute_lesson(self, token, lesson_id, data):
        return self.command(token, 'user', lambda db, actor: self._substitute_lesson(db, actor, lesson_id, data))

    def _substitute_lesson(self, db, actor, lesson_id, data, *, approved_cross_campus=False):
        reference = data['command_ref']
        digest = canonical_digest('admin_substitute_lesson', dict({k:v for k,v in data.items()
            if k!='replaced_teacher_id' or v is not None}, lesson_id=lesson_id))
        self._require_campus_operations(actor)
        if not approved_cross_campus:
            self._scope_record(db, actor, 'lessons', lesson_id)
        self._lock_command(db, actor, reference)
        prior = self._prior(db, actor, reference, digest)
        if prior:
            return prior
        org_id, now = actor['org_id'], self.clock()
        self._lock_lesson_schedule(db, org_id)
        lesson = db.execute('''SELECT l.starts_at,l.ends_at,l.state,l.campus_id,COALESCE(lv.version,0) AS version
            FROM lessons l LEFT JOIN lesson_versions lv ON lv.org_id=l.org_id AND lv.lesson_id=l.id
            WHERE l.org_id=%s AND l.id=%s FOR UPDATE OF l''', (org_id, lesson_id)).fetchone()
        if not lesson:
            raise Problem(404, 'lesson_missing', '未找到该课次')
        if lesson['state'] != 'scheduled' or lesson['starts_at'] <= now:
            raise Problem(409, 'lesson_not_editable', '只能为尚未开始的有效课次安排代课')
        if lesson['version'] != data['expected_version']:
            raise Problem(409, 'lesson_changed', '课次已更新，请刷新后重试')
        self._require_pristine_future_lesson(db, actor, dict(lesson,id=lesson_id), now)
        current = db.execute('SELECT user_id,replaced_teacher_id FROM lesson_substitutions WHERE org_id=%s AND lesson_id=%s',
                             (org_id, lesson_id)).fetchone()
        teacher_id = data['teacher_id']
        if not approved_cross_campus:
            self._scope_teachers(db, actor, [teacher_id] if teacher_id else [])
            if teacher_id and lesson['campus_id']:
                teacher_campus = db.execute('SELECT campus_id FROM teacher_campuses WHERE org_id=%s AND user_id=%s',
                                            (org_id, teacher_id)).fetchone()
                if teacher_campus and teacher_campus['campus_id'] != lesson['campus_id']:
                    raise Problem(409, 'cross_campus_confirmation_required', '请提交跨校区代课申请')
        previous_id = current['user_id'] if current else None
        previous_slot = self._replacement_slot(db, org_id, lesson_id, current['replaced_teacher_id'],
                                               legacy=True) if current else None
        slot = self._replacement_slot(db, org_id, lesson_id, data.get('replaced_teacher_id'),
                                      legacy=approved_cross_campus) if teacher_id else None
        if teacher_id == previous_id and slot == previous_slot:
            raise Problem(409, 'substitute_unchanged', '代课安排没有变化')
        if db.execute("""SELECT 1 FROM lesson_teacher_fee_overrides
                WHERE org_id=%s AND lesson_id=%s AND user_id IN (%s,%s)""",
                (org_id,lesson_id,previous_id,teacher_id)).fetchone():
            raise Problem(409,'substitute_fee_locked','请老板先恢复本节默认费率，再调整代课')
        if previous_slot and previous_slot != slot:
            self._require_teacher_availability(db, org_id, [previous_slot], lesson['starts_at'],
                                               lesson['ends_at'], lesson_id)
        if teacher_id is not None:
            teacher = db.execute('''SELECT u.id FROM users u JOIN roles r
                ON r.org_id=u.org_id AND r.user_id=u.id
                WHERE u.org_id=%s AND u.id=%s AND u.active AND r.role='teacher' FOR UPDATE OF u''',
                (org_id, teacher_id)).fetchone()
            if not teacher:
                raise Problem(409, 'teacher_scope', '请选择本机构的在用教师账号')
            if db.execute('SELECT 1 FROM lesson_teachers WHERE org_id=%s AND lesson_id=%s AND user_id=%s',
                          (org_id, lesson_id, teacher_id)).fetchone():
                raise Problem(409, 'original_teacher', '请选择其他教师，或恢复原任课安排')
            self._require_teacher_availability(db, org_id, [teacher_id],
                                               lesson['starts_at'], lesson['ends_at'], lesson_id)
            db.execute('''INSERT INTO lesson_substitutions(org_id,lesson_id,user_id,replaced_teacher_id)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,lesson_id) DO UPDATE
                SET user_id=EXCLUDED.user_id,replaced_teacher_id=EXCLUDED.replaced_teacher_id''',
                (org_id, lesson_id, teacher_id, slot))
        else:
            original = db.execute('SELECT user_id FROM lesson_teachers WHERE org_id=%s AND lesson_id=%s',
                                  (org_id, lesson_id)).fetchall()
            self._require_teacher_availability(db, org_id, [row['user_id'] for row in original],
                                               lesson['starts_at'], lesson['ends_at'], lesson_id,
                                               substitutes_only=True)
            db.execute('DELETE FROM lesson_substitutions WHERE org_id=%s AND lesson_id=%s', (org_id, lesson_id))
        version = lesson['version'] + 1
        db.execute('''INSERT INTO lesson_versions VALUES(%s,%s,%s,%s)
            ON CONFLICT(org_id,lesson_id) DO UPDATE SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
            (org_id, lesson_id, version, now))
        result = {'lesson_id': lesson_id, 'substitute_id': teacher_id, 'replaced_teacher_id': slot, 'version': version, 'duplicate': False}
        self._audit(db, actor, 'lesson_substitution_changed', lesson_id,
                    {'previous_teacher_id': previous_id, 'teacher_id': teacher_id, 'previous_replaced_teacher_id':previous_slot,
                     'replaced_teacher_id':slot, 'reason': data['reason']}, now)
        self._save_command(db, actor, reference, digest, result, now)
        return result

    def admin_reschedule_lesson(self, token, lesson_id, data):
        payload = dict(data, lesson_id=lesson_id)
        reference = data['command_ref']
        digest = canonical_digest('admin_reschedule_lesson', payload)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_record(db, actor, 'lessons', lesson_id)
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, actor['org_id'])
            lesson = db.execute('''SELECT l.id,l.class_id,l.starts_at,l.ends_at,l.state,
                    c.name AS class_name,co.name AS course_name,COALESCE(lv.version,0) AS version
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN lesson_versions lv ON lv.org_id=l.org_id AND lv.lesson_id=l.id
                WHERE l.org_id=%s AND l.id=%s FOR UPDATE OF l''',
                (actor['org_id'], lesson_id)).fetchone()
            if not lesson:
                raise Problem(404, 'lesson_missing', '未找到该课次')
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if db.execute('SELECT 1 FROM lesson_flexible_checkins WHERE org_id=%s AND lesson_id=%s',
                          (actor['org_id'], lesson_id)).fetchone():
                raise Problem(409, 'flexible_checkin_time', '周末签到窗口不使用普通调课')
            now = self.clock()
            self._require_pristine_future_lesson(db, actor, lesson, now)
            if lesson['version'] != data['expected_version']:
                raise Problem(409, 'lesson_changed', '课次已被其他操作更新，请刷新后重新核对')
            if data['starts_at'] <= now:
                raise Problem(409, 'lesson_clock', '新课次必须尚未开始')
            if not 0 < data['ends_at'] - data['starts_at'] <= 12 * 3600:
                raise Problem(422, 'invalid_lesson_time', '结束时间必须晚于开始时间，且时长不能超过 12 小时')
            if data['starts_at'] == lesson['starts_at'] and data['ends_at'] == lesson['ends_at']:
                raise Problem(409, 'lesson_time_unchanged', '课次时间没有变化')
            teachers = db.execute('SELECT user_id,is_substitute FROM effective_lesson_teachers WHERE org_id=%s AND lesson_id=%s',
                                  (actor['org_id'], lesson_id)).fetchall()
            if len(teachers) > 1:
                selected = datetime.fromtimestamp(data['starts_at'], CHINA_TZ).date()
                for teacher in teachers:
                    self._materialize_regular_lessons(db, actor['org_id'], selected, selected, now,
                                                      teacher_id=teacher['user_id'])
            self._require_teacher_availability(db, actor['org_id'], [row['user_id'] for row in teachers],
                                               data['starts_at'], data['ends_at'], lesson_id,
                                               substitutes_only=(len(teachers) < 2 and
                                                                 not any(row['is_substitute'] for row in teachers)))
            if db.execute('''SELECT 1 FROM lessons WHERE org_id=%s AND class_id=%s
                AND starts_at=%s AND state='scheduled' AND id<>%s''',
                (actor['org_id'], lesson['class_id'], data['starts_at'], lesson_id)).fetchone():
                raise Problem(409, 'lesson_time_conflict', '该班级在新时间已有有效课次')
            if db.execute('''SELECT 1 FROM student_class_enrollments e
                    WHERE e.org_id=%s AND e.class_id=%s AND e.left_at IS NULL
                      AND e.roster_from>%s AND e.roster_from<=%s''',
                    (actor['org_id'], lesson['class_id'], min(data['starts_at'],lesson['starts_at']),
                     max(data['starts_at'],lesson['starts_at']))).fetchone():
                raise Problem(409, 'restore_date_conflict', '新时间跨过学生复课日期，请核对名单后另选时间')
            db.execute('UPDATE lessons SET starts_at=%s,ends_at=%s WHERE org_id=%s AND id=%s',
                       (data['starts_at'], data['ends_at'], actor['org_id'], lesson_id))
            version = lesson['version'] + 1
            db.execute('''INSERT INTO lesson_versions(org_id,lesson_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,lesson_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], lesson_id, version, now))
            response = {'accepted': True, 'duplicate': False, 'lesson_id': lesson_id,
                        'class_id': lesson['class_id'], 'class_name': lesson['class_name'],
                        'previous_starts_at': lesson['starts_at'], 'previous_ends_at': lesson['ends_at'],
                        'starts_at': data['starts_at'], 'ends_at': data['ends_at'],
                        'state': 'scheduled', 'previous_version': lesson['version'],
                        'version': version, 'roster_changed': False, 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_lesson_rescheduled', lesson_id,
                        {'previous_starts_at': lesson['starts_at'],
                         'previous_ends_at': lesson['ends_at'], 'starts_at': data['starts_at'],
                         'ends_at': data['ends_at'], 'previous_version': lesson['version'],
                         'version': version, 'reason': data['reason'],
                         'roster_changed': False, 'balance_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_cancel_lesson(self, token, lesson_id, data):
        payload = dict(data, lesson_id=lesson_id)
        reference = data['command_ref']
        digest = canonical_digest('admin_cancel_lesson', payload)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_record(db, actor, 'lessons', lesson_id)
            self._lock_command(db, actor, reference)
            lesson = db.execute('''SELECT l.id,l.class_id,l.starts_at,l.ends_at,l.state,
                    c.name AS class_name,COALESCE(lv.version,0) AS version
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN lesson_versions lv ON lv.org_id=l.org_id AND lv.lesson_id=l.id
                WHERE l.org_id=%s AND l.id=%s FOR UPDATE OF l''',
                (actor['org_id'], lesson_id)).fetchone()
            if not lesson:
                raise Problem(404, 'lesson_missing', '未找到该课次')
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            self._require_pristine_future_lesson(db, actor, lesson, self.clock())
            if lesson['version'] != data['expected_version']:
                raise Problem(409, 'lesson_changed', '课次已被其他操作更新，请刷新后重新核对')
            now = self.clock()
            db.execute("UPDATE lessons SET state='cancelled' WHERE org_id=%s AND id=%s",
                       (actor['org_id'], lesson_id))
            version = lesson['version'] + 1
            db.execute('''INSERT INTO lesson_versions(org_id,lesson_id,version,updated_at)
                VALUES(%s,%s,%s,%s) ON CONFLICT(org_id,lesson_id) DO UPDATE
                SET version=EXCLUDED.version,updated_at=EXCLUDED.updated_at''',
                (actor['org_id'], lesson_id, version, now))
            roster_count = db.execute('''SELECT count(*) AS n FROM lesson_students
                WHERE org_id=%s AND lesson_id=%s''', (actor['org_id'], lesson_id)).fetchone()['n']
            response = {'accepted': True, 'duplicate': False, 'lesson_id': lesson_id,
                        'class_id': lesson['class_id'], 'class_name': lesson['class_name'],
                        'starts_at': lesson['starts_at'], 'ends_at': lesson['ends_at'],
                        'state': 'cancelled', 'previous_version': lesson['version'],
                        'version': version, 'roster_count': roster_count,
                        'roster_retained': True, 'report_excluded': True,
                        'hours_reversed': False, 'balance_changed': False,
                        'history_changed': False, 'audited': True}
            self._audit(db, actor, 'admin_lesson_cancelled', lesson_id,
                        {'starts_at': lesson['starts_at'], 'previous_version': lesson['version'],
                         'version': version, 'reason': data['reason'], 'roster_count': roster_count,
                         'roster_retained': True, 'report_excluded': True,
                         'hours_reversed': False, 'balance_changed': False}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def admin_devices(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            rows = db.execute('''SELECT d.id,d.name,d.active,d.created_at,d.campus_id,d.campus_wide,cp.name AS campus_name,
                    c.generation,c.expires_at AS credential_expires_at,
                    (SELECT json_agg(dc.class_id ORDER BY dc.class_id) FROM effective_device_classes dc
                     WHERE dc.org_id=d.org_id AND dc.device_id=d.id) AS class_ids,
                    EXISTS(SELECT 1 FROM device_enrollments e WHERE e.org_id=d.org_id
                        AND e.device_id=d.id AND e.consumed_at IS NULL AND e.expires_at>%s) AS activation_pending
                FROM devices d LEFT JOIN device_credentials c ON c.org_id=d.org_id AND c.device_id=d.id
                LEFT JOIN campuses cp ON cp.org_id=d.org_id AND cp.id=d.campus_id
                WHERE d.org_id=%s AND (%s::text IS NULL OR d.campus_id=%s) ORDER BY d.created_at,d.id''', (self.clock(), actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def admin_create_device(self, token, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_create_device', data)
        code = 'wxa_' + secrets.token_urlsafe(32)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._require_campus_device_access(actor)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                # The one-time code is deliberately not retained in command receipts.
                prior['activation_code'] = None
                prior['code_recoverable'] = False
                return prior
            now = self.clock()
            campus_id = data.get('campus_id')
            if actor.get('owner_manages_operations'):
                if campus_id is not None:
                    self._require_campus_match(actor, campus_id)
                campus_id = actor['campus_id']
            campus_wide = campus_id is not None
            class_ids = data.get('class_ids')
            name = (data.get('name') or '').strip()
            if campus_wide:
                if class_ids is not None:
                    raise Problem(422, 'invalid_device_scope', '按校区开通时只需选择校区')
                self._require_campus_match(actor, campus_id)
                campus = self._campus_exists(db, actor['org_id'], campus_id)
                name = name or campus['name'] + '签到平板'
                class_ids = []
            else:
                if (not name or not isinstance(class_ids, list) or not 1 <= len(class_ids) <= 200
                        or len(set(class_ids)) != len(class_ids)):
                    raise Problem(422, 'invalid_device_scope', '请选择平板使用的校区')
                found = db.execute('SELECT id,campus_id FROM classes WHERE org_id=%s AND id=ANY(%s)',
                                   (actor['org_id'], class_ids)).fetchall()
                if len(found) != len(class_ids):
                    raise Problem(403, 'device_scope', '只能授权本机构已有班级')
                campuses = {item['campus_id'] for item in found}
                campus_id = next(iter(campuses)) if len(campuses) == 1 else None
                self._require_campus_match(actor, campus_id)
                if actor.get('managed_access') and campus_id is None:
                    raise Problem(422, 'device_campus_required', '设备只能授权给同一校区的班级')
            device_id, generation = uid(), uid()
            db.execute('''INSERT INTO devices(id,org_id,name,active,created_at,token_reissue_required,campus_id,campus_wide)
                VALUES(%s,%s,%s,FALSE,%s,TRUE,%s,%s)''', (device_id, actor['org_id'], name, now, campus_id, campus_wide))
            if class_ids:
                with db.cursor() as cursor:
                    cursor.executemany('INSERT INTO device_classes VALUES(%s,%s,%s)',
                                       [(actor['org_id'], device_id, item) for item in class_ids])
            db.execute('''INSERT INTO device_enrollments
                (id,org_id,device_id,generation,code_hash,issued_by,issued_at,expires_at,consumed_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,NULL)''',
                (uid(), actor['org_id'], device_id, generation, token_digest(code), actor['id'], now, now + 900))
            response = {'protocol': 2, 'device_id': device_id, 'name': name,
                        'class_ids': sorted(class_ids), 'activation_expires_at': now + 900,
                        'activation_required': True, 'duplicate': False}
            if campus_wide:
                response.update(campus_id=campus_id, campus_name=campus['name'], campus_wide=True)
            self._save_command(db, actor, reference, digest, response, now)
            self._audit(db, actor, 'device_enrollment_issued', device_id,
                        {'class_ids': sorted(class_ids), 'campus_id': campus_id,
                         'campus_wide': campus_wide, 'expires_at': now + 900}, now)
            return dict(response, activation_code=code, code_recoverable=True)
        return self.command(token, 'user', run)

    def admin_reissue_device(self, token, device_id, data):
        reference = data['command_ref']
        payload = dict(data, device_id=device_id)
        digest = canonical_digest('admin_reissue_device', payload)
        code = 'wxa_' + secrets.token_urlsafe(32)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._require_campus_device_access(actor)
            self._scope_record(db, actor, 'devices', device_id)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return dict(prior, activation_code=None, code_recoverable=False)
            now = self.clock()
            device = db.execute('SELECT * FROM devices WHERE org_id=%s AND id=%s FOR UPDATE',
                                (actor['org_id'], device_id)).fetchone()
            if not device:
                raise Problem(404, 'device_not_found', '未找到该平板')
            generation = uid()
            db.execute('UPDATE device_credentials SET revoked_at=%s WHERE org_id=%s AND device_id=%s AND revoked_at IS NULL',
                       (now, actor['org_id'], device_id))
            db.execute('UPDATE devices SET active=FALSE,token_reissue_required=TRUE WHERE org_id=%s AND id=%s',
                       (actor['org_id'], device_id))
            db.execute('DELETE FROM device_enrollments WHERE org_id=%s AND device_id=%s AND consumed_at IS NULL',
                       (actor['org_id'], device_id))
            db.execute('''INSERT INTO device_enrollments
                (id,org_id,device_id,generation,code_hash,issued_by,issued_at,expires_at,consumed_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,NULL)''',
                (uid(), actor['org_id'], device_id, generation, token_digest(code), actor['id'], now, now + 900))
            response = {'protocol': 2, 'device_id': device_id, 'name': device['name'],
                        'activation_expires_at': now + 900, 'activation_required': True,
                        'previous_credentials_revoked': True, 'duplicate': False}
            self._save_command(db, actor, reference, digest, response, now)
            self._audit(db, actor, 'device_enrollment_reissued', device_id,
                        {'expires_at': now + 900, 'previous_credentials_revoked': True}, now)
            return dict(response, activation_code=code, code_recoverable=True)
        return self.command(token, 'user', run)

    def admin_disable_device(self, token, device_id, data):
        reference = data['command_ref']
        digest = canonical_digest('admin_disable_device', dict(data, device_id=device_id))
        def run(db, actor):
            self._require_campus_operations(actor)
            self._require_campus_device_access(actor)
            self._scope_record(db, actor, 'devices', device_id)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = self.clock()
            device = db.execute('SELECT * FROM devices WHERE org_id=%s AND id=%s FOR UPDATE',
                                (actor['org_id'], device_id)).fetchone()
            if not device:
                raise Problem(404, 'device_not_found', '未找到该平板')
            db.execute('UPDATE device_credentials SET revoked_at=%s WHERE org_id=%s AND device_id=%s AND revoked_at IS NULL',
                       (now, actor['org_id'], device_id))
            db.execute('UPDATE devices SET active=FALSE,token_reissue_required=TRUE WHERE org_id=%s AND id=%s',
                       (actor['org_id'], device_id))
            db.execute('DELETE FROM device_enrollments WHERE org_id=%s AND device_id=%s AND consumed_at IS NULL',
                       (actor['org_id'], device_id))
            response = {'device_id': device_id, 'active': False, 'credentials_revoked': True, 'duplicate': False}
            self._save_command(db, actor, reference, digest, response, now)
            self._audit(db, actor, 'device_disabled', device_id, {'credentials_revoked': True}, now)
            return response
        return self.command(token, 'user', run)

    def activate_tablet(self, code, *, expected_org_id=None, expected_device_id=None):
        if not isinstance(code, str) or len(code) > 128:
            raise Problem(401, 'invalid_activation', '开通码无效或已使用')
        if (expected_org_id is None) != (expected_device_id is None):
            raise Problem(422, 'invalid_activation_identity', '换绑须同时提供原机构和设备编号')
        with self.connect() as connection:
            with connection.transaction():
                db = connection
                now = self.clock()
                row = db.execute('''SELECT e.*,d.name FROM device_enrollments e
                    JOIN devices d ON d.org_id=e.org_id AND d.id=e.device_id
                    WHERE e.code_hash=%s AND e.consumed_at IS NULL AND d.active=FALSE
                      AND (%s::text IS NULL OR (e.org_id=%s AND e.device_id=%s))
                    FOR UPDATE OF e,d''',
                    (token_digest(code), expected_org_id, expected_org_id, expected_device_id)).fetchone()
                if not row:
                    raise Problem(401, 'invalid_activation', '开通码无效或已使用')
                if row['expires_at'] <= now:
                    raise Problem(410, 'activation_expired', '开通码已过期，请由管理员重新开通')
                token = new_token('device')
                db.execute('UPDATE device_enrollments SET consumed_at=%s WHERE id=%s', (now, row['id']))
                db.execute('UPDATE devices SET active=TRUE,token_reissue_required=FALSE WHERE org_id=%s AND id=%s',
                           (row['org_id'], row['device_id']))
                db.execute('''INSERT INTO device_credentials
                    (org_id,device_id,generation,token_hash,issued_at,expires_at,revoked_at)
                    VALUES(%s,%s,%s,%s,%s,%s,NULL)
                    ON CONFLICT(org_id,device_id) DO UPDATE SET
                    generation=excluded.generation,token_hash=excluded.token_hash,
                    issued_at=excluded.issued_at,expires_at=excluded.expires_at,revoked_at=NULL''',
                           (row['org_id'], row['device_id'], row['generation'], token_digest(token), now, now + 180 * 86400))
                actor = {'kind': 'device', 'id': row['device_id'], 'org_id': row['org_id']}
                self._audit(db, actor, 'device_activated', row['device_id'],
                            {'generation': row['generation'], 'credential_expires_at': now + 180 * 86400}, now)
                return {'protocol': 2, 'access_token': token, 'org_id': row['org_id'],
                        'device_id': row['device_id'], 'name': row['name'], 'generation': row['generation'],
                        'expires_at': now + 180 * 86400}

    def tablet_bootstrap(self, token):
        def run(db, actor):
            self._require_kind(actor, 'device')
            now = self.clock()
            classes = db.execute('''SELECT c.id,c.name,co.name AS course_name FROM effective_device_classes dc
                JOIN classes c ON c.org_id=dc.org_id AND c.id=dc.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                WHERE dc.org_id=%s AND dc.device_id=%s ORDER BY c.name,c.id''',
                (actor['org_id'], actor['id'])).fetchall()
            rows = db.execute('''SELECT l.id AS lesson_id,l.class_id,l.starts_at,l.ends_at,l.state,
                    ls.student_id,ls.expected,ls.charge_units,s.name AS student_name,s.external_ref,
                    ar.status,ar.revision AS attendance_revision,
                    sb.units AS balance_units,sb.revision AS balance_revision
                FROM effective_device_classes dc
                JOIN lessons l ON l.org_id=dc.org_id AND l.class_id=dc.class_id
                    AND (dc.lesson_campus_id IS NULL OR l.campus_id=dc.lesson_campus_id)
                LEFT JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
                LEFT JOIN students s ON s.org_id=ls.org_id AND s.id=ls.student_id
                LEFT JOIN attendance_records ar ON ar.org_id=ls.org_id
                    AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
                LEFT JOIN student_balances sb ON sb.org_id=ls.org_id AND sb.student_id=ls.student_id
                WHERE dc.org_id=%s AND dc.device_id=%s AND l.ends_at>=%s AND l.starts_at<=%s
                  AND NOT EXISTS (SELECT 1 FROM lesson_flexible_checkins f
                      WHERE f.org_id=l.org_id AND f.lesson_id=l.id)
                ORDER BY l.starts_at,l.id,s.name,s.id''',
                (actor['org_id'], actor['id'], now - 35 * 86400, now + 120 * 86400)).fetchall()
            lessons = {}
            for row in rows:
                lesson = lessons.setdefault(row['lesson_id'], {
                    'id': row['lesson_id'], 'class_id': row['class_id'],
                    'starts_at': row['starts_at'], 'ends_at': row['ends_at'],
                    'state': row['state'], 'students': []})
                if row['student_id'] is not None:
                    if row['status'] is None or row['balance_units'] is None:
                        raise Problem(409, 'bootstrap_incomplete', '课堂名单尚未完整初始化')
                    lesson['students'].append({
                        'student_id': row['student_id'], 'name': row['student_name'],
                        'external_ref': row['external_ref'],
                        'expected': row['expected'], 'charge_units': row['charge_units'],
                        'status': row['status'], 'attendance_revision': row['attendance_revision'],
                        'balance_units': row['balance_units'], 'balance_revision': row['balance_revision']})
            return {'device': {'id': actor['id'], 'name': actor['name'],
                               'generation': actor['generation']},
                    'snapshot_at': now, 'classes': [dict(row) for row in classes],
                    'lessons': list(lessons.values())}
        return self.command(token, 'device', run)

    def tablet_face_profiles(self, token):
        """Decrypt only active profiles already exposed by this device's roster.

        The pinned native transport supplies authentication. No consent records,
        ciphertext, original photos or unrelated class profiles enter the response.
        """
        def run(db, actor):
            self._require_kind(actor, 'device')
            now = self.clock()
            rows = db.execute('''SELECT DISTINCT fp.id,fp.student_id,fp.model_version,
                    fp.descriptor_ciphertext
                FROM effective_device_classes dc
                JOIN lessons l ON l.org_id=dc.org_id AND l.class_id=dc.class_id
                    AND (dc.lesson_campus_id IS NULL OR l.campus_id=dc.lesson_campus_id)
                    AND l.ends_at>=%s AND l.starts_at<=%s
                JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
                JOIN students s ON s.org_id=ls.org_id AND s.id=ls.student_id AND s.active=TRUE
                JOIN face_profiles fp ON fp.org_id=s.org_id AND fp.student_id=s.id AND fp.active=TRUE
                WHERE dc.org_id=%s AND dc.device_id=%s
                ORDER BY fp.student_id,fp.id''',
                (now - 35 * 86400, now + 120 * 86400, actor['org_id'], actor['id'])).fetchall()
            if len(rows) > 2000:
                raise Problem(409, 'face_profiles_limit', '人脸档案数量超出单次同步范围，请核对设备班级授权')
            items = []
            if rows:
                cipher = FaceCipher(self.face_key)
                for row in rows:
                    if row['model_version'] != FACE_MODEL:
                        continue
                    items.append({'profile_id': row['id'], 'student_id': row['student_id'],
                                  'model_version': FACE_MODEL,
                                  'descriptors': cipher.decrypt(actor['org_id'], row['student_id'],
                                                               row['descriptor_ciphertext'])})
            return {'protocol': 2, 'org_id': actor['org_id'], 'device_id': actor['id'],
                    'generation': actor['generation'], 'snapshot_at': now,
                    'model_version': FACE_MODEL, 'items': items}
        return self.command(token, 'device', run)

    @staticmethod
    def _require_device_lesson_scope(db, actor, fact):
        if not db.execute('''SELECT 1 FROM effective_device_classes
            WHERE org_id=%s AND device_id=%s AND class_id=%s
                AND (lesson_campus_id IS NULL OR lesson_campus_id=%s)
                AND NOT EXISTS (SELECT 1 FROM lesson_flexible_checkins f WHERE f.org_id=%s AND f.lesson_id=%s)''',
                          (actor['org_id'], actor['id'], fact['class_id'], fact['campus_id'],
                           actor['org_id'], fact['lesson_id'])).fetchone():
            raise Problem(403, 'checkin_scope', '此平板没有该课堂的签到权限')

    def tablet_checkin(self, token, data):
        action = 'tablet_checkin'
        reference = data['event_ref']
        digest = canonical_digest(action, data)
        def run(db, actor):
            self._require_kind(actor, 'device')
            self._lock_command(db, actor, reference)
            fact = self._lesson_student(db, actor['org_id'], data['lesson_id'], data['student_id'])
            if not fact:
                raise Problem(404, 'lesson_student_missing', '未找到该课堂学生')
            self._require_device_lesson_scope(db, actor, fact)
            # Permission is rechecked even for a duplicate response.
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return dict(prior, generation=actor['generation'])
            now = self.clock()
            if fact['state'] != 'scheduled':
                raise Problem(409, 'lesson_unavailable', '该课堂已取消')
            self._require_missing(fact, data['attendance_revision'])
            if data['occurred_at'] > now + 120:
                raise Problem(409, 'device_clock', '签到时间超前，请核对平板时间')
            if datetime.fromtimestamp(data['occurred_at'], CHINA_TZ).date() != datetime.fromtimestamp(fact['starts_at'], CHINA_TZ).date():
                raise Problem(409, 'lesson_day', '签到日期与课堂日期不同，请由教师补签')
            if (fact['balance_revision'] != data['balance_revision']
                    or fact['balance_units'] != data['previous_balance_units']
                    or fact['charge_units'] != data['consumed_units']):
                raise Problem(409, 'balance_changed', '服务器余额或扣课规则已变化，本次未覆盖课时')
            event_id = self._event(db, actor, fact, 'tablet_checkin', reference, None, data['occurred_at'], now)
            db.execute('''UPDATE attendance_records SET status='arrived',revision=%s,last_event_id=%s,updated_at=%s
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s AND revision=%s''',
                (data['attendance_revision'] + 1, event_id, now, actor['org_id'],
                 data['lesson_id'], data['student_id'], data['attendance_revision']))
            units, balance_revision = self._debit(db, actor, fact, 'checkin', reference,
                                                  data['balance_revision'], now, '平板签到扣课时')
            self._queue_wechat_attendance(db, actor, fact, units, data['occurred_at'], now)
            response = dict(protocol=2, org_id=actor['org_id'], device_id=actor['id'],
                            generation=actor['generation'], accepted=True, duplicate=False, event_id=event_id,
                            event_ref=reference, lesson_id=data['lesson_id'], student_id=data['student_id'],
                            status='arrived', attendance_revision=data['attendance_revision'] + 1,
                            balance_revision=balance_revision, balance_units=units,
                            apply_local_debit=False)
            self._audit(db, actor, 'tablet_checkin_accepted', event_id,
                        {'lesson_id': data['lesson_id'], 'student_id': data['student_id'],
                         'consumed_units': data['consumed_units'], 'occurred_at': data['occurred_at']}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'device', run)

    def tablet_resolve_checkin(self, token, data):
        """Archive a blocked local upload only after the web attendance is final.

        This never creates attendance or debit. It returns the current, already
        committed web result so the tablet can retain evidence and resume bootstrap.
        """
        action = 'tablet_resolve_checkin'
        reference = 'resolve:' + data['event_ref']
        digest = canonical_digest(action, data)
        def run(db, actor):
            self._require_kind(actor, 'device')
            self._lock_command(db, actor, reference)
            fact = self._lesson_student(db, actor['org_id'], data['lesson_id'], data['student_id'])
            if not fact:
                raise Problem(404, 'lesson_student_missing', '未找到该课堂学生')
            self._require_device_lesson_scope(db, actor, fact)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return dict(prior, generation=actor['generation'])
            current = db.execute('''SELECT a.last_event_id,e.kind FROM attendance_records a
                LEFT JOIN attendance_events e ON e.org_id=a.org_id AND e.id=a.last_event_id
                WHERE a.org_id=%s AND a.lesson_id=%s AND a.student_id=%s''',
                (actor['org_id'], data['lesson_id'], data['student_id'])).fetchone()
            if ((not fact['expected'] and (not current or current['kind']!='temporary_transfer'))
                    or fact['status'] not in {'arrived', 'leave'}
                    or fact['attendance_revision'] <= data['attendance_revision']
                    or not current or not current['last_event_id']):
                raise Problem(409, 'resolution_pending', '网页尚未完成补签或请假，暂不能归档')
            now = self.clock()
            response = dict(protocol=2, org_id=actor['org_id'], device_id=actor['id'],
                            generation=actor['generation'], accepted=True, resolved=True,
                            duplicate=False, event_ref=data['event_ref'],
                            event_id=current['last_event_id'], lesson_id=data['lesson_id'],
                            student_id=data['student_id'], status=fact['status'],
                            attendance_revision=fact['attendance_revision'],
                            balance_revision=fact['balance_revision'],
                            balance_units=fact['balance_units'], apply_local_debit=False)
            self._audit(db, actor, 'tablet_checkin_resolved', current['last_event_id'],
                        {'event_ref': data['event_ref'], 'lesson_id': data['lesson_id'],
                         'student_id': data['student_id'], 'status': fact['status']}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'device', run)

    def teacher_correction(self, token, lesson_id, kind, data):
        if kind not in {'makeup', 'leave'}:
            raise ValueError('Unsupported correction')
        reference = data['event_ref']
        payload = dict(data, lesson_id=lesson_id, kind=kind)
        digest = canonical_digest('teacher_' + kind, payload)
        def run(db, actor):
            self._require_kind(actor, 'user')
            self._lock_command(db, actor, reference)
            fact = self._lesson_student(db, actor['org_id'], lesson_id, data['student_id'],
                                        allow_unreviewed_balance=True)
            if not fact:
                raise Problem(404, 'lesson_student_missing', '未找到该课堂学生')
            self._teacher_lesson_allowed(db, actor, lesson_id, fact['class_id'])
            # Permission is rechecked even for a duplicate response.
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = self.clock()
            if fact['state'] != 'scheduled':
                raise Problem(409, 'lesson_unavailable', '该课堂已取消')
            self._require_missing(fact, data['expected_revision'])
            if kind == 'makeup' and now < fact['starts_at']:
                raise Problem(409, 'future_makeup', '课程尚未开始，不能补签')
            event_id = self._event(db, actor, fact, kind, reference, data['reason'], now, now)
            db.execute('''UPDATE attendance_records SET status=%s,revision=%s,last_event_id=%s,updated_at=%s
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s AND revision=%s''',
                ('arrived' if kind == 'makeup' else 'leave', data['expected_revision'] + 1,
                 event_id, now, actor['org_id'], lesson_id, data['student_id'], data['expected_revision']))
            units = fact['balance_units']
            balance_revision = fact['balance_revision']
            if kind == 'makeup':
                units, balance_revision = self._debit(db, actor, fact, 'makeup', reference,
                                                      balance_revision, now, data['reason'])
            response = dict(accepted=True, duplicate=False, event_id=event_id,
                            event_ref=reference, lesson_id=lesson_id, student_id=data['student_id'],
                            status='arrived' if kind == 'makeup' else 'leave',
                            attendance_revision=data['expected_revision'] + 1,
                            balance_revision=balance_revision, balance_units=units)
            self._audit(db, actor, 'teacher_' + kind, event_id,
                        {'lesson_id': lesson_id, 'student_id': data['student_id'], 'reason': data['reason']}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def teacher_lessons(self, token, day=None):
        def run(db, actor):
            self._require_kind(actor, 'user')
            if 'teacher' not in actor['roles']:
                raise Problem(403, 'teacher_required', '需要教师身份')
            try:
                selected = (datetime.strptime(day, '%Y-%m-%d').date() if day is not None
                            else datetime.fromtimestamp(self.clock(), CHINA_TZ).date())
            except (TypeError, ValueError):
                raise Problem(422, 'invalid_date', '日期格式应为 YYYY-MM-DD') from None
            self._ensure_regular_schedule_day(db, actor, selected, teacher_id=actor['id'])
            start = int(datetime.combine(selected, datetime.min.time(), CHINA_TZ).timestamp())
            rows = db.execute('''SELECT l.id,l.class_id,l.starts_at,l.ends_at,l.state,lt.is_substitute,
                    c.name AS class_name,co.name AS course_name,f.lesson_id IS NOT NULL AS flexible_checkin,
                    count(ls.student_id) FILTER (WHERE ls.expected) AS expected_count,
                    count(ls.student_id) FILTER (WHERE ar.status='arrived') AS arrived_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='leave') AS leave_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='missing') AS missing_count
                FROM effective_lesson_teachers lt
                JOIN lessons l ON l.org_id=lt.org_id AND l.id=lt.lesson_id
                LEFT JOIN lesson_flexible_checkins f ON f.org_id=l.org_id AND f.lesson_id=l.id
                LEFT JOIN teacher_classes tc ON tc.org_id=lt.org_id AND tc.user_id=lt.user_id AND tc.class_id=l.class_id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
                LEFT JOIN attendance_records ar ON ar.org_id=ls.org_id
                    AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
                WHERE lt.org_id=%s AND lt.user_id=%s AND c.archived_at IS NULL AND l.starts_at<%s
                  AND (l.starts_at>=%s OR (f.lesson_id IS NOT NULL AND l.ends_at>%s))
                  AND (lt.is_substitute OR tc.class_id IS NOT NULL OR EXISTS (SELECT 1 FROM lesson_teachers retained
                      WHERE retained.org_id=lt.org_id AND retained.lesson_id=lt.lesson_id
                        AND retained.user_id=lt.user_id AND retained.handover_retained))
                GROUP BY l.id,c.id,co.id,lt.is_substitute,f.lesson_id ORDER BY l.starts_at,l.id''',
                (actor['org_id'], actor['id'], start + 86400, start, start)).fetchall()
            return {'date': selected.isoformat(), 'items': [dict(row) for row in rows]}
        return self.command(token, 'user', run)

    def _weekly_period(self, week_start):
        try:
            selected = (datetime.strptime(week_start, '%Y-%m-%d').date() if week_start is not None
                        else datetime.fromtimestamp(self.clock(), CHINA_TZ).date())
            monday = selected - timedelta(days=selected.weekday())
            if week_start is not None and week_start != monday.isoformat():
                raise ValueError()
        except (TypeError, ValueError):
            raise Problem(422, 'invalid_week', '请选择周一开始的周次') from None
        start = int(datetime.combine(monday, datetime.min.time(), CHINA_TZ).timestamp())
        return monday, start

    def _monthly_period(self, month):
        try:
            selected = (datetime.strptime(month + '-01', '%Y-%m-%d').date() if month is not None
                        else datetime.fromtimestamp(self.clock(), CHINA_TZ).date().replace(day=1))
            if month is not None and selected.strftime('%Y-%m') != month:
                raise ValueError()
        except (TypeError, ValueError):
            raise Problem(422, 'invalid_month', '月份格式应为 YYYY-MM') from None
        next_month = (selected.replace(day=28) + timedelta(days=4)).replace(day=1)
        start = int(datetime.combine(selected, datetime.min.time(), CHINA_TZ).timestamp())
        end = int(datetime.combine(next_month, datetime.min.time(), CHINA_TZ).timestamp())
        return selected, start, end

    def teaching_fees(self, token, period, day=None, *, administrator=False):
        def run(db, actor):
            self._require_kind(actor, 'user')
            if administrator:
                self._require_campus_operations(actor, read_only=True)
            elif 'teacher' not in actor['roles']:
                raise Problem(403, 'teacher_required', '需要教师身份')
            return self._teaching_fee_data(db, actor['org_id'], self.clock(), period, day,
                                           teacher_filter=None if administrator else actor['id'],
                                           campus_id=actor.get('campus_id') if administrator else None)
        return self.command(token, 'user', run)

    def _teaching_fee_data(self, db, org_id, now, period, day, *, teacher_filter=None, campus_id=None):
        try:
            selected = (datetime.strptime(day, '%Y-%m-%d').date() if day is not None
                        else datetime.fromtimestamp(now, CHINA_TZ).date())
            if day is not None and selected.isoformat() != day:
                raise ValueError()
        except (TypeError, ValueError):
            raise Problem(422, 'invalid_date', '日期格式应为 YYYY-MM-DD') from None
        if period == 'week':
            first, start = self._weekly_period((selected - timedelta(days=selected.weekday())).isoformat())
            end = start + 7 * 86400
        else:
            first, start, end = self._monthly_period(selected.isoformat()[:7])
        teachers = db.execute('''SELECT u.id,u.display_name,u.active,cp.name AS campus_name
            FROM users u JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
            LEFT JOIN teacher_campuses tc ON tc.org_id=u.org_id AND tc.user_id=u.id
            LEFT JOIN campuses cp ON cp.org_id=tc.org_id AND cp.id=tc.campus_id
            WHERE u.org_id=%s AND (%s::text IS NULL OR u.id=%s)
            ORDER BY u.display_name,u.id''', (org_id, teacher_filter, teacher_filter)).fetchall()
        results = {row['id']: dict(row, total_cents=0, unrated_lessons=0, lessons=[]) for row in teachers}
        rows = db.execute('''SELECT lt.user_id,l.id,l.campus_id,l.starts_at,l.ends_at,c.name AS class_name,cp.name AS lesson_campus_name,
                f.lesson_id IS NOT NULL AS flexible_checkin,
                COALESCE(override_rate.rate_cents,ac.teacher_rate_cents,(SELECT rate_cents FROM course_teaching_fee_rates f WHERE f.org_id=l.org_id
                 AND f.course_id=COALESCE(fc.course_id,c.course_id) AND f.effective_at<=l.starts_at
                 ORDER BY f.effective_at DESC,f.version DESC LIMIT 1)) AS custom_rate_cents,
                lt.is_substitute,count(ar.student_id) FILTER (WHERE ar.status='arrived') AS arrived_count,
                count(ls.student_id) FILTER (WHERE ls.expected) AS expected_count
            FROM effective_lesson_teachers lt JOIN lessons l ON l.org_id=lt.org_id AND l.id=lt.lesson_id
            JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
            LEFT JOIN lesson_flexible_checkins f ON f.org_id=l.org_id AND f.lesson_id=l.id
            LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
            LEFT JOIN lesson_teacher_fee_overrides override_rate ON override_rate.org_id=l.org_id
                AND override_rate.lesson_id=l.id AND override_rate.user_id=lt.user_id
            LEFT JOIN campuses cp ON cp.org_id=l.org_id AND cp.id=l.campus_id
            LEFT JOIN lesson_fee_courses fc ON fc.org_id=l.org_id AND fc.lesson_id=l.id
            JOIN roles r ON r.org_id=lt.org_id AND r.user_id=lt.user_id AND r.role='teacher'
            LEFT JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
            LEFT JOIN attendance_records ar ON ar.org_id=ls.org_id AND ar.lesson_id=ls.lesson_id
                AND ar.student_id=ls.student_id
            WHERE l.org_id=%s AND c.archived_at IS NULL AND l.state='scheduled' AND l.starts_at>=%s AND l.starts_at<%s
              AND (l.ends_at<=%s OR (f.lesson_id IS NOT NULL AND l.starts_at<=%s))
              AND (%s::text IS NULL OR lt.user_id=%s)
              AND (%s::text IS NULL OR l.campus_id=%s)
            GROUP BY lt.user_id,l.id,c.id,fc.course_id,cp.id,override_rate.rate_cents,ac.teacher_rate_cents,
                     lt.is_substitute,f.lesson_id
            ORDER BY l.starts_at,l.id''',
            (org_id, start, end, now, now, teacher_filter, teacher_filter, campus_id, campus_id)).fetchall()
        for row in rows:
            minutes, remainder = divmod(row['ends_at'] - row['starts_at'], 60)
            rate = row['custom_rate_cents']
            if rate is None and remainder == 0 and not row['flexible_checkin']:
                rate = {90: 300, 120: 450}.get(minutes)
            teacher = results[row['user_id']]
            total = None if rate is None else rate * row['arrived_count']
            if total is None:
                teacher['unrated_lessons'] += 1
            else:
                teacher['total_cents'] += total
            teacher['lessons'].append(dict(row, duration_minutes=None if row['flexible_checkin'] else minutes,
                                           rate_cents=rate, total_cents=total))
        if campus_id is not None:
            results = {key: dict(item, campus_name=None) for key, item in results.items() if item['lessons']}
        closed = now >= end and not db.execute('''SELECT 1 FROM lessons
            WHERE org_id=%s AND (%s::text IS NULL OR campus_id=%s) AND state='scheduled'
              AND starts_at>=%s AND starts_at<%s AND ends_at>%s LIMIT 1''',
            (org_id, campus_id, campus_id, start, end, now)).fetchone()
        return {'period': period, 'start': first.isoformat(), 'closed': closed,
                'end': datetime.fromtimestamp(end - 1, CHINA_TZ).date().isoformat(),
                'total_cents': sum(item['total_cents'] for item in results.values()),
                'items': list(results.values())}

    @staticmethod
    def _weekly_result(monday, now, rows):
        overall = {key: 0 for key in ('expected_count', 'arrived_count', 'leave_count',
                                      'missing_count', 'completed_lessons', 'pending_lessons')}
        classes = []
        for row in rows:
            item = dict(row)
            for key in overall:
                overall[key] += item[key]
            item['rate_percent'] = (round(item['arrived_count'] / item['expected_count'] * 100, 1)
                                    if item['expected_count'] else None)
            classes.append(item)
        overall['rate_percent'] = (round(overall['arrived_count'] / overall['expected_count'] * 100, 1)
                                   if overall['expected_count'] else None)
        start = int(datetime.combine(monday, datetime.min.time(), CHINA_TZ).timestamp())
        return {'week_start': monday.isoformat(), 'week_end': (monday + timedelta(days=6)).isoformat(),
                'timezone': 'Asia/Shanghai', 'generated_at': now, 'final_period': now >= start + 7 * 86400,
                'overall': overall, 'classes': classes}

    def teacher_weekly_report(self, token, week_start=None):
        def run(db, actor):
            self._require_kind(actor, 'user')
            if 'teacher' not in actor['roles']:
                raise Problem(403, 'teacher_required', '需要教师身份')
            monday, start = self._weekly_period(week_start)
            now = self.clock()
            rows = db.execute('''SELECT c.id AS class_id,c.name AS class_name,co.name AS course_name,
                    count(ls.student_id) FILTER (WHERE ls.expected AND l.state='scheduled' AND l.ends_at<=%s) AS expected_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='arrived' AND l.state='scheduled' AND l.ends_at<=%s) AS arrived_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='leave' AND l.state='scheduled' AND l.ends_at<=%s) AS leave_count,
                    count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='missing' AND l.state='scheduled' AND l.ends_at<=%s) AS missing_count,
                    count(DISTINCT l.id) FILTER (WHERE l.state='scheduled' AND l.ends_at<=%s) AS completed_lessons,
                    count(DISTINCT l.id) FILTER (WHERE l.state='scheduled' AND l.ends_at>%s) AS pending_lessons
                FROM effective_lesson_teachers lt
                JOIN lessons l ON l.org_id=lt.org_id AND l.id=lt.lesson_id
                LEFT JOIN teacher_classes tc ON tc.org_id=lt.org_id AND tc.user_id=lt.user_id AND tc.class_id=l.class_id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                LEFT JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
                LEFT JOIN attendance_records ar ON ar.org_id=ls.org_id
                    AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
                WHERE lt.org_id=%s AND lt.user_id=%s AND c.archived_at IS NULL AND l.starts_at>=%s AND l.starts_at<%s
                  AND (lt.is_substitute OR tc.class_id IS NOT NULL OR EXISTS (SELECT 1 FROM lesson_teachers retained
                      WHERE retained.org_id=lt.org_id AND retained.lesson_id=lt.lesson_id
                        AND retained.user_id=lt.user_id AND retained.handover_retained))
                GROUP BY c.id,co.id ORDER BY c.name,c.id''',
                (now, now, now, now, now, now, actor['org_id'], actor['id'], start, start + 7 * 86400)).fetchall()
            return self._weekly_result(monday, now, rows)
        return self.command(token, 'user', run)

    def _admin_weekly_report_data(self, db, org_id, monday, start, now, campus_id=None):
        rows = db.execute('''SELECT c.id AS class_id,c.name AS class_name,co.name AS course_name,
                count(ls.student_id) FILTER (WHERE ls.expected AND l.state='scheduled' AND l.ends_at<=%s) AS expected_count,
                count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='arrived' AND l.state='scheduled' AND l.ends_at<=%s) AS arrived_count,
                count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='leave' AND l.state='scheduled' AND l.ends_at<=%s) AS leave_count,
                count(ls.student_id) FILTER (WHERE ls.expected AND ar.status='missing' AND l.state='scheduled' AND l.ends_at<=%s) AS missing_count,
                count(DISTINCT l.id) FILTER (WHERE l.state='scheduled' AND l.ends_at<=%s) AS completed_lessons,
                count(DISTINCT l.id) FILTER (WHERE l.state='scheduled' AND l.ends_at>%s) AS pending_lessons
            FROM lessons l
            JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
            JOIN courses co ON co.org_id=l.org_id AND co.id=c.course_id
            LEFT JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
            LEFT JOIN attendance_records ar ON ar.org_id=ls.org_id
                AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
            WHERE l.org_id=%s AND c.archived_at IS NULL AND l.starts_at>=%s AND l.starts_at<%s
              AND (%s::text IS NULL OR l.campus_id=%s)
            GROUP BY c.id,co.id ORDER BY c.name,c.id''',
            (now, now, now, now, now, now, org_id, start, start + 7 * 86400, campus_id, campus_id)).fetchall()
        return self._weekly_result(monday, now, rows)

    def admin_weekly_report(self, token, week_start=None):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            monday, start = self._weekly_period(week_start)
            return self._admin_weekly_report_data(db, actor['org_id'], monday, start, self.clock(), actor.get('campus_id'))
        return self.command(token, 'user', run)

    @staticmethod
    def _monthly_detail_rows(db, live, history, kind, *, limit, page=0, query='', order='', missing=False):
        # Snapshots and live pages share the same sources, filters and business dates.
        if kind == 'enrollment':
            source = '''
            SELECT e.id,e.student_id,s.name AS student_name,e.class_id,
                c.name AS class_name,e.occurred_at,e.source_ref,u.display_name AS actor_name,
                recommend.display_name AS recommended_teacher_name,trial.display_name AS trial_teacher_name,
                FALSE AS historical,FALSE AS month_only,NULL::text AS occurred_on,ep.amount_cents,
                ob.units AS opening_units,e.gifted_units,ep.paid_on::text AS paid_on
            FROM enrollment_records e LEFT JOIN enrollment_payments ep ON ep.enrollment_id=e.id
            JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id
            JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
            JOIN users u ON u.org_id=e.org_id AND u.id=e.actor_id
            LEFT JOIN opening_balances ob ON ob.org_id=e.org_id AND ob.student_id=e.student_id AND ob.review_ref=e.source_ref
            LEFT JOIN users recommend ON recommend.org_id=e.org_id AND recommend.id=e.recommended_teacher_id
            LEFT JOIN users trial ON trial.org_id=e.org_id AND trial.id=e.trial_teacher_id
            WHERE e.org_id=%s AND e.occurred_at>=%s AND e.occurred_at<%s
              AND (%s::text IS NULL OR c.campus_id=%s)
            UNION ALL
            SELECT h.id,h.student_id,h.student_name,NULL,h.course_name,
                extract(epoch FROM h.occurred_on::timestamp AT TIME ZONE INTERVAL '+08:00')::bigint,
                NULL,NULL,h.recommended_teacher,h.trial_teacher,TRUE,h.month_only,h.occurred_on::text,h.amount_cents,NULL,NULL,NULL
            FROM workbench_historical_registrations h
            WHERE h.org_id=%s AND h.occurred_on>=%s AND h.occurred_on<%s AND h.kind='enrollment'
              AND (%s::text IS NULL OR h.campus_id=%s)
        '''
            fields = 'student_name,class_name,recommended_teacher_name,trial_teacher_name,actor_name,source_ref'
        elif kind == 'renewal':
            source = f'''
            SELECT r.id,r.student_id,s.name AS student_name,
                r.course_id,co.name AS course_name,r.units_added,r.amount_cents,r.unit_price_cents,
                {RENEWAL_REPORT_TIME} AS occurred_at,r.source_ref,r.reason,u.display_name AS actor_name,followup.display_name AS followup_teacher_name,
                FALSE AS historical,FALSE AS month_only,NULL::text AS occurred_on,{RENEWAL_DETAIL_GIFTS} AS gifted_units,r.paid_on::text AS paid_on
            FROM {RENEWAL_DETAIL_SOURCE}
            JOIN students s ON s.org_id=r.org_id AND s.id=r.student_id
            JOIN courses co ON co.org_id=r.org_id AND co.id=r.course_id
            JOIN users u ON u.org_id=r.org_id AND u.id=r.actor_id
            LEFT JOIN users followup ON followup.org_id=r.org_id AND followup.id=r.followup_teacher_id
            WHERE r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s
              AND (%s::text IS NULL OR r.campus_id=%s)
            UNION ALL
            SELECT h.id,h.student_id,h.student_name,NULL,h.course_name,NULL,h.amount_cents,NULL,
                extract(epoch FROM h.occurred_on::timestamp AT TIME ZONE INTERVAL '+08:00')::bigint,
                NULL,NULL,NULL,h.followup_teacher,TRUE,h.month_only,h.occurred_on::text,NULL,NULL
            FROM workbench_historical_registrations h
            WHERE h.org_id=%s AND h.occurred_on>=%s AND h.occurred_on<%s AND h.kind='renewal'
              AND (%s::text IS NULL OR h.campus_id=%s)
        '''
            fields = 'student_name,course_name,followup_teacher_name,actor_name,source_ref'
        else:
            raise Problem(422, 'invalid_detail_kind', '请选择招新或续费明细')
        ordering = {'': '', 'date': 'month_only,occurred_at DESC,', 'name': 'student_name,',
                    'amount': 'amount_cents DESC NULLS LAST,'}
        if order not in ordering or (missing and kind != 'enrollment'):
            raise Problem(422, 'invalid_detail_filter', '请核对明细筛选条件')
        conditions, params = [], [*live, *history]
        if missing:
            conditions.append('amount_cents IS NULL')
        if query.strip():
            conditions.append(f"strpos(lower(concat_ws(chr(31),{fields})),lower(%s))>0")
            params.append(query.strip())
        where = ' WHERE ' + ' AND '.join(conditions) if conditions else ''
        # A page request includes the matched count. The initial report already has full totals.
        count = ',count(*) OVER () AS matched' if page else ''
        return db.execute(f'''SELECT records.*{count} FROM ({source}) records{where}
            ORDER BY {ordering[order]}occurred_at,id,historical LIMIT %s OFFSET %s''',
            (*params, limit, max(0, page-1)*limit)).fetchall()

    def admin_monthly_details(self, token, month, kind, page=1, query='', order='', missing=False):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            selected, start, end = self._monthly_period(month)
            after = (selected.replace(day=28) + timedelta(days=4)).replace(day=1)
            org, campus = actor['org_id'], actor.get('campus_id')
            live = (org, start, end, campus, campus)
            history = (org, selected, after, campus, campus)
            def read(number):
                return self._monthly_detail_rows(db, live, history, kind, limit=20, page=number,
                                                 query=query, order=order, missing=missing)
            number = page
            rows = read(number)
            if not rows and number > 1:
                # Someone may have completed the last pending receipt while the page was open.
                number, rows = 1, read(1)
            total = rows[0]['matched'] if rows else 0
            for row in rows:
                del row['matched']
            return dict(month=month, kind=kind, page=number, total=total, items=rows)
        return self.command(token, 'user', run)

    def _monthly_report_data(self, db, org_id, selected, start, end, now, campus_id=None, *, detail_limit=1000):
        next_month = (selected.replace(day=28) + timedelta(days=4)).replace(day=1)
        live = (org_id, start, end, campus_id, campus_id)
        history = (org_id, selected, next_month, campus_id, campus_id)
        enrolled = db.execute('''WITH registrations AS (
            SELECT ep.amount_cents FROM enrollment_records e LEFT JOIN enrollment_payments ep ON ep.enrollment_id=e.id
            JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
            WHERE e.org_id=%s AND e.occurred_at>=%s AND e.occurred_at<%s
              AND (%s::text IS NULL OR c.campus_id=%s)
            UNION ALL
            SELECT amount_cents FROM workbench_historical_registrations
            WHERE org_id=%s AND occurred_on>=%s AND occurred_on<%s AND kind='enrollment'
              AND (%s::text IS NULL OR campus_id=%s)
        )
        SELECT count(*) AS new_students,coalesce(sum(amount_cents),0) AS enrollment_amount_cents,
               count(*) FILTER(WHERE amount_cents IS NULL) AS unrecorded_enrollment_amounts
        FROM registrations''', (*live, *history)).fetchone()
        renewed = db.execute(f'''WITH payments AS (
            SELECT r.student_id AS student_key,r.units_added,r.amount_cents FROM {RENEWAL_REPORT_SOURCE}
            WHERE r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s AND (%s::text IS NULL OR r.campus_id=%s)
            UNION ALL
            SELECT coalesce(student_id,'history:'||campus_id||':'||student_name),NULL::integer,amount_cents
            FROM workbench_historical_registrations
            WHERE org_id=%s AND occurred_on>=%s AND occurred_on<%s AND kind='renewal'
              AND (%s::text IS NULL OR campus_id=%s)
        )
        SELECT count(DISTINCT student_key) AS renewal_students,count(*) AS renewal_events,
               coalesce(sum(units_added),0) AS renewal_units,coalesce(sum(amount_cents),0) AS renewal_amount_cents,
               count(*) FILTER(WHERE units_added IS NULL) AS unrecorded_renewal_units
        FROM payments''', (*live, *history)).fetchone()
        enrollments = self._monthly_detail_rows(db, live, history, 'enrollment', limit=detail_limit+1)
        renewals = self._monthly_detail_rows(db, live, history, 'renewal', limit=detail_limit+1)
        truncated = len(enrollments) > detail_limit or len(renewals) > detail_limit
        unrecorded_units = renewed.pop('unrecorded_renewal_units')
        overall = {'new_students': enrolled['new_students'], **renewed}
        return {'campus_id': campus_id, 'month': selected.strftime('%Y-%m'), 'month_start': selected.isoformat(),
                'month_end': (next_month - timedelta(days=1)).isoformat(),
                'timezone': 'Asia/Shanghai', 'generated_at': now, 'final_period': now >= end,
                'overall': overall,
                'refunds': self._refund_rows(db,org_id,campus_id,start,end),
                'receipts': {'enrollment_amount_cents': enrolled['enrollment_amount_cents'],
                             'unrecorded_enrollment_amounts': enrolled['unrecorded_enrollment_amounts'],
                             'unrecorded_renewal_units': unrecorded_units},
                'enrollments': [dict(row) for row in enrollments[:detail_limit]],
                'renewals': [dict(row) for row in renewals[:detail_limit]], 'details_truncated': truncated}

    def owner_campus_overview(self, token):
        def run(db, actor):
            if 'owner' not in actor['roles']:
                raise Problem(403,'owner_required','需要老板身份')
            org, now = actor['org_id'], self.clock()
            current, start, end = self._monthly_period(None)
            previous, prior, _ = self._monthly_period((current-timedelta(days=1)).strftime('%Y-%m'))
            after = (current.replace(day=28)+timedelta(days=4)).replace(day=1)
            # Keep campus totals independent of teacher counts, including joint lessons.
            rows = db.execute(f"""WITH sales AS (
                SELECT c.campus_id,e.occurred_at>=%s AS current_period,'enrollment' AS kind,ep.amount_cents
                FROM enrollment_records e JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                LEFT JOIN enrollment_payments ep ON ep.enrollment_id=e.id
                WHERE e.org_id=%s AND e.occurred_at>=%s AND e.occurred_at<%s
                UNION ALL
                SELECT r.campus_id,{RENEWAL_REPORT_TIME}>=%s,'renewal',r.amount_cents FROM {RENEWAL_REPORT_SOURCE}
                WHERE r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s
                UNION ALL
                SELECT campus_id,occurred_on>=%s,kind,amount_cents FROM workbench_historical_registrations
                WHERE org_id=%s AND occurred_on>=%s AND occurred_on<%s
            ), payments AS (
                SELECT campus_id,current_period,sum(amount_cents) FILTER(WHERE kind='enrollment') AS enrolled,
                    sum(amount_cents) FILTER(WHERE kind='renewal') AS renewed,
                    count(*) FILTER(WHERE amount_cents IS NULL) AS unknown
                FROM sales GROUP BY campus_id,current_period
            ), attendance AS (
                SELECT l.campus_id,l.starts_at>=%s AS current_period,count(*) AS expected,
                    count(*) FILTER(WHERE ar.status='arrived') AS arrived
                FROM lessons l JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id AND ls.expected
                LEFT JOIN attendance_records ar ON ar.org_id=l.org_id AND ar.lesson_id=l.id AND ar.student_id=ls.student_id
                WHERE l.org_id=%s AND l.starts_at>=%s AND l.starts_at<%s AND l.ends_at<=%s AND l.state='scheduled'
                GROUP BY l.campus_id,current_period
            ), sites AS (
                SELECT id,name FROM campuses WHERE org_id=%s
                UNION ALL SELECT NULL,'未分配校区' WHERE EXISTS (SELECT 1 FROM sales WHERE campus_id IS NULL)
                    OR EXISTS (SELECT 1 FROM attendance WHERE campus_id IS NULL)
            )
            SELECT c.name,c.id,v.current_period,coalesce(p.enrolled,0) AS enrolled,coalesce(p.renewed,0) AS renewed,
                coalesce(p.unknown,0) AS unknown,coalesce(a.arrived,0) AS arrived,coalesce(a.expected,0) AS expected
            FROM sites c CROSS JOIN (VALUES(TRUE),(FALSE)) v(current_period)
            LEFT JOIN payments p ON p.campus_id IS NOT DISTINCT FROM c.id AND p.current_period=v.current_period
            LEFT JOIN attendance a ON a.campus_id IS NOT DISTINCT FROM c.id AND a.current_period=v.current_period
            ORDER BY c.name,c.id,v.current_period DESC""",
                (start,org,prior,end,start,org,prior,end,current,org,previous,after,start,org,prior,end,now,org)).fetchall()
            return {'month':current.strftime('%Y-%m'),'previous':previous.strftime('%Y-%m'),'items':rows}
        return self.command(token,'user',run)

    def admin_monthly_report(self, token, month=None, *, compact=False):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            selected, start, end = self._monthly_period(month)
            return self._monthly_report_data(db, actor['org_id'], selected, start, end, self.clock(),
                                             actor.get('campus_id'), detail_limit=20 if compact else 1000)
        return self.command(token, 'user', run)


    def _normalize_report_period(self, kind, period_start):
        if kind == 'weekly':
            return self._weekly_period(period_start)[0].isoformat()
        if kind == 'monthly':
            return self._monthly_period(period_start)[0].strftime('%Y-%m')
        raise Problem(422, 'invalid_report_kind', '报表类型仅支持 weekly 或 monthly')

    def _report_payload(self, db, org_id, kind, period_start, now):
        if kind == 'weekly':
            monday, start = self._weekly_period(period_start)
            return self._admin_weekly_report_data(db, org_id, monday, start, now)
        if kind == 'monthly':
            selected, start, end = self._monthly_period(period_start)
            return self._monthly_report_data(db, org_id, selected, start, end, now)
        raise Problem(422, 'invalid_report_kind', '报表类型仅支持 weekly 或 monthly')

    @staticmethod
    def _report_metadata(row):
        return {'id': row['id'], 'kind': row['kind'], 'period_start': row['period_start'],
                'version': row['version'], 'status': row['status'], 'error': row['error'],
                'requested_by': row['requested_by'], 'requested_by_name': row.get('requested_by_name'),
                'request_source': 'manual' if row['requested_by'] else 'automatic',
                'final_period': row.get('final_period'), 'created_at': row['created_at'],
                'completed_at': row['completed_at']}

    @staticmethod
    def _report_row(db, org_id, run_id):
        return db.execute('''SELECT r.*,u.display_name AS requested_by_name,
                (r.payload->>'final_period')::boolean AS final_period
            FROM report_runs r LEFT JOIN users u ON u.org_id=r.org_id AND u.id=r.requested_by
            WHERE r.org_id=%s AND r.id=%s''', (org_id, run_id)).fetchone()

    def admin_report_runs(self, token, kind, period_start):
        def run(db, actor):
            self._require_admin(actor, read_only=True)
            period = self._normalize_report_period(kind, period_start)
            rows = db.execute('''SELECT r.id,r.kind,r.period_start,r.version,r.status,r.error,
                    r.requested_by,u.display_name AS requested_by_name,r.created_at,r.completed_at,
                    (r.payload->>'final_period')::boolean AS final_period
                FROM report_runs r LEFT JOIN users u ON u.org_id=r.org_id AND u.id=r.requested_by
                WHERE r.org_id=%s AND r.kind=%s AND r.period_start=%s
                ORDER BY r.version DESC''', (actor['org_id'], kind, period)).fetchall()
            return {'kind': kind, 'period_start': period,
                    'items': [self._report_metadata(row) for row in rows]}
        return self.command(token, 'user', run)

    def admin_report_run(self, token, run_id):
        def run(db, actor):
            self._require_admin(actor, read_only=True)
            row = self._report_row(db, actor['org_id'], run_id)
            if not row:
                raise Problem(404, 'report_missing', '未找到该报表版本')
            return {'run': self._report_metadata(row), 'payload': row['payload']}
        return self.command(token, 'user', run)

    def _validate_report_period_not_future(self, kind, period_start):
        today = datetime.fromtimestamp(self.clock(), CHINA_TZ).date()
        current = (today - timedelta(days=today.weekday())).isoformat() if kind == 'weekly' else today.strftime('%Y-%m')
        if period_start > current:
            raise Problem(422, 'report_period_future', '不能生成尚未开始的报表周期')

    @staticmethod
    def _session_report_lock(db, key, unlock=False):
        function = 'pg_advisory_unlock' if unlock else 'pg_advisory_lock'
        db.execute('SELECT ' + function + '(hashtextextended(%s,0))', (key,))

    def _generate_report(self, kind, period_start, *, token=None, reference=None, digest=None,
                         retry_run_id=None, automatic=False, org_id=None):
        """Persist running, then complete/failed in separate transactions.

        Session locks cover the whole multi-transaction operation. Therefore an
        identical retry waits for the original receipt, and concurrent generators
        cannot allocate the same period version.
        """
        locks = []
        with self.connect() as connection:
            try:
                with connection.transaction():
                    if automatic:
                        actor = {'kind': 'system', 'id': None, 'org_id': org_id}
                    else:
                        actor = self.authenticate(connection, token, 'user')
                        self._require_admin(actor)
                if not automatic:
                    command_key = json.dumps([actor['org_id'], actor['kind'], actor['id'], reference],
                                             ensure_ascii=True, separators=(',', ':'))
                    with connection.transaction():
                        self._session_report_lock(connection, command_key)
                    locks.append(command_key)
                with connection.transaction():
                    if not automatic:
                        actor = self.authenticate(connection, token, 'user')
                        self._require_admin(actor)
                        prior = self._prior(connection, actor, reference, digest)
                        if prior:
                            return prior
                    if retry_run_id is not None:
                        previous = connection.execute('''SELECT * FROM report_runs
                            WHERE org_id=%s AND id=%s FOR UPDATE''',
                            (actor['org_id'], retry_run_id)).fetchone()
                        if not previous:
                            raise Problem(404, 'report_missing', '未找到待重试的报表版本')
                        if previous['status'] != 'failed':
                            raise Problem(409, 'report_retry_conflict', '仅失败的报表版本可以重试')
                        kind, period_start = previous['kind'], previous['period_start']
                    period_start = self._normalize_report_period(kind, period_start)
                    self._validate_report_period_not_future(kind, period_start)
                period_key = json.dumps(['report', actor['org_id'], kind, period_start],
                                        ensure_ascii=True, separators=(',', ':'))
                with connection.transaction():
                    self._session_report_lock(connection, period_key)
                locks.append(period_key)
                now = self.clock()
                with connection.transaction():
                    latest = connection.execute('''SELECT * FROM report_runs
                        WHERE org_id=%s AND kind=%s AND period_start=%s
                        ORDER BY version DESC LIMIT 1''',
                        (actor['org_id'], kind, period_start)).fetchone()
                    if automatic and latest and latest['status'] in {'complete', 'running'}:
                        row = self._report_row(connection, actor['org_id'], latest['id'])
                        return {'accepted': False, 'duplicate': True, 'skipped': True,
                                'run': self._report_metadata(row), 'payload': None,
                                'retryable': False, 'audited': False}
                    if latest and latest['status'] == 'running':
                        raise Problem(409, 'report_running', '该周期已有报表正在生成，请稍后刷新')
                    run_id = uid()
                    version = latest['version'] + 1 if latest else 1
                    connection.execute('''INSERT INTO report_runs
                        (id,org_id,kind,period_start,version,status,payload,error,requested_by,created_at,completed_at)
                        VALUES(%s,%s,%s,%s,%s,'running',NULL,NULL,%s,%s,NULL)''',
                        (run_id, actor['org_id'], kind, period_start, version,
                         None if automatic else actor['id'], now))
                try:
                    with connection.transaction():
                        payload = self._report_payload(connection, actor['org_id'], kind,
                                                       period_start, self.clock())
                    with connection.transaction():
                        completed_at = self.clock()
                        connection.execute('''UPDATE report_runs SET status='complete',payload=%s,
                            error=NULL,completed_at=%s WHERE org_id=%s AND id=%s AND status='running' ''',
                            (Jsonb(payload), completed_at, actor['org_id'], run_id))
                        row = self._report_row(connection, actor['org_id'], run_id)
                        response = {'accepted': True, 'duplicate': False, 'skipped': False,
                                    'run': self._report_metadata(row), 'payload': payload,
                                    'retryable': False, 'audited': True}
                        self._audit(connection, actor,
                                    'report_generation_succeeded' if automatic else 'admin_report_generation_succeeded',
                                    run_id, {'kind': kind, 'period_start': period_start, 'version': version,
                                             'source': 'automatic' if automatic else 'manual',
                                             'retry_of': retry_run_id}, completed_at)
                        if not automatic:
                            self._save_command(connection, actor, reference, digest, response, completed_at)
                    return response
                except Exception:
                    # The failed run is committed independently of the aborted calculation.
                    with connection.transaction():
                        completed_at = self.clock()
                        connection.execute('''UPDATE report_runs SET status='failed',payload=NULL,
                            error='report_generation_failed',completed_at=%s
                            WHERE org_id=%s AND id=%s AND status='running' ''',
                            (completed_at, actor['org_id'], run_id))
                        row = self._report_row(connection, actor['org_id'], run_id)
                        response = {'accepted': True, 'duplicate': False, 'skipped': False,
                                    'run': self._report_metadata(row), 'payload': None,
                                    'retryable': True, 'audited': True}
                        self._audit(connection, actor,
                                    'report_generation_failed' if automatic else 'admin_report_generation_failed',
                                    run_id, {'kind': kind, 'period_start': period_start, 'version': version,
                                             'source': 'automatic' if automatic else 'manual',
                                             'retry_of': retry_run_id, 'error': 'report_generation_failed'}, completed_at)
                        if not automatic:
                            self._save_command(connection, actor, reference, digest, response, completed_at)
                    return response
            finally:
                for key in reversed(locks):
                    try:
                        with connection.transaction():
                            self._session_report_lock(connection, key, True)
                    except Exception:
                        # Closing the connection also releases every session lock.
                        pass

    def admin_generate_report(self, token, data):
        digest = canonical_digest('admin_generate_report', data)
        return self._generate_report(data['kind'], data['period_start'], token=token,
                                     reference=data['command_ref'], digest=digest)

    def admin_retry_report(self, token, run_id, data):
        digest = canonical_digest('admin_retry_report', {'run_id': run_id, **data})
        return self._generate_report(None, None, token=token, reference=data['command_ref'],
                                     digest=digest, retry_run_id=run_id)

    def generate_automatic_report(self, org_id, kind, period_start):
        return self._generate_report(kind, period_start, automatic=True, org_id=org_id)

    def teacher_lesson(self, token, lesson_id):
        def run(db, actor):
            lesson = db.execute('''SELECT l.*,c.name AS class_name,EXISTS(SELECT 1 FROM annual_program_classes ac
                JOIN lesson_charge_rules r ON r.org_id=l.org_id AND r.lesson_id=l.id AND r.charge_units=0
                WHERE ac.org_id=l.org_id AND ac.class_id=l.class_id) AS annual_fee_class,
                EXISTS(SELECT 1 FROM lesson_flexible_checkins f WHERE f.org_id=l.org_id AND f.lesson_id=l.id)
                    AS flexible_checkin
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                WHERE l.org_id=%s AND l.id=%s AND c.archived_at IS NULL''',
                                (actor['org_id'], lesson_id)).fetchone()
            if not lesson:
                raise Problem(404, 'lesson_missing', '未找到课堂')
            self._teacher_lesson_allowed(db, actor, lesson_id, lesson['class_id'])
            students = db.execute('''SELECT ls.student_id,s.name,s.active AS student_active,ls.expected,ls.charge_units,
                    ar.status,ar.revision AS attendance_revision,sb.units AS balance_units,
                    sb.revision AS balance_revision,fp.id IS NOT NULL AS face_registered,
                    s.active AND fp.avatar_consent_ref IS NOT NULL AND fp.avatar_ciphertext IS NOT NULL AS face_avatar,
                    fp.avatar_consent_ref IS NOT NULL AS avatar_allowed,
                    tl.id AS temporary_target_id,outbound_class.name AS temporary_transfer_to,inbound_class.name AS temporary_transfer_from,
                    tl.starts_at AS temporary_target_starts_at,tl.ends_at AS temporary_target_ends_at,
                    tl.state AS temporary_target_state,
                    tf.lesson_id IS NOT NULL AS temporary_target_flexible,
                    COALESCE(ta.status='missing' AND ta.revision=0 AND ta.last_event_id IS NULL
                        AND NOT EXISTS(SELECT 1 FROM student_class_enrollments te WHERE te.org_id=tl.org_id
                            AND te.class_id=tl.class_id AND te.student_id=ls.student_id AND te.left_at IS NULL),
                        FALSE) AS temporary_target_can_undo,
                    EXISTS(SELECT 1 FROM student_class_enrollments e WHERE e.org_id=ls.org_id
                        AND e.class_id=ls.class_id AND e.student_id=ls.student_id AND e.left_at IS NULL) AS enrolled_in_class,
                    s.active AND EXISTS(SELECT 1 FROM student_class_enrollments e
                        JOIN teacher_classes t ON t.org_id=e.org_id AND t.class_id=e.class_id AND t.user_id=%s
                        WHERE e.org_id=ls.org_id AND e.student_id=ls.student_id AND e.class_id=ls.class_id
                          AND e.left_at IS NULL) AS in_current_class
                FROM lesson_students ls JOIN students s ON s.org_id=ls.org_id AND s.id=ls.student_id
                JOIN attendance_records ar ON ar.org_id=ls.org_id AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
                LEFT JOIN student_balances sb ON sb.org_id=ls.org_id AND sb.student_id=ls.student_id
                LEFT JOIN face_profiles fp ON fp.org_id=ls.org_id AND fp.student_id=ls.student_id AND fp.active
                LEFT JOIN lesson_student_temporary_transfers outbound ON outbound.org_id=ls.org_id
                    AND outbound.source_lesson_id=ls.lesson_id AND outbound.student_id=ls.student_id
                LEFT JOIN lessons tl ON tl.org_id=outbound.org_id AND tl.id=outbound.target_lesson_id
                LEFT JOIN lesson_flexible_checkins tf ON tf.org_id=tl.org_id AND tf.lesson_id=tl.id
                LEFT JOIN classes outbound_class ON outbound_class.org_id=tl.org_id AND outbound_class.id=tl.class_id
                LEFT JOIN attendance_records ta ON ta.org_id=tl.org_id AND ta.lesson_id=tl.id AND ta.student_id=ls.student_id
                LEFT JOIN lesson_student_temporary_transfers inbound ON inbound.org_id=ls.org_id
                    AND inbound.target_lesson_id=ls.lesson_id AND inbound.student_id=ls.student_id
                LEFT JOIN lessons sl ON sl.org_id=inbound.org_id AND sl.id=inbound.source_lesson_id
                LEFT JOIN classes inbound_class ON inbound_class.org_id=sl.org_id AND inbound_class.id=sl.class_id
                WHERE ls.org_id=%s AND ls.lesson_id=%s ORDER BY s.name,s.id''',
                (actor['id'], actor['org_id'], lesson_id)).fetchall()
            opens_at, closes_at = self._teacher_checkin_window(lesson)
            return {'lesson': dict(lesson, checkin_opens_at=opens_at, checkin_closes_at=closes_at, server_now=self.clock()),
                    'students': [dict(row) for row in students]}
        return self.command(token, 'user', run)

    def admin_avatar_consent(self, token, student_id, data=None):
        def run(db, actor):
            self._require_campus_administrator(actor)
            self._scope_student_write(db, actor, student_id)
            profile = db.execute('''SELECT f.id AS profile_id,f.avatar_revision AS revision,
                    f.avatar_consent_ref AS reference,f.avatar_ciphertext IS NOT NULL AS stored
                FROM face_profiles f JOIN students s ON s.org_id=f.org_id AND s.id=f.student_id
                WHERE f.org_id=%s AND f.student_id=%s AND f.active AND s.archived_at IS NULL
                FOR UPDATE OF f''', (actor['org_id'], student_id)).fetchone()
            if not profile:
                raise Problem(404, 'face_profile_missing', '暂无有效人脸档案，请刷新名单')
            if data is None:
                return profile
            if profile['profile_id'] != data['profile_id'] or profile['revision'] != data['revision']:
                raise Problem(409, 'avatar_consent_changed', '档案或授权已变更，请重新打开确认')
            grant = data['action'] == 'grant'
            ref = data.get('reference','').strip() if grant else None
            if grant and not ref:
                raise Problem(422, 'avatar_consent_required', '请登记单独保存名单头像的授权凭证编号')
            db.execute('''UPDATE face_profiles SET avatar_consent_ref=%s,avatar_revision=avatar_revision+1,
                    avatar_ciphertext=CASE WHEN %s AND avatar_consent_ref IS NOT NULL THEN avatar_ciphertext ELSE NULL END
                WHERE org_id=%s AND id=%s''', (ref, grant, actor['org_id'], profile['profile_id']))
            self._audit(db, actor, 'student_avatar_consent', profile['profile_id'],
                        {'student_id':student_id, 'action':data['action'], 'revision':profile['revision']+1}, self.clock())
            return {'enabled': grant}
        return self.command(token, 'user', run)

    def student_face_avatar(self, token, student_id, *, lesson_id=None, class_id=None):
        def run(db, actor):
            org_id = actor['org_id']
            if 'owner' in actor['roles']:
                raise Problem(403, 'avatar_forbidden', '当前身份不可查看学生头像')
            teacher_only = 'teacher' in actor['roles'] and not {'admin', 'campus_admin'} & actor['roles']
            if lesson_id is not None:
                if teacher_only:
                    lesson = db.execute('''SELECT class_id FROM lessons WHERE org_id=%s AND id=%s''',
                                        (org_id, lesson_id)).fetchone()
                    if not lesson:
                        raise Problem(404, 'lesson_missing', '未找到课堂')
                    self._teacher_lesson_allowed(db, actor, lesson_id, lesson['class_id'])
                else:
                    self._require_campus_operations(actor, read_only=True)
                    self._scope_record(db, actor, 'lessons', lesson_id)
                allowed = db.execute('''SELECT 1 FROM lesson_students WHERE org_id=%s AND lesson_id=%s
                    AND student_id=%s''', (org_id, lesson_id, student_id)).fetchone()
            elif class_id is not None:
                self._require_teacher(actor)
                allowed = self._teacher_student(db, actor, student_id, class_id)
            else:
                self._require_campus_operations(actor, read_only=True)
                campus_id = actor.get('campus_id')
                allowed = campus_id is None or db.execute('''SELECT 1 FROM student_class_enrollments e
                    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                    WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL AND c.campus_id=%s''',
                    (org_id, student_id, campus_id)).fetchone()
            if allowed:
                row = db.execute('''SELECT f.id,f.avatar_ciphertext FROM face_profiles f
                    JOIN students s ON s.org_id=f.org_id AND s.id=f.student_id AND s.active AND s.archived_at IS NULL
                    WHERE f.org_id=%s AND f.student_id=%s AND f.active AND f.avatar_consent_ref IS NOT NULL AND f.avatar_ciphertext IS NOT NULL''',
                    (org_id, student_id)).fetchone()
                if row:
                    return FaceCipher(self.face_key).decrypt_avatar(org_id, student_id, row['id'], row['avatar_ciphertext'])
            raise Problem(404, 'student_avatar_missing', '暂无学生头像')
        return self.command(token, 'user', run)

    def _write_student_face_profile(self, db, actor, student, data, *, lesson_id=None, class_id=None):
        org_id, student_id = actor['org_id'], student['id']
        consent_ref = data['consent_ref'].strip()
        if not consent_ref:
            raise Problem(422, 'face_consent_required', '请填写监护人授权凭证')
        if data['model_version'] != FACE_MODEL:
            raise Problem(409, 'face_model_mismatch', '人脸模型版本不一致，请刷新页面后重新采集')
        frames = validate_frames(data['descriptors'])
        cipher = FaceCipher(self.face_key)
        now = self.clock()
        retired = 0
        teacher_enrollment = lesson_id is not None or class_id is not None
        if not teacher_enrollment:
            retired = db.execute('''UPDATE face_profiles SET active=FALSE,retired_at=%s,avatar_ciphertext=NULL
                WHERE org_id=%s AND student_id=%s AND active=TRUE''', (now, org_id, student_id)).rowcount
        elif db.execute('SELECT 1 FROM face_profiles WHERE org_id=%s AND student_id=%s AND active',
                        (org_id, student_id)).fetchone():
            message = '该学生已有档案，请刷新后继续人脸签到' if lesson_id else '该学生已录入人脸'
            raise Problem(409, 'face_profile_exists', message)
        profile_id = uid()
        encrypted = cipher.encrypt(org_id, student_id, frames, secrets.token_bytes(12))
        db.execute('''INSERT INTO face_profiles
            (id,org_id,student_id,model_version,descriptor_ciphertext,consent_ref,active,created_at,retired_at)
            VALUES(%s,%s,%s,%s,%s,%s,TRUE,%s,NULL)''',
            (profile_id, org_id, student_id, FACE_MODEL, encrypted, consent_ref, now))
        detail = {'student_id': student_id, 'model_version': FACE_MODEL, 'sample_count': len(frames),
                  'consent_ref': consent_ref, 'replaced_profiles': retired}
        action = 'teacher_face_profile_saved' if teacher_enrollment else 'admin_face_profile_saved'
        if lesson_id is not None:
            detail['lesson_id'] = lesson_id
        if class_id is not None:
            detail['class_id'] = class_id
        self._audit(db, actor, action, profile_id, detail, now)
        return {'profile_id': profile_id, 'student_id': student_id, 'student_name': student['name'],
                'model_version': FACE_MODEL, 'sample_count': len(frames), 'active': True,
                'replaced_profiles': retired, 'duplicate': False}

    def admin_face_profile(self, token, student_id, data):
        reference = data['command_ref']
        payload = dict(data, student_id=student_id)
        digest = canonical_digest('admin_face_profile', payload)
        def run(db, actor):
            self._require_campus_operations(actor)
            self._scope_student_write(db, actor, student_id)
            self._lock_command(db, actor, reference)
            student = db.execute('''SELECT id,name FROM students
                WHERE org_id=%s AND id=%s AND active=TRUE FOR NO KEY UPDATE''',
                (actor['org_id'], student_id)).fetchone()
            if not student:
                raise Problem(404, 'student_missing', '未找到在读学生')
            # Authorization and student existence are rechecked even for retries.
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            response = self._write_student_face_profile(db, actor, student, data)
            self._save_command(db, actor, reference, digest, response, self.clock())
            return response
        return self.command(token, 'user', run)

    def teacher_roster_face_profile(self, token, student_id, data):
        reference = data['command_ref']
        digest = canonical_digest('teacher_roster_face_profile', dict(data, student_id=student_id))
        class_id = data['class_id']

        def run(db, actor):
            self._require_teacher(actor)
            if class_id not in self.teacher_roster_face_classes:
                raise Problem(403, 'teacher_roster_face_closed', '该班级暂未开放名册人脸录入')
            self._lock_command(db, actor, reference)
            student = self._teacher_student(db, actor, student_id, class_id, lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if data.get('identity_confirmed') is not True:
                raise Problem(422, 'face_identity_required', '请核验学生本人及监护人授权')
            response = self._write_student_face_profile(db, actor, student, data, class_id=class_id)
            self._save_command(db, actor, reference, digest, response, self.clock())
            return response
        return self.command(token, 'user', run)

    def _teacher_face_target(self, db, actor, lesson_id, student_id):
        lesson = db.execute('''SELECT l.*,EXISTS(SELECT 1 FROM lesson_flexible_checkins f
                WHERE f.org_id=l.org_id AND f.lesson_id=l.id) AS flexible_checkin
            FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
            WHERE l.org_id=%s AND l.id=%s AND c.archived_at IS NULL FOR SHARE OF l''',
                            (actor['org_id'], lesson_id)).fetchone()
        if not lesson:
            raise Problem(404, 'lesson_missing', '未找到课堂')
        self._teacher_lesson_allowed(db, actor, lesson_id, lesson['class_id'])
        student = db.execute('''SELECT s.id,s.name FROM lesson_students ls JOIN students s
            ON s.org_id=ls.org_id AND s.id=ls.student_id
            WHERE ls.org_id=%s AND ls.lesson_id=%s AND ls.student_id=%s AND s.active
            FOR NO KEY UPDATE OF s''', (actor['org_id'], lesson_id, student_id)).fetchone()
        if not student:
            raise Problem(404, 'lesson_student_missing', '未找到该课堂的在读学生')
        return lesson, student

    @staticmethod
    def _teacher_checkin_window(lesson):
        starts_at = lesson['starts_at']
        if lesson['flexible_checkin']:
            return starts_at, lesson['ends_at']
        day_start = datetime.fromtimestamp(starts_at, CHINA_TZ).replace(hour=0, minute=0, second=0, microsecond=0)
        return (max(starts_at - TEACHER_CHECKIN_LEAD_SECONDS, int(day_start.timestamp())),
                int((day_start + timedelta(days=1)).timestamp()))

    def _teacher_face_attendance(self, db, actor, lesson, student_id):
        now = self.clock()
        if lesson['state'] != 'scheduled':
            raise Problem(409, 'lesson_unavailable', '该课堂已取消')
        opens_at, closes_at = self._teacher_checkin_window(lesson)
        if lesson['flexible_checkin']:
            if not opens_at <= now < closes_at:
                raise Problem(409, 'checkin_window_closed', '当前不在本次签到的开放时间内')
        else:
            if now < opens_at:
                raise Problem(409, 'future_checkin', '上课当天，最早可在开课前30分钟录入人脸或签到')
            if now >= closes_at:
                raise Problem(409, 'lesson_day', '课堂人脸录入和签到仅限课堂当天')
        fact = self._lesson_student(db, actor['org_id'], lesson['id'], student_id, allow_unreviewed_balance=True)
        if not fact:
            raise Problem(404, 'lesson_student_missing', '未找到该课堂学生')
        self._require_missing(fact, fact['attendance_revision'])
        return fact, now

    def teacher_face_profile(self, token, lesson_id, data):
        reference = data['command_ref']
        digest = canonical_digest('teacher_face_profile', dict(data, lesson_id=lesson_id))
        student_id = data['student_id']

        def run(db, actor):
            self._require_kind(actor, 'user')
            self._lock_command(db, actor, reference)
            lesson, student = self._teacher_face_target(db, actor, lesson_id, student_id)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            self._teacher_face_attendance(db, actor, lesson, student_id)
            if data.get('identity_confirmed') is not True:
                raise Problem(422, 'face_identity_required', '请核验学生本人及监护人授权')
            response = self._write_student_face_profile(db, actor, student, data, lesson_id=lesson_id)
            self._save_command(db, actor, reference, digest, response, self.clock())
            return response
        return self.command(token, 'user', run)

    def teacher_face_checkin(self, token, lesson_id, data):
        reference = data['event_ref']
        payload = dict(data, lesson_id=lesson_id)
        avatar = payload.pop('avatar_png', None)
        digest = canonical_digest('teacher_face_checkin', payload)
        student_id = data['student_id']

        def run(db, actor):
            self._require_kind(actor, 'user')
            self._lock_command(db, actor, reference)
            lesson, student = self._teacher_face_target(db, actor, lesson_id, student_id)
            # Permission is rechecked before returning an idempotent response.
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if data['model_version'] != FACE_MODEL:
                raise Problem(409, 'face_model_mismatch', '人脸模型版本不一致，请刷新页面后重新采集')
            frames = validate_frames(data['descriptors'])
            fact, now = self._teacher_face_attendance(db, actor, lesson, student_id)
            profile = db.execute('''SELECT id,model_version,descriptor_ciphertext,avatar_revision,avatar_consent_ref IS NOT NULL AS avatar_allowed,
                avatar_ciphertext IS NOT NULL AS has_avatar
                FROM face_profiles
                WHERE org_id=%s AND student_id=%s AND active''', (actor['org_id'], student_id)).fetchone()
            if not profile:
                raise Problem(409, 'face_profile_missing', '该学生尚未录入人脸，请先录入')
            if profile['model_version'] != FACE_MODEL:
                raise Problem(409, 'face_profile_invalid', '档案版本无法使用，请由校区管理员重新录入')
            cipher = FaceCipher(self.face_key)
            score = verify_face(frames, cipher.decrypt(actor['org_id'], student_id, profile['descriptor_ciphertext']))
            event_id = self._event(db, actor, fact, 'web_face_checkin', reference,
                                   '教师网页人脸识别签到', now, now)
            attendance_revision = fact['attendance_revision'] + 1
            db.execute('''UPDATE attendance_records SET status='arrived',revision=%s,
                last_event_id=%s,updated_at=%s
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s AND revision=%s''',
                (attendance_revision, event_id, now, actor['org_id'], lesson_id,
                 student_id, fact['attendance_revision']))
            units, balance_revision = self._debit(db, actor, fact, 'checkin', reference,
                                                  fact['balance_revision'], now,
                                                  '教师网页人脸签到扣课时')
            self._queue_wechat_attendance(db, actor, fact, units, now, now)
            if profile['avatar_allowed'] and not profile['has_avatar'] and (portrait := checked_avatar(avatar)):
                encrypted = cipher.encrypt_avatar(actor['org_id'], student_id, profile['id'], portrait, secrets.token_bytes(12))
                db.execute('''UPDATE face_profiles SET avatar_ciphertext=%s
                    WHERE id=%s AND active AND avatar_ciphertext IS NULL
                      AND avatar_consent_ref IS NOT NULL AND avatar_revision=%s''',
                    (encrypted, profile['id'], profile['avatar_revision']))
            response = dict(accepted=True, duplicate=False, event_id=event_id,
                            event_ref=reference, lesson_id=lesson_id,
                            student_id=student_id, student_name=student['name'],
                            status='arrived', attendance_revision=attendance_revision,
                            balance_revision=balance_revision, balance_units=units,
                            model_version=FACE_MODEL, match_score=score)
            self._audit(db, actor, 'teacher_web_face_checkin', event_id,
                        {'lesson_id': lesson_id, 'student_id': student_id,
                         'model_version': FACE_MODEL, 'match_score': score, 'consumed_units': fact['charge_units']}, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def me(self, token):
        def run(db, actor):
            result = {key: actor[key] for key in ('id', 'org_id', 'kind')}
            if actor['kind'] == 'user':
                result.update(login=actor['login'], display_name=actor['display_name'], roles=sorted(actor['roles']))
                if actor['legacy_password']:
                    result['legacy_password'] = True
                personal = db.execute('SELECT display_name FROM user_personal_profiles WHERE org_id=%s AND user_id=%s',
                                      (actor['org_id'], actor['id'])).fetchone()
                if personal:
                    result['profile_display_name'] = personal['display_name']
                if actor.get('owner_manages_operations'):
                    result['owner_manages_operations'] = True
                if actor['staff_role']:
                    result.update(campus_id=actor['campus_id'], campus_name=actor['staff_campus_name'])
                if 'campus_admin' in actor['roles']:
                    result['campus_admin_choices'] = db.execute('''SELECT c.id,c.name FROM effective_campus_admin_access a
                        JOIN campuses c ON c.org_id=a.org_id AND c.id=a.campus_id
                        WHERE a.org_id=%s AND a.user_id=%s ORDER BY c.name,c.id''',
                        (actor['org_id'],actor['id'])).fetchall()
                if 'teacher' in actor['roles']:
                    campus = db.execute('''SELECT c.name FROM teacher_campuses tc
                        JOIN campuses c ON c.org_id=tc.org_id AND c.id=tc.campus_id
                        WHERE tc.org_id=%s AND tc.user_id=%s''', (actor['org_id'], actor['id'])).fetchone()
                    result['teacher_campus_name'] = campus['name'] if campus else None
                    if not actor['staff_role']:
                        result['campus_name'] = result['teacher_campus_name']
            else:
                result['name'] = actor['name']
            return result
        return self.command(token, None, run)

    def personal_profile(self, token):
        def run(db, actor):
            row = db.execute('''SELECT display_name,birth_date,revision FROM user_personal_profiles
                                WHERE org_id=%s AND user_id=%s''', (actor['org_id'], actor['id'])).fetchone()
            profile = dict(row) if row else dict(display_name=actor['display_name'], birth_date=None, revision=0)
            return dict(profile, login=actor['login'], registered_name=actor['display_name'])
        return self.command(token, 'user', run)

    def save_personal_profile(self, token, data):
        name = data['display_name'].strip()
        if not name or len(name) > 80 or any(ord(character) < 32 or ord(character) == 127 for character in name):
            raise Problem(422, 'personal_profile_name', '请填写有效的显示姓名')
        value = data['birth_date']
        try:
            born = date.fromisoformat(value) if value is not None else None
            if born and (born.isoformat() != value or born > datetime.fromtimestamp(self.clock(),CHINA_TZ).date()):
                raise ValueError()
        except (ValueError,TypeError):
            raise Problem(422, 'personal_profile_birth_date', '请填写有效且不晚于今天的出生日期') from None

        def run(db, actor):
            key = (actor['org_id'],actor['id'])
            db.execute('SELECT id FROM users WHERE org_id=%s AND id=%s FOR UPDATE', key).fetchone()
            previous = db.execute('SELECT revision FROM user_personal_profiles WHERE org_id=%s AND user_id=%s',key).fetchone()
            revision = previous['revision'] if previous else 0
            if data['revision'] != revision:
                raise Problem(409, 'personal_profile_changed', '资料已在其他页面更新，请重新打开个人资料')
            db.execute('''INSERT INTO user_personal_profiles VALUES(%s,%s,%s,%s,%s)
                ON CONFLICT(org_id,user_id) DO UPDATE SET display_name=excluded.display_name,
                    birth_date=excluded.birth_date,revision=excluded.revision''', (*key,name,born,revision+1))
            self._audit(db,actor,'personal_profile_updated',actor['id'],{},self.clock())
            return dict(display_name=name,birth_date=born,revision=revision+1,login=actor['login'],
                        registered_name=actor['display_name'])
        return self.command(token, 'user', run)

    def _confirm_password(self,db,actor,current):
        key = (actor['org_id'],actor['id'])
        db.execute('SELECT id FROM users WHERE org_id=%s AND id=%s FOR UPDATE', key).fetchone()
        now = self.clock()
        fresh_session = db.execute('''SELECT 1 FROM auth_sessions WHERE org_id=%s AND user_id=%s AND token_hash=%s
            AND revoked_at IS NULL AND expires_at>%s''', (*key,actor['session_digest'],now)).fetchone()
        if not fresh_session:
            raise Problem(401, 'unauthorized', '请重新登录')
        bucket = 'self-password:' + token_digest(':'.join(key))
        limit = db.execute('SELECT * FROM runtime_login_limits WHERE bucket=%s',(bucket,)).fetchone()
        if limit and limit['blocked_until'] > now:
            return Problem(429, 'personal_password_limited', '尝试过于频繁，请稍后再试')
        credentials = db.execute('SELECT password_hash FROM user_credentials WHERE org_id=%s AND user_id=%s',
                                 key).fetchone()
        if not current:
            return Problem(422,'operator_password_required','请重新输入你自己的登录密码')
        if not verify_password(current,credentials['password_hash'] if credentials else None,enforce_length=False):
            start, failures = now, 1
            if limit and now - limit['window_start'] < 300:
                start, failures = limit['window_start'], limit['failures'] + 1
            db.execute('''INSERT INTO runtime_login_limits VALUES(%s,%s,%s,%s) ON CONFLICT(bucket) DO UPDATE
                SET failures=excluded.failures,window_start=excluded.window_start,blocked_until=excluded.blocked_until''',
                (bucket,failures,start,now+300 if failures>=5 else 0))
            return Problem(422, 'personal_password_current', '当前密码不正确')
        db.execute('DELETE FROM runtime_login_limits WHERE bucket=%s',(bucket,))
        return None

    def change_personal_password(self, token, current, new):
        validate_new_password(new)
        if not new.strip() or len(new.encode('utf-8')) > 1024:
            raise Problem(422, 'personal_password_invalid', '请输入有效的新密码')

        def run(db, actor):
            error = self._confirm_password(db,actor,current)
            if error:
                return error
            key = (actor['org_id'],actor['id'])
            now = self.clock()
            if current == new:
                return Problem(422, 'personal_password_unchanged', '新密码需要与当前密码不同')
            db.execute('UPDATE user_credentials SET password_hash=%s,changed_at=%s WHERE org_id=%s AND user_id=%s',
                       (password_hash(new,enforce_length=False),now,*key))
            db.execute('UPDATE users SET password_reset_required=FALSE,legacy_password=FALSE,activation_expires_at=NULL WHERE org_id=%s AND id=%s', key)
            db.execute('''INSERT INTO user_versions VALUES(%s,%s,1,%s) ON CONFLICT(org_id,user_id)
                DO UPDATE SET version=user_versions.version+1,updated_at=excluded.updated_at''',(*key,now))
            revoked = self._revoke_user_sessions(db,*key,now)
            self._audit(db,actor,'personal_password_changed',actor['id'],{'sessions_revoked':revoked},now)
            return {'password_changed':True}

        result = self.command(token,'user',run)
        if isinstance(result,Problem):
            raise result
        return result

    def logout(self, token):
        def run(db, actor):
            self._require_kind(actor, 'user')
            db.execute('UPDATE auth_sessions SET revoked_at=%s WHERE token_hash=%s AND revoked_at IS NULL',
                       (self.clock(), actor['session_digest']))
            return {'logged_out': True}
        return self.command(token, 'user', run)
