"""Scoped classroom requests and immutable in-app payroll statements."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from business.security import identifier
from business.store import Problem, uid
from .runtime_workbench import CHINA_TZ, next_month


def _digest(payload):
    return sha256(json.dumps(payload, ensure_ascii=True, sort_keys=True,
                             separators=(',', ':')).encode()).hexdigest()


class StaffWorkflows:
    @staticmethod
    def _require_teacher(actor):
        if 'teacher' not in actor['roles']:
            raise Problem(403, 'teacher_required', '需要教师身份')

    def _require_teacher_roster_editing(self, actor):
        self._require_teacher(actor)
        if not self.teacher_roster_editing:
            raise Problem(403, 'teacher_roster_closed', '教师名册和课时核对暂未开放')

    @staticmethod
    def _teacher_student(db, actor, student_id, class_id, *, lock=False):
        query = """SELECT s.id,s.name,c.campus_id,COALESCE(v.version,0) AS version,
                   b.units AS balance_units,COALESCE(b.revision,0) AS balance_revision
            FROM students s JOIN student_class_enrollments e
              ON e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL
            JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
            JOIN teacher_classes t ON t.org_id=c.org_id AND t.class_id=c.id AND t.user_id=%s
            LEFT JOIN student_versions v ON v.org_id=s.org_id AND v.student_id=s.id
            LEFT JOIN student_balances b ON b.org_id=s.org_id AND b.student_id=s.id
            WHERE s.org_id=%s AND s.id=%s AND c.id=%s AND s.active"""
        if lock:
            query += ' FOR UPDATE OF s FOR SHARE OF e,t'
        row = db.execute(query, (actor['id'], actor['org_id'], student_id, class_id)).fetchone()
        if not row:
            raise Problem(404, 'teacher_student_scope', '学生当前不在你的任课班级')
        return row

    def teacher_student_options(self, token, student_id, class_id):
        def run(db, actor):
            self._require_teacher(actor)
            student = self._teacher_student(db, actor, student_id, class_id)
            campus_id = student['campus_id']
            classes = db.execute('''SELECT c.id,c.name,co.name AS course_name FROM classes c
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                WHERE c.org_id=%s AND c.campus_id=%s AND c.id<>%s AND NOT EXISTS(
                    SELECT 1 FROM student_class_enrollments e WHERE e.org_id=c.org_id
                      AND e.class_id=c.id AND e.student_id=%s AND e.left_at IS NULL)
                ORDER BY c.name,c.id''', (actor['org_id'], campus_id, class_id, student_id)).fetchall()
            deductions = db.execute('''SELECT bl.units_delta,bl.units,bl.created_at,l.starts_at
                FROM balance_ledger bl JOIN attendance_events ev
                  ON ev.org_id=bl.org_id AND ev.id=bl.source_event_id
                JOIN lessons l ON l.org_id=ev.org_id AND l.id=ev.lesson_id
                WHERE bl.org_id=%s AND bl.student_id=%s AND l.class_id=%s AND bl.units_delta<0
                ORDER BY bl.created_at DESC,bl.id DESC LIMIT 50''',
                (actor['org_id'], student_id, class_id)).fetchall()
            return {'student': student, 'classes': classes, 'deductions': deductions,
                    'can_edit_balance': self.teacher_roster_editing}
        return self.command(token, 'user', run)

    def teacher_students(self, token):
        def run(db, actor):
            self._require_teacher(actor)
            rows = db.execute('''SELECT s.id AS student_id,s.name,s.external_ref,c.id AS class_id,c.name AS class_name,
                    b.units AS balance_units, CASE WHEN c.id=ANY(%s) THEN EXISTS(SELECT 1 FROM face_profiles f
                        WHERE f.org_id=s.org_id AND f.student_id=s.id AND f.active) ELSE FALSE END AS face_registered
                FROM teacher_classes t JOIN classes c ON c.org_id=t.org_id AND c.id=t.class_id
                JOIN student_class_enrollments e ON e.org_id=c.org_id AND e.class_id=c.id AND e.left_at IS NULL
                JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id AND s.active
                LEFT JOIN student_balances b ON b.org_id=s.org_id AND b.student_id=s.id
                WHERE t.org_id=%s AND t.user_id=%s ORDER BY c.name,c.id,s.name,s.id''',
                (list(self.teacher_roster_face_classes), actor['org_id'], actor['id'])).fetchall()
            classes = db.execute('''SELECT c.id,c.name,co.name AS course_name,co.active AS course_active
                FROM teacher_classes t JOIN classes c ON c.org_id=t.org_id AND c.id=t.class_id
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                WHERE t.org_id=%s AND t.user_id=%s ORDER BY c.name,c.id''',
                (actor['org_id'], actor['id'])).fetchall()
            classes = [dict(row, can_enroll_face=row['id'] in self.teacher_roster_face_classes) for row in classes]
            enrollment = [dict(id=row['id'], name=row['name']) for row in classes if row['course_active']]
            return {'items': rows, 'classes': classes, 'enrollment_classes': enrollment if self.teacher_roster_editing else [],
                    'editing_enabled': self.teacher_roster_editing}
        return self.command(token, 'user', run)

    def teacher_create_student(self, token, data):
        def run(db, actor):
            self._require_teacher_roster_editing(actor)
            org, ref = actor['org_id'], data['command_ref']
            hashed = _digest(['teacher_student_create', data])
            self._lock_command(db, actor, ref)
            self._lock_lesson_schedule(db, org)
            classroom = db.execute('''SELECT c.id,c.name FROM classes c
                JOIN teacher_classes t ON t.org_id=c.org_id AND t.class_id=c.id AND t.user_id=%s
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                WHERE c.org_id=%s AND c.id=%s''', (actor['id'], org, data['class_id'])).fetchone()
            if not classroom:
                raise Problem(404, 'teacher_class_scope', '请选择自己任教且启用的班级')
            prior = self._prior(db, actor, ref, hashed)
            if prior:
                return prior
            name, school_id, units = data['name'].strip(), data['external_ref'].strip(), data['opening_units']
            if not name or not school_id:
                raise Problem(422, 'invalid_student', '请填写学生姓名和学号')
            reason = '教师名册核对录入'
            self._balance_input({'units': units, 'reason': reason})
            if db.execute('SELECT 1 FROM students WHERE org_id=%s AND external_ref=%s', (org, school_id)).fetchone():
                raise Problem(409, 'external_ref_conflict', '该学号已存在，请先核对名单或联系校区管理员')
            now, student_id = self.clock(), uid()
            db.execute('''INSERT INTO students(id,org_id,name,external_ref,active) VALUES(%s,%s,%s,%s,TRUE)''',
                       (student_id, org, name, school_id))
            db.execute('''INSERT INTO student_class_enrollments(id,org_id,student_id,class_id,joined_at,left_at,created_at)
                VALUES(%s,%s,%s,%s,%s,NULL,%s)''', (uid(), org, student_id, classroom['id'], now, now))
            ledger_id = self._write_opening_balance(db, actor, student_id, units, ref, ref, reason, now)
            roster = self._append_teacher_student_roster(db, org, classroom['id'], student_id, now)
            result = dict(student_id=student_id,name=name,class_id=classroom['id'],class_name=classroom['name'],
                          balance_units=units,balance_revision=1,ledger_id=ledger_id,duplicate=False,**roster)
            self._audit(db, actor, 'teacher_student_created', student_id,
                        dict(class_id=classroom['id'], opening_units=units, **roster), now)
            self._save_command(db, actor, ref, hashed, result, now)
            return result
        return self.command(token, 'user', run)

    @staticmethod
    def _append_teacher_student_roster(db, org, class_id, student_id, now):
        # Finished or cancelled lessons retain their original attendance roster.
        return db.execute('''WITH eligible AS (
                SELECT l.id,CASE WHEN u.low=u.high THEN u.low
                    WHEN u.low IS NULL THEN cr.charge_units END AS charge
                FROM lessons l LEFT JOIN lesson_charge_rules cr ON cr.org_id=l.org_id AND cr.lesson_id=l.id
                LEFT JOIN LATERAL (
                    SELECT min(charge_units) low,max(charge_units) high FROM lesson_students s
                    WHERE s.org_id=l.org_id AND s.lesson_id=l.id
                ) u ON TRUE
                WHERE l.org_id=%s AND l.class_id=%s AND l.state='scheduled' AND l.ends_at>%s
            ), roster AS (
                INSERT INTO lesson_students(org_id,class_id,lesson_id,student_id,expected,charge_units)
                SELECT %s,%s,id,%s,TRUE,charge FROM eligible WHERE charge>=0
                RETURNING org_id,lesson_id,student_id
            ), attendance AS (
                INSERT INTO attendance_records(org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                SELECT org_id,lesson_id,student_id,'missing',0,NULL,%s FROM roster RETURNING 1
            ) SELECT (SELECT count(*) FROM attendance) AS added_lessons,
                     (SELECT count(*) FROM eligible WHERE charge IS NULL OR charge<0) AS skipped_lessons''',
            (org, class_id, now, org, class_id, student_id, now)).fetchone()

    def teacher_adjust_student_balance(self, token, student_id, data):
        def run(db, actor):
            self._require_teacher_roster_editing(actor)
            self._balance_input(data)
            org, ref = actor['org_id'], data['command_ref']
            hashed = _digest(['teacher_balance', student_id, data])
            self._lock_command(db, actor, ref)
            self._lock_balance_workflow(db, org, student_id)
            self._teacher_student(db, actor, student_id, data['class_id'], lock=True)
            prior = self._prior(db, actor, ref, hashed)
            if prior:
                return prior
            balance = db.execute('''SELECT units,revision FROM student_balances
                WHERE org_id=%s AND student_id=%s FOR UPDATE''', (org, student_id)).fetchone()
            event_ref = 'teacher-balance:' + actor['id'] + ':' + ref
            if balance:
                result = self._apply_balance_adjustment(db, actor, student_id, balance, data, event_ref,
                                                        audit_action='teacher_balance_adjusted')
            else:
                if data['expected_revision'] != 0 or db.execute(
                        'SELECT 1 FROM opening_balances WHERE org_id=%s AND student_id=%s', (org, student_id)).fetchone():
                    raise Problem(409, 'balance_changed', '期初课时记录已更新，请刷新后重新核对')
                now = self.clock()
                ledger_id = self._write_opening_balance(db, actor, student_id, data['units'], ref, event_ref,
                                                        data['reason'], now)
                self._audit(db, actor, 'teacher_opening_balance_reviewed', ledger_id,
                            dict(student_id=student_id, units=data['units'], reason=data['reason']), now)
                result = dict(student_id=student_id,units=data['units'],revision=1,duplicate=False,
                              ledger_id=ledger_id,audited=True)
            self._save_command(db, actor, ref, hashed, result, self.clock())
            return result
        return self.command(token, 'user', run)

    def _temporary_transfer_source(self, db, actor, lesson_id, student_id, *, lock=False):
        self._require_teacher(actor)
        if lock:
            db.execute('SELECT id FROM students WHERE org_id=%s AND id=%s FOR NO KEY UPDATE',
                       (actor['org_id'], student_id))
        sql = '''SELECT l.id AS lesson_id,l.class_id,l.campus_id,l.state,
                ls.student_id,ls.expected,ls.charge_units,ar.status,ar.revision AS attendance_revision,
                ac.program_id
            FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id AND c.archived_at IS NULL
            JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
            JOIN students s ON s.org_id=ls.org_id AND s.id=ls.student_id AND s.active
            JOIN student_class_enrollments e ON e.org_id=ls.org_id AND e.student_id=ls.student_id
                AND e.class_id=l.class_id AND e.left_at IS NULL
            JOIN attendance_records ar ON ar.org_id=ls.org_id AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
            LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
            WHERE l.org_id=%s AND l.id=%s AND ls.student_id=%s'''
        if lock:
            sql += ' FOR SHARE OF l,e FOR UPDATE OF ls,ar'
        source = db.execute(sql, (actor['org_id'], lesson_id, student_id)).fetchone()
        if not source:
            raise Problem(404, 'temporary_transfer_student', '未找到原课次的在读学生')
        self._teacher_lesson_allowed(db, actor, lesson_id, source['class_id'])
        return source

    @staticmethod
    def _require_temporary_transfer_source(source):
        if source['state'] != 'scheduled' or not source['campus_id']:
            raise Problem(409, 'temporary_transfer_closed', '原课次已取消或未设置校区')

    def teacher_temporary_transfer_options(self, token, lesson_id, student_id, day):
        try:
            selected = date.fromisoformat(day)
            if selected.isoformat() != day:
                raise ValueError()
        except ValueError:
            raise Problem(422, 'invalid_date', '请选择有效的上课日期') from None

        def run(db, actor):
            source = self._temporary_transfer_source(db, actor, lesson_id, student_id)
            now = self.clock()
            self._require_temporary_transfer_source(source)
            self._require_missing(source, source['attendance_revision'])
            if selected < datetime.fromtimestamp(now, CHINA_TZ).date():
                return {'date': day, 'items': []}
            self._lock_lesson_schedule(db, actor['org_id'])
            self._materialize_regular_lessons(db, actor['org_id'], selected, selected, now,
                                              campus_id=source['campus_id'])
            start = int(datetime.combine(selected, datetime.min.time(), CHINA_TZ).timestamp())
            rows = db.execute('''SELECT l.id,l.starts_at,l.ends_at,c.name AS class_name,co.name AS course_name,
                f.lesson_id IS NOT NULL AS flexible_checkin,
                (SELECT string_agg(u.display_name,'、' ORDER BY u.display_name)
                 FROM effective_lesson_teachers t JOIN users u ON u.org_id=t.org_id AND u.id=t.user_id AND u.active
                 WHERE t.org_id=l.org_id AND t.lesson_id=l.id) AS teacher_names
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id AND c.archived_at IS NULL
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
                LEFT JOIN lesson_flexible_checkins f ON f.org_id=l.org_id AND f.lesson_id=l.id
                WHERE l.org_id=%s AND l.campus_id=%s AND l.class_id<>%s AND l.state='scheduled'
                  AND l.ends_at>%s AND l.starts_at<%s
                  AND (l.starts_at>=%s OR (f.lesson_id IS NOT NULL AND l.ends_at>%s))
                  AND ac.program_id IS NOT DISTINCT FROM %s
                  AND NOT EXISTS(SELECT 1 FROM lesson_students ls WHERE ls.org_id=l.org_id
                      AND ls.lesson_id=l.id AND ls.student_id=%s) ORDER BY l.starts_at,c.name,l.id''',
                (actor['org_id'], source['campus_id'], source['class_id'], now, start+86400, start, start,
                 source['program_id'], student_id)).fetchall()
            return {'date': day, 'items': rows}
        return self.command(token, 'user', run)

    def teacher_temporary_transfer(self, token, lesson_id, student_id, data):
        def run(db, actor):
            self._require_teacher(actor)
            org, reference = actor['org_id'], data['command_ref']
            digest = _digest(['teacher_temporary_transfer', lesson_id, student_id, data])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, org)
            source = self._temporary_transfer_source(db, actor, lesson_id, student_id, lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = self.clock()
            self._require_temporary_transfer_source(source)
            self._require_missing(source, source['attendance_revision'])
            target = db.execute('''SELECT l.id,l.class_id,c.name FROM lessons l
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id AND c.archived_at IS NULL
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
                WHERE l.org_id=%s AND l.id=%s AND l.campus_id=%s AND l.class_id<>%s
                  AND l.state='scheduled' AND l.ends_at>%s AND ac.program_id IS NOT DISTINCT FROM %s
                FOR SHARE OF l''', (org, data['target_lesson_id'], source['campus_id'], source['class_id'],
                                     now, source['program_id'])).fetchone()
            if not target:
                raise Problem(409, 'temporary_transfer_target', '目标课次已失效，请重新选择本校区的可用课次')
            joined = db.execute('''INSERT INTO lesson_students(org_id,class_id,lesson_id,student_id,expected,charge_units)
                VALUES(%s,%s,%s,%s,TRUE,%s) ON CONFLICT DO NOTHING RETURNING student_id''',
                (org, target['class_id'], target['id'], student_id, source['charge_units'])).fetchone()
            if not joined:
                raise Problem(409, 'temporary_transfer_duplicate', '该学生已在目标课次名单中，请重新选择')
            db.execute('''INSERT INTO attendance_records(org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                VALUES(%s,%s,%s,'missing',0,NULL,%s)''', (org, target['id'], student_id, now))
            db.execute('''INSERT INTO lesson_student_temporary_transfers(org_id,student_id,source_lesson_id,target_lesson_id)
                VALUES(%s,%s,%s,%s)''', (org, student_id, lesson_id, target['id']))
            event = self._event(db, actor, source, 'temporary_transfer', 'temporary-transfer:'+reference,
                                '临时调到 '+target['name'], now, now)
            db.execute('UPDATE lesson_students SET expected=FALSE WHERE org_id=%s AND lesson_id=%s AND student_id=%s',
                       (org, lesson_id, student_id))
            db.execute('''UPDATE attendance_records SET status='leave',revision=revision+1,last_event_id=%s,updated_at=%s
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s''', (event, now, org, lesson_id, student_id))
            response = dict(source_lesson_id=lesson_id, target_lesson_id=target['id'], target_class_name=target['name'],
                            student_id=student_id, duplicate=False)
            self._audit(db, actor, 'teacher_temporary_transfer', event, response, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def teacher_undo_temporary_transfer(self, token, lesson_id, student_id, data):
        def run(db, actor):
            self._require_teacher(actor)
            org, reference = actor['org_id'], data['command_ref']
            digest = _digest(['teacher_undo_temporary_transfer', lesson_id, student_id, data])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, org)
            source = self._temporary_transfer_source(db, actor, lesson_id, student_id, lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = self.clock()
            self._require_temporary_transfer_source(source)
            target = db.execute('''SELECT l.id,l.ends_at,a.status,a.revision,a.last_event_id,
                    EXISTS(SELECT 1 FROM student_class_enrollments e WHERE e.org_id=l.org_id AND e.class_id=l.class_id
                           AND e.student_id=t.student_id AND e.left_at IS NULL) AS enrolled
                FROM lesson_student_temporary_transfers t JOIN lessons l ON l.org_id=t.org_id AND l.id=t.target_lesson_id
                JOIN attendance_records a ON a.org_id=t.org_id AND a.lesson_id=t.target_lesson_id AND a.student_id=t.student_id
                WHERE t.org_id=%s AND t.source_lesson_id=%s AND t.student_id=%s
                FOR SHARE OF l FOR UPDATE OF a''', (org, lesson_id, student_id)).fetchone()
            if (not target or source['expected'] or source['status']!='leave' or target['ends_at']<=now
                    or target['status']!='missing' or target['revision']!=0 or target['last_event_id'] or target['enrolled']):
                raise Problem(409, 'temporary_transfer_processed', '目标课次已结束、签到状态或正式班级已变化，无法撤回')
            event = self._event(db, actor, source, 'temporary_transfer_reverted', 'temporary-transfer-undo:'+reference,
                                '撤回临时调班', now, now)
            for table in ('attendance_records','lesson_students'):
                db.execute(f'DELETE FROM {table} WHERE org_id=%s AND lesson_id=%s AND student_id=%s',
                           (org, target['id'], student_id))
            db.execute('''DELETE FROM lesson_student_temporary_transfers
                WHERE org_id=%s AND source_lesson_id=%s AND student_id=%s''', (org, lesson_id, student_id))
            db.execute('UPDATE lesson_students SET expected=TRUE WHERE org_id=%s AND lesson_id=%s AND student_id=%s',
                       (org, lesson_id, student_id))
            db.execute('''UPDATE attendance_records SET status='missing',revision=revision+1,last_event_id=%s,updated_at=%s
                WHERE org_id=%s AND lesson_id=%s AND student_id=%s''', (event, now, org, lesson_id, student_id))
            response = dict(source_lesson_id=lesson_id, target_lesson_id=target['id'], student_id=student_id, duplicate=False)
            self._audit(db, actor, 'teacher_temporary_transfer_reverted', event, response, now)
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def request_student_class_change(self, token, data):
        def run(db, actor):
            self._require_teacher(actor)
            org_id, now = actor['org_id'], self.clock()
            reference = data['command_ref']
            digest = _digest(['student_class_request', data])
            self._lock_command(db, actor, reference)
            student = self._teacher_student(db, actor, data['student_id'], data['source_class_id'], lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if not student['campus_id']:
                raise Problem(409, 'class_campus_required', '请先让管理员设置班级所属校区')
            if student['version'] != data['expected_version']:
                raise Problem(409, 'student_changed', '学生资料已更新，请重新打开学生档案')
            candidate = db.execute('''SELECT c.id FROM classes c JOIN courses co
                ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                WHERE c.org_id=%s AND c.campus_id=%s AND c.id=%s AND c.id<>%s AND NOT EXISTS(
                    SELECT 1 FROM student_class_enrollments e WHERE e.org_id=c.org_id
                      AND e.class_id=c.id AND e.student_id=%s AND e.left_at IS NULL)''',
                (org_id, student['campus_id'], data['target_class_id'], data['source_class_id'],
                 student['id'])).fetchone()
            if not candidate:
                raise Problem(422, 'target_class_unavailable', '请选择本校区可用且尚未加入的班级')
            row = db.execute('''INSERT INTO student_class_requests
                (org_id,id,student_id,source_class_id,target_class_id,campus_id,requester_id,kind,
                 expected_version,reason,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING id,status''',
                (org_id, uid(), student['id'], data['source_class_id'], candidate['id'], student['campus_id'],
                 actor['id'], data['kind'], student['version'], data['reason'], now)).fetchone()
            if not row:
                raise Problem(409, 'student_class_request_pending', '这个班级已有待处理的调班申请')
            result = dict(row, duplicate=False)
            self._audit(db, actor, 'student_class_requested', row['id'], {'reason': data['reason']}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def student_class_requests(self, token, *, staff):
        def run(db, actor):
            if staff:
                self._require_campus_operations(actor, read_only=True)
            else:
                self._require_teacher(actor)
            rows = db.execute('''SELECT r.*,s.name AS student_name,sc.name AS source_class_name,
                   tc.name AS target_class_name,u.display_name AS requester_name,cp.name AS campus_name
                FROM student_class_requests r JOIN students s ON s.org_id=r.org_id AND s.id=r.student_id
                JOIN classes sc ON sc.org_id=r.org_id AND sc.id=r.source_class_id
                JOIN classes tc ON tc.org_id=r.org_id AND tc.id=r.target_class_id
                JOIN users u ON u.org_id=r.org_id AND u.id=r.requester_id
                JOIN campuses cp ON cp.org_id=r.org_id AND cp.id=r.campus_id
                WHERE r.org_id=%s AND (%s::text IS NULL OR r.requester_id=%s)
                  AND (%s::text IS NULL OR r.campus_id=%s)
                ORDER BY (r.status='pending') DESC,r.created_at DESC,r.id DESC LIMIT 100''',
                (actor['org_id'], None if staff else actor['id'], actor['id'],
                 actor.get('campus_id') if staff else None, actor.get('campus_id'))).fetchall()
            writable = staff and 'owner' not in actor['roles']
            return {'items': [dict(row, can_decide=writable and row['status']=='pending') for row in rows]}
        return self.command(token, 'user', run)

    def decide_student_class_request(self, token, request_id, data):
        def run(db, actor):
            self._require_campus_operations(actor)
            org_id, now = actor['org_id'], self.clock()
            row = db.execute('SELECT * FROM student_class_requests WHERE org_id=%s AND id=%s FOR UPDATE',
                             (org_id, request_id)).fetchone()
            if not row:
                raise Problem(404, 'request_missing', '未找到调班申请')
            self._require_campus_match(actor, row['campus_id'])
            if row['status'] != 'pending':
                if row['status'] == data['action'] and row['decided_by'] == actor['id'] and row['decision_reason'] == data['reason']:
                    return {'id': request_id, 'status': row['status'], 'duplicate': True}
                raise Problem(409, 'request_changed', '申请已被处理')
            if data['action'] == 'approved':
                student = db.execute('''SELECT name,external_ref,active FROM students WHERE org_id=%s AND id=%s
                    FOR UPDATE''', (org_id, row['student_id'])).fetchone()
                classes = db.execute('''SELECT e.class_id FROM student_class_enrollments e
                    WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL ORDER BY e.class_id''',
                    (org_id, row['student_id'])).fetchall()
                class_ids = [item['class_id'] for item in classes]
                if not student or not student['active'] or row['source_class_id'] not in class_ids or row['target_class_id'] in class_ids:
                    raise Problem(409, 'student_membership_changed', '学生当前班级已变化，请退回后重新申请')
                valid_classes = db.execute('''SELECT c.id FROM classes c JOIN courses co
                    ON co.org_id=c.org_id AND co.id=c.course_id
                    WHERE c.org_id=%s AND c.id=ANY(%s) AND c.campus_id=%s
                      AND (c.id=%s OR co.active) ORDER BY c.id''',
                    (org_id, [row['source_class_id'], row['target_class_id']], row['campus_id'],
                     row['source_class_id'])).fetchall()
                if len(valid_classes) != 2:
                    raise Problem(409, 'target_class_unavailable', '班级或校区已变化，请退回后重新申请')
                class_ids[class_ids.index(row['source_class_id'])] = row['target_class_id']
                self._update_student(db, actor, row['student_id'], {
                    **student, 'class_ids': class_ids, 'expected_version': row['expected_version'],
                    'reason': data['reason'], 'command_ref': 'class-request:' + request_id,
                })
            db.execute('''UPDATE student_class_requests SET status=%s,decision_reason=%s,decided_at=%s,decided_by=%s
                WHERE org_id=%s AND id=%s''', (data['action'], data['reason'], now, actor['id'], org_id, request_id))
            self._audit(db, actor, 'student_class_' + data['action'], request_id, {'reason': data['reason']}, now)
            return {'id': request_id, 'status': data['action'], 'duplicate': False}
        return self.command(token, 'user', run)

    @staticmethod
    def _require_campus_administrator(actor):
        if 'campus_admin' not in actor['roles'] or not actor.get('campus_id'):
            raise Problem(403, 'campus_admin_required', '需要校区管理员身份')

    def request_student_long_absence(self, token, data):
        def run(db, actor):
            self._require_teacher(actor)
            org, reference = actor['org_id'], data['command_ref']
            digest = _digest(['student_long_absence_request', data])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, org)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            student = self._teacher_student(db, actor, data['student_id'], data['class_id'], lock=True)
            source = db.execute('''SELECT e.id,c.campus_id FROM student_class_enrollments e
                JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id AND c.archived_at IS NULL
                WHERE e.org_id=%s AND e.student_id=%s AND e.class_id=%s AND e.left_at IS NULL''',
                (org, student['id'], data['class_id'])).fetchone()
            if not source or not source['campus_id']:
                raise Problem(409, 'long_absence_source', '该班级未设置校区或学生已离班')
            now = self.clock()
            row = db.execute('''INSERT INTO student_long_absences
                (org_id,id,student_id,source_class_id,source_enrollment_id,campus_id,requester_id,reason,created_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id,status''',
                (org, uid(), student['id'], data['class_id'], source['id'], source['campus_id'],
                 actor['id'], data['reason'].strip(), now)).fetchone()
            if not row:
                raise Problem(409, 'long_absence_pending', '该学生在这个班已有长期不来申请')
            result = dict(row, duplicate=False)
            self._audit(db, actor, 'student_long_absence_requested', row['id'],
                        {'student_id': student['id'], 'class_id': data['class_id'], 'reason': data['reason']}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def student_long_absences(self, token, *, staff):
        def run(db, actor):
            if staff:
                self._require_campus_administrator(actor)
            else:
                self._require_teacher(actor)
            rows = db.execute('''SELECT a.id,a.status,a.reason,a.created_at,a.decided_at,a.decision_reason,
                    a.restored_at,s.name AS student_name,c.name AS source_class_name,cp.name AS campus_name,
                    u.display_name AS requester_name,rc.name AS restored_class_name
                FROM student_long_absences a JOIN students s ON s.org_id=a.org_id AND s.id=a.student_id
                JOIN classes c ON c.org_id=a.org_id AND c.id=a.source_class_id
                JOIN campuses cp ON cp.org_id=a.org_id AND cp.id=a.campus_id
                LEFT JOIN users u ON u.org_id=a.org_id AND u.id=a.requester_id
                LEFT JOIN classes rc ON rc.org_id=a.org_id AND rc.id=a.restored_class_id
                WHERE a.org_id=%s AND (%s::text IS NULL OR a.campus_id=%s)
                  AND (%s::text IS NULL OR a.requester_id=%s)
                  AND (s.archived_at IS NULL OR a.status IN ('rejected','restored'))
                ORDER BY a.created_at DESC,a.id DESC''',
                (actor['org_id'], actor.get('campus_id') if staff else None, actor.get('campus_id'),
                 None if staff else actor['id'], actor['id'])).fetchall()
            return {'items': rows}
        return self.command(token, 'user', run)

    def _scoped_long_absence(self, db, actor, request_id, *, lock=False):
        self._require_campus_administrator(actor)
        query = '''SELECT * FROM student_long_absences WHERE org_id=%s AND id=%s AND campus_id=%s'''
        row = db.execute(query + (' FOR UPDATE' if lock else ''),
                         (actor['org_id'], request_id, actor['campus_id'])).fetchone()
        if not row:
            raise Problem(404, 'long_absence_missing', '当前校区未找到这条长期不来记录')
        return row

    @staticmethod
    def _bump_long_absence_student_version(db, org, student_id, now):
        db.execute('''INSERT INTO student_versions(org_id,student_id,version,updated_at)
            VALUES(%s,%s,1,%s) ON CONFLICT(org_id,student_id) DO UPDATE
            SET version=student_versions.version+1,updated_at=EXCLUDED.updated_at''', (org, student_id, now))

    def _clear_long_absence_rosters(self, db, row, approved_at, *, week_only=False):
        day = datetime.fromtimestamp(approved_at, CHINA_TZ).date()
        monday, start = self._weekly_period((day - timedelta(days=day.weekday())).isoformat())
        week = monday.isoformat()
        end = start + 7 * 86400
        org, campus = row['org_id'], row['campus_id']
        months = sorted({monday.strftime('%Y-%m'), (monday + timedelta(days=6)).strftime('%Y-%m')})
        finalized = []
        for month in months:
            self._lock_workbench_payroll(db, org, month)
            if db.execute('''SELECT 1 FROM payroll_runs WHERE org_id=%s AND month=%s
                UNION ALL SELECT 1 FROM teaching_fee_reviews WHERE org_id=%s AND campus_id=%s
                 AND period='month' AND period_start IN (%s,%s) AND status IN ('approved','settled')
                LIMIT 1''', (org, month, org, campus, month, month+'-01')).fetchone():
                _, period_start, period_end = self._monthly_period(month)
                finalized.append((period_start, period_end))
        if db.execute('''SELECT 1 FROM teaching_fee_reviews WHERE org_id=%s AND campus_id=%s
            AND period='week' AND period_start=%s AND status IN ('approved','settled')''',
            (org, campus, week)).fetchone():
            finalized.append((start, end))
        rosters = self._remove_pristine_future_rosters(
            db, org, row['student_id'], row['source_class_id'], approved_at,
            starts_from=start, ends_before=end if week_only else None, finalized_ranges=finalized)
        return dict(rosters, effective_week_start=week)

    def decide_student_long_absence(self, token, request_id, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            org = actor['org_id']
            self._lock_lesson_schedule(db, org)
            row = self._scoped_long_absence(db, actor, request_id, lock=True)
            decision, reason = data['action'], data['reason'].strip()
            if not reason:
                raise Problem(422, 'long_absence_reason', '请填写审核说明')
            if row['status'] != 'pending':
                if (row['status'], row['decided_by'], row['decision_reason']) == (decision, actor['id'], reason):
                    return {'id': request_id, 'status': decision, 'duplicate': True}
                raise Problem(409, 'long_absence_changed', '这条申请已被处理，请刷新列表')
            now, removal = self.clock(), {}
            if decision == 'approved':
                enrollment = db.execute('''SELECT e.id FROM student_class_enrollments e
                    JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id AND s.active AND s.archived_at IS NULL
                    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id AND c.archived_at IS NULL
                    WHERE e.org_id=%s AND e.id=%s AND e.student_id=%s AND e.class_id=%s AND c.campus_id=%s
                      AND e.left_at IS NULL FOR UPDATE OF s,e''',
                    (org, row['source_enrollment_id'], row['student_id'],
                     row['source_class_id'], row['campus_id'])).fetchone()
                if not enrollment:
                    raise Problem(409, 'long_absence_enrollment_changed', '学生已离开原班，请退回申请并核对名单')
                rosters = self._clear_long_absence_rosters(db, row, now)
                removal = {'effective_week_start': rosters['effective_week_start'],
                           'removed_rosters': len(rosters['removed_lesson_ids']),
                           'retained_processed_rosters': len(rosters['retained_processed_lesson_ids']),
                           'retained_finalized_rosters': len(rosters['retained_finalized_lesson_ids'])}
                db.execute('''UPDATE student_class_enrollments SET left_at=GREATEST(joined_at,%s)
                    WHERE org_id=%s AND id=%s''', (now, org, enrollment['id']))
                db.execute('''UPDATE students s SET active=FALSE WHERE s.org_id=%s AND s.id=%s
                    AND NOT EXISTS(SELECT 1 FROM student_class_enrollments e
                       WHERE e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL)''',
                    (org, row['student_id']))
                self._bump_long_absence_student_version(db, org, row['student_id'], now)
            db.execute('''UPDATE student_long_absences SET status=%s,decided_by=%s,decided_at=%s,decision_reason=%s
                WHERE org_id=%s AND id=%s''', (decision, actor['id'], now, reason, org, request_id))
            self._audit(db, actor, 'student_long_absence_' + decision, request_id,
                        {'student_id': row['student_id'], 'class_id': row['source_class_id'], 'reason': reason, **removal}, now)
            return {'id': request_id, 'status': decision, 'duplicate': False, **removal}
        return self.command(token, 'user', run)

    @staticmethod
    def _long_absence_restore_classes(db, row, class_id=None):
        return db.execute('''SELECT c.id,c.name,co.name AS course_name FROM classes c
            JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
            WHERE c.org_id=%s AND c.campus_id=%s AND c.archived_at IS NULL
              AND (%s::text IS NULL OR c.id=%s)
              AND NOT EXISTS(SELECT 1 FROM student_class_enrollments e WHERE e.org_id=c.org_id
                  AND e.class_id=c.id AND e.student_id=%s AND e.left_at IS NULL)
              AND NOT EXISTS(SELECT 1 FROM student_long_absences a WHERE a.org_id=c.org_id AND a.source_class_id=c.id
                  AND a.student_id=%s AND a.status='approved' AND a.id<>%s)
            ORDER BY c.name,c.id''',
            (row['org_id'], row['campus_id'], class_id, class_id, row['student_id'],
             row['student_id'], row['id'])).fetchall()

    def student_long_absence_restore_options(self, token, request_id):
        def run(db, actor):
            row = self._scoped_long_absence(db, actor, request_id)
            if row['status'] != 'approved':
                raise Problem(409, 'long_absence_changed', '该记录当前不能恢复上课，请刷新列表')
            return {'items': self._long_absence_restore_classes(db, row)}
        return self.command(token, 'user', run)

    def restore_student_long_absence(self, token, request_id, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            org, reference = actor['org_id'], data['command_ref']
            digest = _digest(['student_long_absence_restore', request_id, data])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, org)
            row = self._scoped_long_absence(db, actor, request_id, lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if row['status'] != 'approved':
                raise Problem(409, 'long_absence_changed', '该记录当前不能恢复上课，请刷新列表')
            student_id = row['student_id']
            student = db.execute('''SELECT id FROM students WHERE org_id=%s AND id=%s AND archived_at IS NULL
                FOR UPDATE''', (org, student_id)).fetchone()
            if not student:
                raise Problem(409, 'long_absence_student_archived', '学生档案已归档，请先核对学籍')
            class_id = data['class_id']
            candidates = self._long_absence_restore_classes(db, row, class_id=class_id)
            if not candidates:
                raise Problem(422, 'long_absence_target', '请选择本校区可恢复且学生尚未加入的班级')
            now = self.clock()
            db.execute('''INSERT INTO student_class_enrollments(id,org_id,student_id,class_id,joined_at,left_at,created_at)
                VALUES(%s,%s,%s,%s,%s,NULL,%s)''', (uid(), org, student_id, class_id, now, now))
            db.execute('UPDATE students SET active=TRUE WHERE org_id=%s AND id=%s', (org, student_id))
            self._bump_long_absence_student_version(db, org, student_id, now)
            rosters = self._future_roster_candidates(db, actor, student_id, lock=True, class_id=class_id)
            for lesson in rosters['ready_lessons']:
                db.execute('''INSERT INTO lesson_students(org_id,class_id,lesson_id,student_id,expected,charge_units)
                    VALUES(%s,%s,%s,%s,TRUE,%s)''', (org, class_id, lesson['lesson_id'], student_id, lesson['charge_units']))
                db.execute('''INSERT INTO attendance_records(org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                    VALUES(%s,%s,%s,'missing',0,NULL,%s)''', (org, lesson['lesson_id'], student_id, now))
            db.execute('''UPDATE student_long_absences SET status='restored',restored_class_id=%s,restored_by=%s,restored_at=%s
                WHERE org_id=%s AND id=%s''', (class_id, actor['id'], now, org, request_id))
            result = {'id': request_id, 'status': 'restored', 'class_id': class_id, 'class_name': candidates[0]['name'],
                      'added_future_count': rosters['ready_count'], 'skipped_future_count': rosters['skipped_count'],
                      'duplicate': False}
            self._audit(db, actor, 'student_long_absence_restored', request_id,
                        {'student_id': student_id, 'source_class_id': row['source_class_id'], **result}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def _cross_campus_lesson(self, db, actor, lesson_id):
        row = db.execute('''SELECT l.id,l.campus_id,l.starts_at,l.ends_at,l.state,
                COALESCE(v.version,0) AS version FROM lessons l LEFT JOIN lesson_versions v
                  ON v.org_id=l.org_id AND v.lesson_id=l.id WHERE l.org_id=%s AND l.id=%s''',
            (actor['org_id'], lesson_id)).fetchone()
        if not row:
            raise Problem(404, 'lesson_missing', '未找到课堂')
        return row

    def cross_campus_teacher_options(self, token, lesson_id):
        def run(db, actor):
            self._require_campus_administrator(actor)
            lesson = self._cross_campus_lesson(db, actor, lesson_id)
            self._require_campus_match(actor, lesson['campus_id'])
            if lesson['state'] != 'scheduled' or lesson['starts_at'] <= self.clock():
                raise Problem(409, 'lesson_not_editable', '只能为未开始的课次安排代课')
            items = db.execute('''SELECT u.id,u.display_name,cp.name AS campus_name
                FROM teacher_campuses t JOIN campuses cp ON cp.org_id=t.org_id AND cp.id=t.campus_id
                JOIN users u ON u.org_id=t.org_id AND u.id=t.user_id AND u.active
                JOIN roles r ON r.org_id=t.org_id AND r.user_id=t.user_id AND r.role='teacher'
                WHERE t.org_id=%s AND t.campus_id<>%s
                ORDER BY cp.name,u.display_name,u.id''', (actor['org_id'], actor['campus_id'])).fetchall()
            return {'items': items}
        return self.command(token, 'user', run)

    def request_cross_campus_lesson(self, token, lesson_id, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            org_id, now = actor['org_id'], self.clock()
            reference, digest = data['command_ref'], _digest(['cross_campus_lesson', lesson_id, data])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, org_id)
            lesson = self._cross_campus_lesson(db, actor, lesson_id)
            self._require_campus_match(actor, lesson['campus_id'])
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if lesson['state'] != 'scheduled' or lesson['starts_at'] <= now:
                raise Problem(409, 'lesson_not_editable', '只能为未开始的课次安排代课')
            if lesson['version'] != data['expected_version']:
                raise Problem(409, 'lesson_changed', '课次已更新，请刷新后重试')
            teacher = db.execute('''SELECT t.campus_id FROM teacher_campuses t
                JOIN users u ON u.org_id=t.org_id AND u.id=t.user_id AND u.active
                JOIN roles r ON r.org_id=t.org_id AND r.user_id=t.user_id AND r.role='teacher'
                WHERE t.org_id=%s AND t.user_id=%s AND t.campus_id<>%s''',
                (org_id, data['teacher_id'], lesson['campus_id'])).fetchone()
            if not teacher:
                raise Problem(422, 'teacher_scope', '请选择其他校区的在用教师')
            self._require_teacher_availability(db, org_id, [data['teacher_id']], lesson['starts_at'],
                                               lesson['ends_at'], lesson_id)
            row = db.execute('''INSERT INTO cross_campus_lesson_requests
                (org_id,id,lesson_id,teacher_id,host_campus_id,teacher_campus_id,requester_id,
                 expected_version,reason,created_at) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING id,status''',
                (org_id, uid(), lesson_id, data['teacher_id'], lesson['campus_id'], teacher['campus_id'],
                 actor['id'], lesson['version'], data['reason'], now)).fetchone()
            if not row:
                raise Problem(409, 'cross_campus_request_pending', '这节课已有待确认的跨校区申请')
            result = dict(row, duplicate=False)
            self._audit(db, actor, 'cross_campus_lesson_requested', row['id'], {'reason': data['reason']}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def cross_campus_lesson_requests(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            campus_id = actor.get('campus_id')
            items = db.execute('''SELECT r.*,l.starts_at,l.ends_at,c.name AS class_name,u.display_name AS teacher_name,
                    host.name AS host_campus_name,source.name AS teacher_campus_name
                FROM cross_campus_lesson_requests r JOIN lessons l ON l.org_id=r.org_id AND l.id=r.lesson_id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN users u ON u.org_id=r.org_id AND u.id=r.teacher_id
                JOIN campuses host ON host.org_id=r.org_id AND host.id=r.host_campus_id
                JOIN campuses source ON source.org_id=r.org_id AND source.id=r.teacher_campus_id
                WHERE r.org_id=%s AND (%s::text IS NULL OR %s IN (r.host_campus_id,r.teacher_campus_id))
                ORDER BY (r.status='pending') DESC,r.created_at DESC,r.id DESC LIMIT 100''',
                (actor['org_id'], campus_id, campus_id)).fetchall()
            return {'items': [dict(row, can_decide=row['status']=='pending' and
                                   row['teacher_campus_id']==campus_id) for row in items]}
        return self.command(token, 'user', run)

    def decide_cross_campus_lesson(self, token, request_id, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            org_id, now = actor['org_id'], self.clock()
            self._lock_lesson_schedule(db, org_id)
            row = db.execute('''SELECT * FROM cross_campus_lesson_requests WHERE org_id=%s AND id=%s FOR UPDATE''',
                             (org_id, request_id)).fetchone()
            if not row:
                raise Problem(404, 'request_missing', '未找到跨校区申请')
            self._require_campus_match(actor, row['teacher_campus_id'])
            if row['status'] != 'pending':
                if row['status'] == data['action'] and row['decided_by'] == actor['id'] and row['decision_reason'] == data['reason']:
                    return {'id': request_id, 'status': row['status'], 'duplicate': True}
                raise Problem(409, 'request_changed', '申请已被处理')
            if data['action'] == 'approved':
                lesson = self._cross_campus_lesson(db, actor, row['lesson_id'])
                db.execute('SELECT id FROM users WHERE org_id=%s AND id=%s FOR UPDATE',
                           (org_id, row['teacher_id'])).fetchone()
                if lesson['campus_id'] != row['host_campus_id'] or not db.execute('''
                    SELECT 1 FROM teacher_campuses WHERE org_id=%s AND user_id=%s AND campus_id=%s FOR SHARE''',
                    (org_id, row['teacher_id'], row['teacher_campus_id'])).fetchone():
                    raise Problem(409, 'cross_campus_assignment_changed', '校区归属已变化，请退回后重新申请')
                self._substitute_lesson(db, actor, row['lesson_id'], {
                    'teacher_id': row['teacher_id'], 'expected_version': row['expected_version'],
                    'reason': data['reason'], 'command_ref': 'cross-campus:' + request_id,
                }, approved_cross_campus=True)
            db.execute('''UPDATE cross_campus_lesson_requests SET status=%s,decision_reason=%s,decided_at=%s,decided_by=%s
                WHERE org_id=%s AND id=%s''', (data['action'], data['reason'], now, actor['id'], org_id, request_id))
            self._audit(db, actor, 'cross_campus_lesson_' + data['action'], request_id, {'reason': data['reason']}, now)
            return {'id': request_id, 'status': data['action'], 'duplicate': False}
        return self.command(token, 'user', run)

    def staff_performance(self, token, period, day):
        def run(db, actor):
            self._require_fee_review_role(actor)
            return self._teaching_fee_data(db, actor['org_id'], self.clock(), period, day,
                                           campus_id=actor.get('campus_id'))
        return self.command(token, 'user', run)

    def teacher_account_requests(self, token):
        def run(db, actor):
            if not {'account_admin', 'campus_admin', 'owner'} & actor['roles']:
                raise Problem(403, 'staff_request_scope', '需要管理或查阅权限')
            campus = actor.get('campus_id')
            rows = db.execute('''SELECT r.id,r.login,r.display_name,r.status,r.reason,r.decision_reason,r.created_at,
                    cp.name AS campus_name,u.display_name AS requester_name
                FROM teacher_account_requests r JOIN campuses cp ON cp.org_id=r.org_id AND cp.id=r.campus_id
                JOIN users u ON u.org_id=r.org_id AND u.id=r.requester_id
                WHERE r.org_id=%s AND (%s::text IS NULL OR r.campus_id=%s)
                ORDER BY (r.status='pending') DESC,r.created_at DESC,r.id DESC LIMIT 100''',
                (actor['org_id'], campus, campus)).fetchall()
            manager = self._can_manage_organization(actor)
            return {'items': [dict(row, can_decide=manager and row['status']=='pending') for row in rows]}
        return self.command(token, 'user', run)

    def request_teacher_account(self, token, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            reference, digest = data['command_ref'], _digest(['teacher_account_request', data])
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            org_id, now = actor['org_id'], self.clock()
            login = identifier(data['login'])
            if db.execute('SELECT 1 FROM users WHERE login=%s', (login,)).fetchone():
                raise Problem(409, 'login_exists', '该登录账号已被使用')
            row = db.execute('''INSERT INTO teacher_account_requests
                (org_id,id,campus_id,login,display_name,requester_id,reason,created_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING id,status''',
                (org_id, uid(), actor['campus_id'], login, data['display_name'].strip(),
                 actor['id'], data['reason'], now)).fetchone()
            if not row:
                raise Problem(409, 'teacher_account_request_pending', '这个账号已有待处理的开户申请')
            result = dict(row, duplicate=False)
            self._audit(db, actor, 'teacher_account_requested', row['id'], {'reason': data['reason']}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def decide_teacher_account_request(self, token, request_id, data):
        def run(db, actor):
            self._require_organization_administrator(actor)
            org_id, now = actor['org_id'], self.clock()
            row = db.execute('SELECT * FROM teacher_account_requests WHERE org_id=%s AND id=%s FOR UPDATE',
                             (org_id, request_id)).fetchone()
            if not row:
                raise Problem(404, 'request_missing', '未找到开户申请')
            duplicate = row['status'] != 'pending'
            if duplicate and (row['status'], row['decided_by'], row['decision_reason']) != (
                    data['action'], actor['id'], data['reason']):
                raise Problem(409, 'request_changed', '申请已被处理')
            user_id = None
            if data['action'] == 'approved':
                created = self._create_teacher_account(db, actor, {
                    'login': row['login'], 'display_name': row['display_name'], 'campus_id': row['campus_id'],
                    'password': data.get('password'), 'reason': data['reason'], 'command_ref': 'account-request:' + request_id,
                }, from_staff_request=True)
                user_id = created['user_id']
            if duplicate:
                return {'id': request_id, 'status': row['status'], 'user_id': user_id, 'duplicate': True}
            db.execute('''UPDATE teacher_account_requests SET status=%s,decision_reason=%s,decided_at=%s,
                decided_by=%s,user_id=%s WHERE org_id=%s AND id=%s''',
                (data['action'], data['reason'], now, actor['id'], user_id, org_id, request_id))
            self._audit(db, actor, 'teacher_account_' + data['action'], request_id, {'reason': data['reason']}, now)
            return {'id': request_id, 'status': data['action'], 'user_id': user_id, 'duplicate': False}
        return self.command(token, 'user', run)

    @staticmethod
    def _require_payroll_reviewer(actor):
        if 'performance_reviewer' not in actor['roles']:
            raise Problem(403, 'payroll_reviewer_required', '需要绩效审核员身份')

    def _payroll_calculation(self, db, org_id, month):
        first, start, end = self._monthly_period(month)
        now = self.clock()
        data = self._teaching_fee_data(db, org_id, now, 'month', first.isoformat())
        claims = db.execute('''WITH enrollment AS (
                SELECT b.enrollment_id,b.recipient_id,b.cents,b.split_teachers,
                       e.recommended_teacher_id,e.trial_teacher_id
                FROM enrollment_bonus_claims b JOIN enrollment_records e ON e.org_id=b.org_id AND e.id=b.enrollment_id
                WHERE b.org_id=%s AND b.month=%s AND b.status='confirmed'
                UNION ALL
                SELECT enrollment_id,NULL,cents,TRUE,recommended_teacher_id,trial_teacher_id
                FROM workbench_historical_enrollment_rewards WHERE org_id=%s AND month=%s AND status='confirmed'
            ), payouts AS (
                SELECT enrollment_id,recipient_id,cents AS enrollment_cents,0 AS renewal_cents
                FROM enrollment WHERE NOT split_teachers
                UNION ALL
                SELECT enrollment_id,recommended_teacher_id,cents/2,0 FROM enrollment WHERE split_teachers
                UNION ALL
                SELECT enrollment_id,trial_teacher_id,cents-cents/2,0 FROM enrollment WHERE split_teachers
                UNION ALL
                SELECT NULL,followup_teacher_id,0,renewal_bonus_cents FROM renewal_records
                WHERE org_id=%s AND occurred_at>=%s AND occurred_at<%s AND renewal_bonus_cents>0
                UNION ALL
                SELECT NULL,followup_teacher_id,0,renewal_bonus_cents FROM workbench_historical_registrations
                WHERE org_id=%s AND occurred_on>=%s AND occurred_on<%s AND renewal_bonus_cents>0
            )
            SELECT p.recipient_id,u.display_name,u.active,count(DISTINCT p.enrollment_id) AS enrollment_bonus_count,
                   sum(p.enrollment_cents) AS enrollment_bonus_cents,sum(p.renewal_cents) AS renewal_bonus_cents
            FROM payouts p JOIN users u ON u.org_id=%s AND u.id=p.recipient_id
            GROUP BY p.recipient_id,u.display_name,u.active ORDER BY p.recipient_id''',
            (org_id, month, org_id, month, org_id, start, end, org_id, first, next_month(first), org_id)).fetchall()
        items = {item['id']: item for item in data['items'] if item['active'] or item['lessons']}
        for claim in claims:
            recipient = claim['recipient_id']
            item = items.setdefault(recipient, dict(id=recipient, display_name=claim['display_name'],
                active=claim['active'], campus_name=None, total_cents=0, unrated_lessons=0, lessons=[]))
            for key in ('enrollment_bonus_count', 'enrollment_bonus_cents', 'renewal_bonus_cents'):
                item[key] = claim[key]
        items = list(items.values())
        pending = db.execute('''SELECT
            (SELECT count(*) FROM enrollment_bonus_claims WHERE org_id=%s AND month=%s AND status='pending') +
            (SELECT count(*) FROM workbench_historical_enrollment_rewards WHERE org_id=%s AND month=%s AND status='pending')
            AS total''', (org_id,month,org_id,month)).fetchone()['total']
        return {'month': month, 'closed': now >= end and data['closed'], 'items': items,
                'pending_bonus_count': pending, 'source_digest': _digest([month, items])}

    def payroll_preview(self, token, month):
        def run(db, actor):
            self._require_payroll_reviewer(actor)
            result = self._payroll_calculation(db, actor['org_id'], month)
            published = db.execute('SELECT 1 FROM payroll_runs WHERE org_id=%s AND month=%s',
                                   (actor['org_id'], month)).fetchone()
            return dict(result, published=bool(published))
        return self.command(token, 'user', run)

    def publish_payroll(self, token, data):
        def run(db, actor):
            self._require_payroll_reviewer(actor)
            org_id, month, reference = actor['org_id'], data['month'], data['command_ref']
            digest = _digest(['publish_payroll', data])
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            self._lock_workbench_payroll(db, org_id, month)
            calculation = self._payroll_calculation(db, org_id, month)
            if not calculation['closed']:
                raise Problem(409, 'payroll_open_period', '请在月份结束、当月课次完成后发放工资单')
            if calculation['source_digest'] != data['source_digest']:
                raise Problem(409, 'payroll_changed', '课时费或业务奖励已变化，请刷新后重新核对')
            if calculation['pending_bonus_count']:
                raise Problem(409, 'payroll_bonus_pending', '请先审核该月全部纳新奖励')
            items = calculation['items']
            if not items:
                raise Problem(409, 'payroll_empty', '该月没有可发放工资单的教师')
            adjustments = {row['teacher_id']: row for row in data['adjustments']}
            if len(adjustments) != len(data['adjustments']) or adjustments.keys() - {item['id'] for item in items}:
                raise Problem(422, 'payroll_adjustment_scope', '请为本月名单中的教师分别填写一笔调整')
            if any(item['unrated_lessons'] and item['id'] not in adjustments for item in items):
                raise Problem(409, 'payroll_unrated', '请为含未定费率课次的教师填写核对金额及说明')
            now = self.clock()
            db.execute('INSERT INTO payroll_runs VALUES(%s,%s,%s,%s,%s)',
                       (org_id, month, actor['id'], now, calculation['source_digest']))
            final_total = 0
            for item in items:
                adjustment = adjustments.get(item['id'])
                delta, reason = (adjustment['cents'], adjustment['reason']) if adjustment else (0, None)
                enrollment_bonus = item.get('enrollment_bonus_cents', 0)
                renewal_bonus = item.get('renewal_bonus_cents', 0)
                amount = item['total_cents'] + delta + enrollment_bonus + renewal_bonus
                if amount < 0:
                    raise Problem(422, 'payroll_negative', '最终应发工资不能为负数')
                db.execute('''INSERT INTO payroll_statements(org_id,month,teacher_id,display_name,fee_cents,
                    adjustment_cents,adjustment_reason,final_cents,snapshot,enrollment_bonus_cents,renewal_bonus_cents)
                    VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                           (org_id, month, item['id'], item['display_name'], item['total_cents'], delta, reason,
                            amount, Jsonb(item), enrollment_bonus, renewal_bonus))
                final_total += amount
            result = {'month': month, 'teacher_count': len(items), 'total_cents': final_total,
                      'published_at': now, 'duplicate': False}
            self._audit(db, actor, 'payroll_published', month, {'teacher_count': len(items)}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def payroll_statements(self, token, month=None):
        def run(db, actor):
            whole_organization = bool({'owner', 'performance_reviewer'} & actor['roles'])
            if not whole_organization and 'campus_admin' not in actor['roles']:
                self._require_teacher(actor)
            if month:
                self._monthly_period(month)
            teacher = None if whole_organization else actor['id']
            months = db.execute('''SELECT DISTINCT p.month FROM payroll_statements p
                WHERE p.org_id=%s AND (%s::text IS NULL OR p.teacher_id=%s)
                ORDER BY p.month DESC LIMIT 24''', (actor['org_id'], teacher, teacher)).fetchall()
            selected = month or (months[0]['month'] if months else None)
            items = db.execute('''SELECT p.teacher_id,p.display_name,p.fee_cents,p.adjustment_cents,
                    p.adjustment_reason,p.final_cents,p.snapshot,r.published_at,p.enrollment_bonus_cents,p.renewal_bonus_cents
                FROM payroll_statements p JOIN payroll_runs r ON r.org_id=p.org_id AND r.month=p.month
                WHERE p.org_id=%s AND p.month=%s AND (%s::text IS NULL OR p.teacher_id=%s)
                ORDER BY p.display_name,p.teacher_id''', (actor['org_id'], selected, teacher, teacher)).fetchall()
            return {'month': selected, 'months': [row['month'] for row in months], 'items': items,
                    'total_cents': sum(row['final_cents'] for row in items)}
        return self.command(token, 'user', run)
