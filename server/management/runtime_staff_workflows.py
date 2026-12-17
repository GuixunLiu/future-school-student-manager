"""Scoped classroom requests and immutable in-app payroll statements."""
from datetime import date, datetime, timedelta
from hashlib import sha256
import json

from psycopg.types.json import Jsonb

from business.security import identifier
from business.store import Problem, uid
from .runtime_workbench import CHINA_TZ, RENEWAL_REPORT_SOURCE, RENEWAL_REPORT_TIME, midnight, next_month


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
            raise Problem(403, 'teacher_roster_closed', '教师录入学生暂未开放')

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
                    'can_edit_balance': False}
        return self.command(token, 'user', run)

    def low_hours_followups(self, token, scope, data=None):
        def run(db, actor):
            campus = scope == 'campus'
            if campus:
                self._require_campus_administrator(actor)
            else:
                self._require_teacher(actor)
            org, now = actor['org_id'], self.clock()
            today = datetime.fromtimestamp(now, CHINA_TZ).date()
            target = data['student_id'] if data else None
            if data:
                ref = data['command_ref']
                digest = _digest(['low-hours', scope, data])
                self._lock_command(db, actor, ref)
                self._lock_lesson_schedule(db, org)
                db.execute('SELECT 1 FROM student_balances WHERE org_id=%s AND student_id=%s FOR UPDATE',
                           (org, target))
            # A shared balance is counted once. Only expose notes for classes the current role can see.
            rows = db.execute("""SELECT s.id AS student_id,b.revision,c.id AS class_id,c.name AS class_name,
                    u.id AS teacher_id,u.display_name AS teacher_name
                FROM student_balances b JOIN students s ON s.org_id=b.org_id AND s.id=b.student_id
                JOIN student_class_enrollments e ON e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL
                JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id AND c.archived_at IS NULL
                JOIN teacher_classes t ON t.org_id=c.org_id AND t.class_id=c.id
                JOIN users u ON u.org_id=t.org_id AND u.id=t.user_id AND u.active
                JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
                WHERE b.org_id=%s AND s.active AND s.archived_at IS NULL
                  AND (%s::text IS NULL OR s.id=%s)
                  AND (b.units<=%s OR %s)
                  AND NOT EXISTS (SELECT 1 FROM annual_program_classes a WHERE a.org_id=c.org_id AND a.class_id=c.id)
                  AND ((%s AND c.campus_id=%s) OR (NOT %s AND EXISTS
                    (SELECT 1 FROM teacher_classes own WHERE own.org_id=c.org_id AND own.class_id=c.id AND own.user_id=%s)))
                ORDER BY s.id,c.name,c.id,u.display_name,u.id""",
                (org,target,target,10*self.regular_charge_units,bool(data),campus,actor.get('campus_id'),campus,actor['id'])).fetchall()
            accounts = {}
            for row in rows:
                item = accounts.setdefault(row['student_id'], {'student_id':row['student_id'],
                    'balance_revision':row['revision'], 'choices':[], 'history':[]})
                item['choices'].append({key:row[key] for key in ('class_id','class_name','teacher_id','teacher_name')})
            if data:
                if not rows:
                    raise Problem(404, 'followup_scope', '当前身份没有该学生的在读计次班级')
                if campus:
                    self._scope_student_write(db, actor, target)
                prior = self._prior(db, actor, ref, digest)
                if prior:
                    return prior
                if not any(r['class_id']==data['class_id'] and r['teacher_id']==data['teacher_id'] for r in rows):
                    raise Problem(422, 'followup_teacher', '请选择该生当前班级的任课教师')
                if not db.execute('''SELECT 1 FROM student_balances WHERE org_id=%s AND student_id=%s
                        AND units<=%s AND revision=%s''', (org,target,10*self.regular_charge_units,data['balance_revision'])).fetchone():
                    raise Problem(409, 'followup_balance', '余额已更新，请刷新名单后重新核对')
            if accounts:
                recent = db.execute("""SELECT h.id,h.student_id,h.teacher_id,h.class_id,h.state,h.note,
                        h.next_date,h.created_at,h.closed_at,u.display_name AS teacher_name
                    FROM unnest(%s::text[]) sid
                    CROSS JOIN LATERAL (SELECT * FROM low_hours_followups f
                        WHERE f.org_id=%s AND f.student_id=sid ORDER BY f.position DESC LIMIT 5) h
                    JOIN users u ON u.org_id=h.org_id AND u.id=h.teacher_id
                    ORDER BY h.position DESC""",(list(accounts),org)).fetchall()
                for record in recent:
                    account = accounts[record['student_id']]
                    if record['class_id'] not in {x['class_id'] for x in account['choices']}:
                        continue
                    record['due'] = bool(not account['history'] and not record['closed_at']
                        and record['teacher_id']==actor['id'] and record['next_date'] and record['next_date']<=today
                        and not campus)
                    account['history'].append(record)
            if not data:
                return {'items':list(accounts.values()), 'today':today.isoformat()}
            history = accounts[target]['history']
            if (history[0]['id'] if history else None) != data.get('previous_id'):
                raise Problem(409, 'followup_changed', '其他老师已更新跟进，请刷新名单后核对')
            try:
                next_date = date.fromisoformat(data['next_date']) if data.get('next_date') else None
            except ValueError:
                raise Problem(422, 'followup_date', '请填写有效的回访日期') from None
            if ((data['state']=='callback' and not next_date) or (next_date and next_date<today)
                    or (data['state']=='declined' and next_date)):
                raise Problem(422, 'followup_date', '请核对回访日期，约定回访须选择今天或之后的日期')
            key = uid()
            db.execute("""INSERT INTO low_hours_followups(id,org_id,student_id,class_id,teacher_id,
                actor_id,state,next_date,note,created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (key,org,target,data['class_id'],data['teacher_id'],actor['id'],data['state'],
                 next_date,data.get('note','').strip(),now))
            result = {'id':key,'duplicate':False}
            self._audit(db,actor,'low_hours_followup',key,{'student_id':target,'teacher_id':data['teacher_id']},now)
            self._save_command(db,actor,ref,digest,result,now)
            return result
        return self.command(token,'user',run)

    def teacher_students(self, token):
        def run(db, actor):
            self._require_teacher(actor)
            rows = db.execute('''SELECT s.id AS student_id,s.name,s.external_ref,c.id AS class_id,c.name AS class_name,
                    EXISTS(SELECT 1 FROM annual_program_classes ac WHERE ac.org_id=c.org_id AND ac.class_id=c.id) AS annual_fee_class,
                    b.units AS balance_units, CASE WHEN c.id=ANY(%s) THEN EXISTS(SELECT 1 FROM face_profiles f
                        WHERE f.org_id=s.org_id AND f.student_id=s.id AND f.active) ELSE FALSE END AS face_registered,
                    fp.avatar_consent_ref IS NOT NULL AND fp.avatar_ciphertext IS NOT NULL AS face_avatar
                FROM teacher_classes t JOIN classes c ON c.org_id=t.org_id AND c.id=t.class_id
                JOIN student_class_enrollments e ON e.org_id=c.org_id AND e.class_id=c.id AND e.left_at IS NULL
                JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id AND s.active
                LEFT JOIN student_balances b ON b.org_id=s.org_id AND b.student_id=s.id
                LEFT JOIN face_profiles fp ON fp.org_id=s.org_id AND fp.student_id=s.id AND fp.active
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
            classroom = self._entry_class(db, actor, data['class_id'], True)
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
            roster = self._entry_roster(db, actor, classroom['id'], now, teacher=True, student_id=student_id)
            result = dict(student_id=student_id,name=name,class_id=classroom['id'],class_name=classroom['name'],
                          balance_units=units,balance_revision=1,ledger_id=ledger_id,duplicate=False,**roster)
            self._audit(db, actor, 'teacher_student_created', student_id,
                        dict(class_id=classroom['id'], opening_units=units, added_lessons=roster['added_lessons'],
                             skipped_lessons=roster['skipped_lessons']), now)
            self._save_command(db, actor, ref, hashed, result, now)
            return result
        return self.command(token, 'user', run)

    @staticmethod
    def _entry_class(db, actor, class_id, teacher):
        if teacher:
            classroom = db.execute('''SELECT c.id,c.name FROM classes c
                JOIN teacher_classes t ON t.org_id=c.org_id AND t.class_id=c.id AND t.user_id=%s
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                WHERE c.org_id=%s AND c.id=%s AND c.archived_at IS NULL''',
                (actor['id'], actor['org_id'], class_id)).fetchone()
            if not classroom:
                raise Problem(404, 'teacher_class_scope', '请选择自己任教且启用的班级')
            return classroom
        classroom = db.execute('''SELECT c.id,c.name FROM classes c
            JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
            WHERE c.org_id=%s AND c.id=%s AND c.campus_id=%s AND c.archived_at IS NULL''',
            (actor['org_id'], class_id, actor['campus_id'])).fetchone()
        if not classroom:
            raise Problem(404, 'class_missing', '未找到入班班级')
        return classroom

    def enrollment_preview(self, token, class_id, *, teacher=False, campus_id=None):
        def run(db, actor):
            if teacher:
                self._require_teacher_roster_editing(actor)
            elif 'performance_reviewer' in actor['roles']:
                actor = self._reviewer_registration_actor(db, actor, campus_id)
            else:
                self._require_campus_administrator(actor)
                if campus_id:
                    self._require_campus_match(actor, campus_id)
            self._entry_class(db, actor, class_id, teacher)
            return self._entry_roster(db, actor, class_id, self.clock(), teacher=teacher)
        return self.command(token, 'user', run)

    @staticmethod
    def _entry_roster(db, actor, class_id, now, *, teacher=False, student_id=None, occurred_at=None):
        """Use identical eligibility rules for preview and transactional enrollment."""
        org = actor['org_id']
        rows = db.execute('''SELECT l.id,l.starts_at,l.ends_at,l.state,l.schedule_id,
                st.automatic_charge_units,cr.charge_units,u.low,u.high,
                (SELECT string_agg(t.display_name,'、' ORDER BY t.display_name,t.id)
                 FROM effective_lesson_teachers lt JOIN users t ON t.org_id=lt.org_id AND t.id=lt.user_id
                 WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id) AS teacher_names,
                EXISTS(SELECT 1 FROM effective_lesson_teachers lt
                       WHERE lt.org_id=l.org_id AND lt.lesson_id=l.id AND lt.user_id=%s) AS assigned
            FROM lessons l
            LEFT JOIN class_schedule_templates st ON st.org_id=l.org_id AND st.id=l.schedule_id
            LEFT JOIN lesson_charge_rules cr ON cr.org_id=l.org_id AND cr.lesson_id=l.id
            LEFT JOIN LATERAL (
                SELECT min(charge_units) low,max(charge_units) high FROM lesson_students s
                WHERE s.org_id=l.org_id AND s.lesson_id=l.id
            ) u ON %s
            WHERE l.org_id=%s AND l.class_id=%s AND l.ends_at>%s
            ORDER BY l.starts_at,l.id''' + (' FOR UPDATE OF l' if student_id else ''),
            (actor['id'], teacher, org, class_id, now)).fetchall()
        lessons, ready = [], {}
        for row in rows:
            charge = row['charge_units']
            reason = None
            if row['state'] != 'scheduled':
                reason = 'cancelled'
            elif teacher:
                if row['low'] != row['high']:
                    reason = 'mixed_charge_rule'
                elif row['low'] is not None:
                    charge = row['low']
            elif row['starts_at'] <= now:
                reason = 'started'
            elif row['starts_at'] <= (occurred_at or now):
                reason = 'before_entry'
            elif not row['schedule_id']:
                reason = 'manual'
            elif row['automatic_charge_units'] is None:
                reason = 'not_automatic'
            if not reason and (charge is None or charge < 0):
                reason = 'no_charge_rule'
            if not reason:
                ready[row['id']] = charge
            lessons.append(dict(id=row['id'], starts_at=row['starts_at'], ends_at=row['ends_at'],
                                teacher_names=row['teacher_names'], assigned=teacher and row['assigned'],
                                ongoing=row['starts_at'] <= now, reason=reason))
        if student_id and ready:
            added = db.execute('''WITH roster AS (
                    INSERT INTO lesson_students(org_id,class_id,lesson_id,student_id,expected,charge_units)
                    SELECT %s,%s,r.id,%s,TRUE,r.units FROM unnest(%s::text[],%s::integer[]) r(id,units)
                    RETURNING org_id,lesson_id,student_id)
                INSERT INTO attendance_records(org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                SELECT org_id,lesson_id,student_id,'missing',0,NULL,%s FROM roster RETURNING lesson_id''',
                (org, class_id, student_id, list(ready), list(ready.values()), now)).fetchall()
            if {r['lesson_id'] for r in added} != set(ready):
                raise Problem(409, 'entry_roster_changed', '课次名单已变化，请刷新后重试')
        return dict(lesson_details=lessons, added_lessons=len(ready),
                    skipped_lessons=sum(bool(r['reason'] and r['reason']!='cancelled') for r in lessons))

    def teacher_adjust_student_balance(self, token, student_id, data):
        # Keep the legacy route so cached teacher pages receive a clear denial.
        def run(db, actor):
            self._require_teacher(actor)
            raise Problem(403, 'teacher_balance_closed', '教师课时调整已关闭，请联系校区管理员')
        return self.command(token, 'user', run)

    def _temporary_transfer_source(self, db, actor, lesson_id, student_id, *, lock=False):
        self._require_teacher(actor)
        if lock:
            db.execute('SELECT id FROM students WHERE org_id=%s AND id=%s FOR NO KEY UPDATE',
                       (actor['org_id'], student_id))
        sql = '''SELECT l.id AS lesson_id,l.class_id,l.campus_id,l.state,l.starts_at,l.ends_at,c.course_id,
                COALESCE(v.version,0) AS version,t.target_lesson_id,COALESCE(tv.version,0) AS target_version,
                tl.starts_at AS target_starts_at,tl.ends_at AS target_ends_at,
                ls.student_id,ls.expected,ls.charge_units,ar.status,ar.revision AS attendance_revision,
                ac.program_id
            FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id AND c.archived_at IS NULL
            JOIN lesson_students ls ON ls.org_id=l.org_id AND ls.lesson_id=l.id
            JOIN students s ON s.org_id=ls.org_id AND s.id=ls.student_id AND s.active
            JOIN student_class_enrollments e ON e.org_id=ls.org_id AND e.student_id=ls.student_id
                AND e.class_id=l.class_id AND e.left_at IS NULL
            JOIN attendance_records ar ON ar.org_id=ls.org_id AND ar.lesson_id=ls.lesson_id AND ar.student_id=ls.student_id
            LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
            LEFT JOIN lesson_versions v ON v.org_id=l.org_id AND v.lesson_id=l.id
            LEFT JOIN lesson_student_temporary_transfers t ON t.org_id=l.org_id AND t.source_lesson_id=l.id
                AND t.student_id=ls.student_id
            LEFT JOIN lesson_versions tv ON tv.org_id=l.org_id AND tv.lesson_id=t.target_lesson_id
            LEFT JOIN lessons tl ON tl.org_id=t.org_id AND tl.id=t.target_lesson_id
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

    @staticmethod
    def _transfer_key(source, target):
        return _digest([source, target['id'], target['class_id'], target['starts_at'], target['ends_at'],
                        target['version'], target['course_id'], target['flexible_checkin']])

    @staticmethod
    def _require_transfer_seat(db, org, lesson_id, *, returning=False):
        # Call under the same schedule lock as roster changes and capacity edits.
        # Ordinary leave still counts. A transfer out sets expected to false.
        full = db.execute('''SELECT 1 FROM lessons l JOIN classes c
            ON c.org_id=l.org_id AND c.id=l.class_id
            WHERE l.org_id=%s AND l.id=%s AND c.transfer_capacity IS NOT NULL
              AND c.transfer_capacity <= (SELECT count(*) FROM lesson_students ls
                  WHERE ls.org_id=l.org_id AND ls.lesson_id=l.id AND ls.expected)''',
            (org,lesson_id)).fetchone()
        if full:
            message = ('原课次已满，无法撤回。当前去向已保留，请联系校区管理员。' if returning else
                       '目标课次已满，原安排已保留。请重新加载课次或更换日期。')
            raise Problem(409,'transfer_capacity_full',message)

    @staticmethod
    def _transfer_conflicts(db, org, source, targets):
        # A flexible check-in window is not an occupied teaching slot.
        fixed = [r for r in targets if not r['flexible_checkin']]
        if not fixed:
            return set()
        # Use confirmed course-account links only. Identical names do not establish identity.
        busy = db.execute('''WITH accounts AS (
                SELECT %s::text AS student_id
                UNION
                SELECT other.student_id FROM course_account_links self
                JOIN course_account_links other USING(org_id,campus_id,person_id)
                WHERE self.org_id=%s AND self.campus_id=%s AND self.student_id=%s
            )
            SELECT l.starts_at,l.ends_at FROM lesson_students s
            JOIN lessons l ON l.org_id=s.org_id AND l.id=s.lesson_id
            JOIN attendance_records a ON a.org_id=s.org_id AND a.lesson_id=s.lesson_id AND a.student_id=s.student_id
            WHERE s.org_id=%s AND s.student_id IN (SELECT student_id FROM accounts)
              AND s.expected AND a.status<>'leave'
              AND l.state='scheduled' AND l.starts_at<%s AND l.ends_at>%s
              AND (s.student_id<>%s OR (l.id<>%s AND l.id IS DISTINCT FROM %s))
              AND NOT EXISTS (SELECT 1 FROM lesson_flexible_checkins f WHERE f.org_id=l.org_id AND f.lesson_id=l.id)''',
            (source['student_id'],org,source['campus_id'],source['student_id'],org,
             max(r['ends_at'] for r in fixed), min(r['starts_at'] for r in fixed),
             source['student_id'],source['lesson_id'],source['target_lesson_id'])).fetchall()
        return {r['id'] for r in fixed if any(b['starts_at']<r['ends_at'] and b['ends_at']>r['starts_at'] for b in busy)}

    def teacher_temporary_transfer_options(self, token, lesson_id, student_id, day):
        try:
            selected = date.fromisoformat(day)
            if selected.isoformat() != day:
                raise ValueError()
        except ValueError:
            raise Problem(422, 'invalid_date', '请选择有效的上课日期') from None

        def run(db, actor):
            self._require_teacher(actor)
            self._lock_lesson_schedule(db, actor['org_id'])
            source = self._temporary_transfer_source(db, actor, lesson_id, student_id)
            now = self.clock()
            self._require_temporary_transfer_source(source)
            if not source['target_lesson_id']:
                self._require_missing(source, source['attendance_revision'])
            if selected < datetime.fromtimestamp(now, CHINA_TZ).date():
                return {'date': day, 'items': []}
            self._materialize_regular_lessons(db, actor['org_id'], selected, selected, now,
                                              campus_id=source['campus_id'])
            start = int(datetime.combine(selected, datetime.min.time(), CHINA_TZ).timestamp())
            rows = db.execute('''SELECT l.id,l.class_id,l.starts_at,l.ends_at,c.name AS class_name,co.name AS course_name,
                c.course_id,COALESCE(v.version,0) AS version,
                c.transfer_capacity,(SELECT count(*) FROM lesson_students ls WHERE ls.org_id=l.org_id
                    AND ls.lesson_id=l.id AND ls.expected) AS expected_count,
                f.lesson_id IS NOT NULL AS flexible_checkin,
                (SELECT string_agg(u.display_name,'、' ORDER BY u.display_name)
                 FROM effective_lesson_teachers t JOIN users u ON u.org_id=t.org_id AND u.id=t.user_id AND u.active
                 WHERE t.org_id=l.org_id AND t.lesson_id=l.id) AS teacher_names
                FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id AND c.archived_at IS NULL
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
                LEFT JOIN lesson_flexible_checkins f ON f.org_id=l.org_id AND f.lesson_id=l.id
                LEFT JOIN lesson_versions v ON v.org_id=l.org_id AND v.lesson_id=l.id
                WHERE l.org_id=%s AND l.campus_id=%s AND l.class_id<>%s AND l.state='scheduled'
                  AND l.ends_at>%s AND l.starts_at<%s
                  AND (l.starts_at>=%s OR (f.lesson_id IS NOT NULL AND l.ends_at>%s))
                  AND ac.program_id IS NOT DISTINCT FROM %s
                  AND NOT EXISTS(SELECT 1 FROM student_class_enrollments e WHERE e.org_id=l.org_id
                      AND e.class_id=l.class_id AND e.student_id=%s AND e.left_at IS NULL AND e.roster_from>l.starts_at)
                  AND NOT EXISTS(SELECT 1 FROM lesson_students ls WHERE ls.org_id=l.org_id
                      AND ls.lesson_id=l.id AND ls.student_id=%s) ORDER BY l.starts_at,c.name,l.id''',
                (actor['org_id'], source['campus_id'], source['class_id'], now, start+86400, start, start,
                 source['program_id'], student_id, student_id)).fetchall()
            conflicts = self._transfer_conflicts(db,actor['org_id'],source,rows)
            for row in rows:
                capacity = row['transfer_capacity']
                remaining = None if capacity is None else max(0,capacity-row['expected_count'])
                row.update(same_course=row['course_id']==source['course_id'],
                           remaining_seats=remaining, time_conflict=row['id'] in conflicts,
                           selection_key=None if remaining==0 else self._transfer_key(source,row))
            return {'date': day, 'items': rows, 'source_starts_at':source['starts_at'],
                    'source_ends_at':source['ends_at'], 'current_target_id':source['target_lesson_id'],
                    'current_target_starts_at':source['target_starts_at'], 'current_target_ends_at':source['target_ends_at']}
        return self.command(token, 'user', run)

    def teacher_temporary_transfer(self, token, lesson_id, student_id, data):
        def run(db, actor):
            self._require_teacher(actor)
            org, reference = actor['org_id'], data['command_ref']
            digest = _digest(['teacher_temporary_transfer', lesson_id, student_id,
                              {k:v for k,v in data.items() if k!='selection_key' or v is not None}])
            self._lock_command(db, actor, reference)
            self._lock_lesson_schedule(db, org)
            source = self._temporary_transfer_source(db, actor, lesson_id, student_id, lock=True)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            now = self.clock()
            self._require_temporary_transfer_source(source)
            snapshot = source
            previous = data.get('replace_target_id')
            if previous:
                if previous == data['target_lesson_id']:
                    raise Problem(409,'same_target','请选择其他课次')
                self._revert_transfer(db,actor,source,now,reference,previous)
                source = self._temporary_transfer_source(db,actor,lesson_id,student_id,lock=True)
            self._require_missing(source, source['attendance_revision'])
            target = db.execute('''SELECT l.id,l.class_id,c.name,c.course_id,l.starts_at,l.ends_at,
                    COALESCE(v.version,0) AS version,f.lesson_id IS NOT NULL AS flexible_checkin
                FROM lessons l
                LEFT JOIN lesson_versions v ON v.org_id=l.org_id AND v.lesson_id=l.id
                LEFT JOIN lesson_flexible_checkins f ON f.org_id=l.org_id AND f.lesson_id=l.id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id AND c.archived_at IS NULL
                JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id AND co.active
                LEFT JOIN annual_program_classes ac ON ac.org_id=l.org_id AND ac.class_id=l.class_id
                WHERE l.org_id=%s AND l.id=%s AND l.campus_id=%s AND l.class_id<>%s
                  AND l.state='scheduled' AND l.ends_at>%s AND ac.program_id IS NOT DISTINCT FROM %s
                  AND NOT EXISTS(SELECT 1 FROM student_class_enrollments e WHERE e.org_id=l.org_id
                      AND e.class_id=l.class_id AND e.student_id=%s AND e.left_at IS NULL AND e.roster_from>l.starts_at)
                FOR SHARE OF l''', (org, data['target_lesson_id'], source['campus_id'], source['class_id'],
                                     now, source['program_id'], student_id)).fetchone()
            if not target:
                raise Problem(409, 'temporary_transfer_target', '目标课次已失效，请重新选择本校区的可用课次')
            self._require_transfer_seat(db,org,target['id'])
            if self._transfer_key(snapshot, target) != data.get('selection_key'):
                raise Problem(409, 'transfer_selection_changed', '课次或原调班记录有变化，请刷新并重新选择')
            if self._transfer_conflicts(db,org,snapshot,[target]):
                raise Problem(409, 'student_time_conflict', '该学生同时段另有课，请改选时间。原安排已保留。')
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

    def _revert_transfer(self, db, actor, source, now, reference, expected_target=None):
        org, lesson_id, student_id = actor['org_id'],source['lesson_id'],source['student_id']
        target = db.execute('''SELECT l.id,l.ends_at,a.status,a.revision,a.last_event_id,
                EXISTS(SELECT 1 FROM student_class_enrollments e WHERE e.org_id=l.org_id AND e.class_id=l.class_id
                       AND e.student_id=t.student_id AND e.left_at IS NULL) AS enrolled
            FROM lesson_student_temporary_transfers t JOIN lessons l ON l.org_id=t.org_id AND l.id=t.target_lesson_id
            JOIN attendance_records a ON a.org_id=t.org_id AND a.lesson_id=t.target_lesson_id AND a.student_id=t.student_id
            WHERE t.org_id=%s AND t.source_lesson_id=%s AND t.student_id=%s
            FOR SHARE OF l FOR UPDATE OF a''', (org, lesson_id, student_id)).fetchone()
        if (not target or (expected_target and target['id']!=expected_target) or source['expected'] or source['status']!='leave' or target['ends_at']<=now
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
        return response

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
            if (data.get('expected_target_id') != source['target_lesson_id'] or
                    data.get('expected_revision') != source['attendance_revision']):
                raise Problem(409, 'transfer_selection_changed', '调班记录有变化，请刷新原课堂名单后再撤回')
            self._require_transfer_seat(db,org,lesson_id,returning=True)
            response = self._revert_transfer(db,actor,source,now,reference,data['expected_target_id'])
            self._save_command(db, actor, reference, digest, response, now)
            return response
        return self.command(token, 'user', run)

    def attendance_fixes(self, token, *, staff, differences=False):
        def run(db,actor):
            if differences:
                self._require_payroll_reviewer(actor)
            elif staff:
                self._require_campus_administrator(actor)
            else:
                self._require_teacher(actor)
            rows = db.execute("""SELECT f.id,f.reason,f.status,f.from_status,f.charge_units,f.decision_reason,
                f.requested_at,f.decided_at,f.payroll_difference,u.display_name AS requester,
                c.name AS class_name,l.starts_at,s.name AS student_name,s.external_ref,
                (%s AND f.requester_id<>%s AND f.status='pending') AS can_decide
                FROM attendance_fix_requests f JOIN lessons l ON l.org_id=f.org_id AND l.id=f.lesson_id
                JOIN classes c ON c.org_id=f.org_id AND c.id=l.class_id
                JOIN students s ON s.org_id=f.org_id AND s.id=f.student_id
                JOIN users u ON u.org_id=f.org_id AND u.id=f.requester_id
                WHERE f.org_id=%s AND CASE WHEN %s THEN f.payroll_difference WHEN %s THEN f.campus_id=%s ELSE f.requester_id=%s END
                ORDER BY (f.status='pending') DESC,f.requested_at DESC""",
                (staff and not differences,actor['id'],actor['org_id'],differences,staff,actor.get('campus_id'),actor['id'])).fetchall()
            return {'items':rows}
        return self.command(token,'user',run)

    @staticmethod
    def _check_fix(fact,status,revision,now):
        if not fact or not fact['campus_id'] or not fact['expected'] or fact['state']!='scheduled':
            raise Problem(409,'fix_roster','该课或应到名单已变更，请重新核对')
        if fact['starts_at']>now:
            raise Problem(409,'fix_future','开课后才能申请考勤纠错')
        if fact['status']!=status or fact['attendance_revision']!=revision:
            raise Problem(409,'fix_changed','考勤已变化，请退回原申请并刷新课堂')

    def request_attendance_fix(self,token,data):
        def run(db,actor):
            self._require_teacher(actor)
            org,ref,reason = actor['org_id'],data['command_ref'],data['reason'].strip()
            if not reason:
                raise Problem(422,'fix_reason','请填写考勤纠错原因')
            self._lock_command(db,actor,ref)
            self._lock_lesson_schedule(db,org)
            fact = self._lesson_student(db,org,data['lesson_id'],data['student_id'],allow_unreviewed_balance=True)
            if not fact:
                raise Problem(404,'fix_missing','未找到本节学生')
            self._teacher_lesson_allowed(db,actor,fact['lesson_id'],fact['class_id'])
            digest = _digest(['attendance_fix',data])
            prior = self._prior(db,actor,ref,digest)
            if prior:
                return prior
            now,key = self.clock(),uid()
            self._check_fix(fact,data['from_status'],data['expected_revision'],now)
            if not db.execute("""INSERT INTO attendance_fix_requests
                (id,org_id,campus_id,lesson_id,student_id,requester_id,requested_at,reason,from_status,original_revision,charge_units)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT DO NOTHING""",
                (key,org,fact['campus_id'],fact['lesson_id'],fact['student_id'],actor['id'],now,reason,
                 fact['status'],fact['attendance_revision'],fact['charge_units'])).rowcount:
                raise Problem(409,'fix_pending','该生本节已有待审申请，请到考勤纠错查看')
            result = dict(id=key,status='pending',duplicate=False)
            self._audit(db,actor,'attendance_fix_requested',key,{'lesson_id':fact['lesson_id']},now)
            self._save_command(db,actor,ref,digest,result,now)
            return result
        return self.command(token,'user',run)

    def decide_attendance_fix(self,token,request_id,data):
        def run(db,actor):
            self._require_campus_administrator(actor)
            org,campus = actor['org_id'],actor['campus_id']
            self._lock_lesson_schedule(db,org)
            row = db.execute("""SELECT * FROM attendance_fix_requests
                WHERE org_id=%s AND campus_id=%s AND id=%s FOR UPDATE""",(org,campus,request_id)).fetchone()
            if not row:
                raise Problem(404,'fix_missing','找不到本校区的申请')
            if row['requester_id']==actor['id']:
                raise Problem(403,'own_request','请另一位校区管理员复核')
            action,reason = data['action'],data['reason'].strip()
            if action not in ('approved','rejected') or not reason:
                raise Problem(422,'fix_reason','请填写审核意见')
            if row['status']!='pending':
                if (row['status'],row['decided_by'],row['decision_reason'])==(action,actor['id'],reason):
                    return {'status':action,'duplicate':True}
                raise Problem(409,'fix_decided','已审核，请刷新')
            now,event,difference = self.clock(),None,False
            if action=='approved':
                student,lesson = row['student_id'],row['lesson_id']
                fact = self._lesson_student(db,org,lesson,student,allow_unreviewed_balance=True)
                self._check_fix(fact,row['from_status'],row['original_revision'],now)
                if fact['campus_id']!=campus or fact['charge_units']!=row['charge_units']:
                    raise Problem(409,'fix_changed','校区或扣课规则已改变，请退回后重新申请')
                day = datetime.fromtimestamp(fact['starts_at'],CHINA_TZ).date()
                month = day.strftime('%Y-%m')
                db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('payroll:'+org+':'+month,))
                difference = bool(db.execute("""SELECT 1 FROM payroll_runs WHERE org_id=%s AND month=%s
                    UNION ALL SELECT 1 FROM teaching_fee_reviews WHERE org_id=%s AND campus_id=%s
                    AND status IN ('approved','settled') AND ((period='month' AND period_start IN (%s,%s))
                    OR (period='week' AND period_start=%s)) LIMIT 1""",
                    (org,month,org,campus,month,month+'-01',(day-timedelta(days=day.weekday())).isoformat())).fetchone())
                undo = row['from_status']=='arrived'
                if undo and fact['charge_units']:
                    debit = db.execute("""SELECT b.units_delta FROM attendance_records a JOIN attendance_events e
                        ON a.org_id=e.org_id AND a.last_event_id=e.id JOIN balance_ledger b
                        ON b.org_id=e.org_id AND b.student_id=e.student_id AND b.source_event_id=e.event_ref
                        WHERE a.org_id=%s AND a.lesson_id=%s AND a.student_id=%s AND b.kind IN ('checkin','makeup')""",
                        (org,lesson,student)).fetchone()
                    if not debit or debit['units_delta']!=-fact['charge_units']:
                        raise Problem(409,'fix_ledger','原扣课流水不一致，未返还，请核对')
                ref = 'attendance-fix:'+request_id
                event = self._event(db,actor,fact,'revoke' if undo else 'makeup',ref,reason,now,now)
                db.execute("""UPDATE attendance_records SET status=%s,revision=revision+1,last_event_id=%s,updated_at=%s
                    WHERE org_id=%s AND lesson_id=%s AND student_id=%s""",
                    ('missing' if undo else 'arrived',event,now,org,lesson,student))
                self._debit(db,actor,dict(fact,charge_units=-fact['charge_units']) if undo else fact,
                            'reversal' if undo else 'makeup',ref,fact['balance_revision'],now,reason)
                if undo:
                    db.execute("""UPDATE notification_outbox SET status='failed',last_error='考勤已撤销'
                        WHERE org_id=%s AND student_id=%s AND source_event_id=%s AND kind='attendance' AND status='pending'""",
                        (org,student,lesson))
            db.execute("""UPDATE attendance_fix_requests SET status=%s,decided_by=%s,decided_at=%s,
                decision_reason=%s,event_id=%s,payroll_difference=%s WHERE id=%s""",
                (action,actor['id'],now,reason,event,difference,request_id))
            self._audit(db,actor,'attendance_fix_'+action,request_id,{'event_id':event,'payroll_difference':difference},now)
            return {'status':action,'payroll_difference':difference,'duplicate':False}
        return self.command(token,'user',run)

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
            return {'items': [dict(row, can_decide=writable and actor['id']!=row['requester_id'] and row['status']=='pending') for row in rows]}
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
            if row['requester_id']==actor['id']:
                raise Problem(403,'own_request','本人申请需要其他管理员审核')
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
            rows = db.execute('''SELECT a.id,a.requester_id,a.status,a.reason,a.created_at,a.decided_at,a.decision_reason,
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
            return {'items': [dict(row,can_decide=staff and row['requester_id']!=actor['id'] and row['status']=='pending') for row in rows]}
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

    def _clear_long_absence_rosters(self, db, row, approved_at, *, week_only=False, preview=False):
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
            starts_from=start, ends_before=end if week_only else None, finalized_ranges=finalized, preview=preview)
        return dict(rosters, effective_week_start=week)

    def _absence_impact(self, db, row, now):
        preview = self._clear_long_absence_rosters(db, row, now, preview=True)
        preview['impact_key'] = _digest([row['student_id'],row['source_class_id'],preview])
        return preview

    def long_absence_impact(self, token, *, request_id=None, student_id=None, class_id=None):
        def run(db, actor):
            self._lock_lesson_schedule(db, actor['org_id'])
            if request_id is not None:
                row = self._scoped_long_absence(db,actor,request_id)
                if row['status']!='pending':
                    raise Problem(409,'long_absence_changed','申请已经处理，请刷新')
            else:
                self._require_teacher(actor)
                self._teacher_student(db,actor,student_id,class_id)
                source = db.execute("""SELECT campus_id FROM classes WHERE org_id=%s AND id=%s
                    AND archived_at IS NULL""",(actor['org_id'],class_id)).fetchone()
                if not source or not source['campus_id']:
                    raise Problem(409,'long_absence_source','请先核对班级归属')
                row = dict(org_id=actor['org_id'],campus_id=source['campus_id'],student_id=student_id,source_class_id=class_id)
            return self._absence_impact(db,row,self.clock())
        return self.command(token,'user',run)

    def decide_student_long_absence(self, token, request_id, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            org = actor['org_id']
            self._lock_lesson_schedule(db, org)
            row = self._scoped_long_absence(db, actor, request_id, lock=True)
            if row['requester_id']==actor['id']:
                raise Problem(403,'own_request','本人申请需要其他管理员审核')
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
                if data.get('impact_key') != self._absence_impact(db,row,now)['impact_key']:
                    raise Problem(409,'long_absence_impact_changed','生效周或课次状态有变化，请重新打开审核并核对')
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
            return {'items': self._long_absence_restore_classes(db, row),
                    'today': datetime.fromtimestamp(self.clock(), CHINA_TZ).date().isoformat()}
        return self.command(token, 'user', run)

    def _restore_plan(self, db, actor, row, class_id, first_day, now, *, lock=False):
        if row['status'] != 'approved':
            raise Problem(409, 'long_absence_changed', '该记录当前不能恢复上课，请刷新列表')
        org, student_id = row['org_id'], row['student_id']
        student = db.execute('''SELECT s.id,b.units AS balance_units FROM students s
            LEFT JOIN student_balances b ON b.org_id=s.org_id AND b.student_id=s.id
            WHERE s.org_id=%s AND s.id=%s AND s.archived_at IS NULL''' + (' FOR UPDATE OF s' if lock else ''),
            (org, student_id)).fetchone()
        if not student:
            raise Problem(409, 'long_absence_student_archived', '学生档案已归档，请先核对学籍')
        targets = self._long_absence_restore_classes(db, row, class_id=class_id)
        if not class_id or not targets:
            raise Problem(422, 'long_absence_target', '请选择本校区可恢复且学生尚未加入的班级')
        try:
            day = date.fromisoformat(first_day)
            if day.isoformat()!=first_day or day < datetime.fromtimestamp(now, CHINA_TZ).date():
                raise ValueError
        except (ValueError, TypeError):
            raise Problem(422, 'restore_date', '复课日期请选择北京时间今天或之后的日期') from None
        start = midnight(day)
        lessons = db.execute('''SELECT l.id,l.class_id,l.starts_at,l.ends_at,c.name AS class_name,
                cr.charge_units AS default_charge_units,cr.revision AS charge_rule_revision
            FROM lessons l JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
            LEFT JOIN lesson_charge_rules cr ON cr.org_id=l.org_id AND cr.lesson_id=l.id
            WHERE l.org_id=%s AND l.class_id=%s AND l.state='scheduled' AND l.starts_at>%s
            ORDER BY l.starts_at,l.id''' + (' FOR UPDATE OF l' if lock else ''),
            (org, class_id, now)).fetchall()
        plan = self._roster_plan(db, actor, student_id, [r for r in lessons if r['starts_at']>=start])
        plan.update(first_day=first_day, roster_from=start, class_name=targets[0]['name'],
                    balance_units=student['balance_units'],
                    earlier=[dict(id=r['id'], starts_at=r['starts_at']) for r in lessons if r['starts_at']<start])
        plan['impact_key'] = _digest([row['id'],student_id,targets[0],plan])
        return plan

    def restore_preview(self, token, request_id, class_id, first_day):
        def run(db, actor):
            row = self._scoped_long_absence(db, actor, request_id)
            return self._restore_plan(db, actor, row, class_id, first_day, self.clock())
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
            student_id, class_id, now = row['student_id'], data['class_id'], self.clock()
            rosters = self._restore_plan(db, actor, row, class_id, data['first_day'], now, lock=True)
            if rosters['impact_key'] != data['impact_key']:
                raise Problem(409, 'restore_plan_changed', '课次、班级或余额已变化，请重新预览后确认')
            db.execute('''INSERT INTO student_class_enrollments
                (id,org_id,student_id,class_id,joined_at,left_at,created_at,roster_from)
                VALUES(%s,%s,%s,%s,%s,NULL,%s,%s)''',
                (uid(), org, student_id, class_id, now, now, rosters['roster_from']))
            db.execute('UPDATE students SET active=TRUE WHERE org_id=%s AND id=%s', (org, student_id))
            self._bump_long_absence_student_version(db, org, student_id, now)
            for lesson in rosters['ready_lessons']:
                db.execute('''INSERT INTO lesson_students(org_id,class_id,lesson_id,student_id,expected,charge_units)
                    VALUES(%s,%s,%s,%s,TRUE,%s)''', (org, class_id, lesson['lesson_id'], student_id, lesson['charge_units']))
                db.execute('''INSERT INTO attendance_records(org_id,lesson_id,student_id,status,revision,last_event_id,updated_at)
                    VALUES(%s,%s,%s,'missing',0,NULL,%s)''', (org, lesson['lesson_id'], student_id, now))
            db.execute('''UPDATE student_long_absences SET status='restored',restored_class_id=%s,restored_by=%s,restored_at=%s
                WHERE org_id=%s AND id=%s''', (class_id, actor['id'], now, org, request_id))
            result = {'id': request_id, 'status': 'restored', 'class_id': class_id, 'class_name': rosters['class_name'],
                      'first_day': rosters['first_day'],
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
                  AND NOT EXISTS (SELECT 1 FROM lesson_teachers lt WHERE lt.org_id=t.org_id
                      AND lt.lesson_id=%s AND lt.user_id=t.user_id)
                ORDER BY cp.name,u.display_name,u.id''', (actor['org_id'], actor['campus_id'], lesson_id)).fetchall()
            return {'items': items}
        return self.command(token, 'user', run)

    def request_cross_campus_lesson(self, token, lesson_id, data):
        def run(db, actor):
            self._require_campus_administrator(actor)
            org_id, now = actor['org_id'], self.clock()
            reference = data['command_ref']
            digest = _digest(['cross_campus_lesson', lesson_id,
                              {k:v for k,v in data.items() if k!='replaced_teacher_id' or v is not None}])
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
            self._require_pristine_future_lesson(db, actor, lesson, now)
            slot = self._replacement_slot(db, org_id, lesson_id, data.get('replaced_teacher_id'))
            if db.execute('SELECT 1 FROM lesson_teachers WHERE org_id=%s AND lesson_id=%s AND user_id=%s',
                          (org_id, lesson_id, data['teacher_id'])).fetchone():
                raise Problem(409, 'original_teacher', '该教师已是本节原任课教师，请改选其他教师')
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
                 expected_version,reason,created_at,replaced_teacher_id) VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT DO NOTHING RETURNING id,status''',
                (org_id, uid(), lesson_id, data['teacher_id'], lesson['campus_id'], teacher['campus_id'],
                 actor['id'], lesson['version'], data['reason'], now, slot)).fetchone()
            if not row:
                raise Problem(409, 'cross_campus_request_pending', '这节课已有待确认的跨校区申请')
            result = dict(row, duplicate=False)
            self._audit(db, actor, 'cross_campus_lesson_requested', row['id'], {'reason': data['reason'], 'replaced_teacher_id':slot}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def cross_campus_lesson_requests(self, token):
        def run(db, actor):
            self._require_campus_operations(actor, read_only=True)
            campus_id = actor.get('campus_id')
            items = db.execute('''SELECT r.*,l.starts_at,l.ends_at,c.name AS class_name,u.display_name AS teacher_name,
                    host.name AS host_campus_name,source.name AS teacher_campus_name,
                    orig.display_name AS replaced_teacher_name,decider.display_name AS decider_name
                FROM cross_campus_lesson_requests r JOIN lessons l ON l.org_id=r.org_id AND l.id=r.lesson_id
                JOIN classes c ON c.org_id=l.org_id AND c.id=l.class_id
                JOIN users u ON u.org_id=r.org_id AND u.id=r.teacher_id
                LEFT JOIN users orig ON orig.org_id=r.org_id AND orig.id=r.replaced_teacher_id
                LEFT JOIN users decider ON decider.org_id=r.org_id AND decider.id=r.decided_by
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
                    'replaced_teacher_id':row['replaced_teacher_id'],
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
            return {'id': request_id, 'status': data['action'], 'user_id': user_id, 'duplicate': False,
                    **({k:created[k] for k in ('activation_code','activation_expires_at') if k in created} if user_id else {})}
        return self.command(token, 'user', run)

    @staticmethod
    def _require_payroll_reviewer(actor):
        if 'performance_reviewer' not in actor['roles']:
            raise Problem(403, 'payroll_reviewer_required', '需要绩效审核员身份')

    @staticmethod
    def _campus_payroll_checks(db, org_id, month, items):
        reviews = db.execute("""SELECT f.campus_id,f.status,f.version,f.snapshot,c.name
            FROM teaching_fee_reviews f JOIN campuses c ON c.org_id=f.org_id AND c.id=f.campus_id
            WHERE f.org_id=%s AND f.period='month' AND f.period_start=%s
            ORDER BY f.campus_id FOR SHARE OF f""",(org_id,month+'-01')).fetchall()
        groups = {}
        def add(campus,name,side,teacher,lesson):
            group = groups.setdefault(campus,dict(name=name or '未分配校区',old={},current={}))
            group[side][teacher['id'],lesson['id']] = dict(
                teacher=teacher['display_name'],class_name=lesson['class_name'], starts_at=lesson['starts_at'],
                arrived=lesson['arrived_count'],rate=lesson['rate_cents'],amount=lesson['total_cents'])
        for teacher in items:
            for lesson in teacher['lessons']:
                add(lesson['campus_id'],lesson['lesson_campus_name'],'current',teacher,lesson)
        for review in reviews:
            campus = review['campus_id']
            groups.setdefault(campus,dict(name=review['name'],old={},current={}))
            groups[campus].update(status=review['status'],version=review['version'])
            for teacher in review['snapshot'].get('items',[]):
                for lesson in teacher['lessons']:
                    add(campus,review['name'],'old',teacher,lesson)
        checks = []
        for campus,g in sorted(groups.items(),key=lambda pair:pair[0] or ''):
            old,current = g.pop('old'),g.pop('current')
            changes = []
            for key in sorted(old.keys()|current.keys()):
                before,after = old.get(key),current.get(key)
                if before!=after or after and after['rate'] is None:
                    changes.append(dict(lesson_id=key[1],teacher_id=key[0],before=before,after=after))
            checks.append(dict(g,campus_id=campus,changes=changes,
                reviewed_cents=sum(r['amount'] or 0 for r in old.values()) if 'status' in g else None,
                current_cents=sum(r['amount'] or 0 for r in current.values())))
        return checks

    def _payroll_calculation(self, db, org_id, month):
        first, start, end = self._monthly_period(month)
        now = self.clock()
        data = self._teaching_fee_data(db, org_id, now, 'month', first.isoformat())
        claims = db.execute(f'''WITH enrollment AS (
                SELECT b.enrollment_id,b.recipient_id,coalesce(adj.cents,b.cents) AS cents,b.split_teachers,
                       e.recommended_teacher_id,e.trial_teacher_id,
                       coalesce(rr.referral_percent,50) AS pct
                FROM enrollment_bonus_claims b JOIN enrollment_records e ON e.org_id=b.org_id AND e.id=b.enrollment_id
                LEFT JOIN campus_reward_rules rr ON rr.id=b.rule_id
                LEFT JOIN approved_reward_amounts adj ON adj.org_id=b.org_id AND adj.kind='enrollment' AND adj.receipt_id=b.enrollment_id
                WHERE b.org_id=%s AND b.month=%s AND b.status='confirmed' AND coalesce(adj.cents,b.cents)>0
                UNION ALL
                SELECT enrollment_id,NULL,cents,TRUE,recommended_teacher_id,trial_teacher_id,50
                FROM workbench_historical_enrollment_rewards WHERE org_id=%s AND month=%s AND status='confirmed'
            ), payouts AS (
                SELECT enrollment_id,recipient_id,cents AS enrollment_cents,0 AS renewal_cents
                FROM enrollment WHERE NOT split_teachers
                UNION ALL
                SELECT enrollment_id,recommended_teacher_id,cents::bigint*pct/100,0 FROM enrollment WHERE split_teachers
                UNION ALL
                SELECT enrollment_id,trial_teacher_id,cents-cents::bigint*pct/100,0 FROM enrollment WHERE split_teachers
                UNION ALL
                SELECT NULL,r.followup_teacher_id,0,coalesce(adj.cents,rr.renewal_cents,r.renewal_bonus_cents) FROM {RENEWAL_REPORT_SOURCE}
                LEFT JOIN approved_reward_amounts adj ON adj.org_id=r.org_id AND adj.kind='renewal' AND adj.receipt_id=r.id
                LEFT JOIN pending_renewal_rules pending ON pending.renewal_id=r.id
                LEFT JOIN campus_reward_rules rr ON rr.id=pending.rule_id
                WHERE r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s AND coalesce(adj.cents,rr.renewal_cents,r.renewal_bonus_cents)>0
                UNION ALL
                SELECT NULL,followup_teacher_id,0,renewal_bonus_cents FROM workbench_historical_registrations
                WHERE org_id=%s AND occurred_on>=%s AND occurred_on<%s AND renewal_bonus_cents>0
            )
            SELECT p.recipient_id,u.display_name,u.active,count(DISTINCT p.enrollment_id) AS enrollment_bonus_count,
                   sum(p.enrollment_cents)::bigint AS enrollment_bonus_cents,sum(p.renewal_cents) AS renewal_bonus_cents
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
        pending += self._pending_reward_adjustments(db,org_id,month)
        pending += db.execute(f"""SELECT count(*) AS n FROM {RENEWAL_REPORT_SOURCE}
            JOIN pending_renewal_rules p ON p.renewal_id=r.id WHERE p.rule_id IS NULL
            AND r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s""",
            (org_id,start,end)).fetchone()['n']
        refunds = db.execute("""SELECT r.id,r.source_ref,r.kind,r.amount_cents,r.status,c.name AS campus_name,
                   r.original->>'name' AS student_name,r.original->>'bonus' AS original_bonus
            FROM receipt_refunds r JOIN campuses c ON c.org_id=r.org_id AND c.id=r.campus_id
            WHERE r.org_id=%s AND r.original_month=%s AND r.status<>'rejected' ORDER BY r.id""",
            (org_id,month)).fetchall()
        checks = self._campus_payroll_checks(db,org_id,month,items)
        return {'month': month, 'closed': now >= end and data['closed'], 'items': items,
                'campus_checks': checks, 'refunds':refunds, 'pending_bonus_count': pending,
                'source_digest': _digest([month, items, checks, pending, refunds])}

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
            self._lock_lesson_schedule(db,org_id)
            self._lock_workbench_payroll(db, org_id, month)
            calculation = self._payroll_calculation(db, org_id, month)
            if not calculation['closed']:
                raise Problem(409, 'payroll_open_period', '请在月份结束、当月课次完成后发放工资单')
            if calculation['source_digest'] != data['source_digest']:
                raise Problem(409, 'payroll_changed', '课时费或业务奖励已变化，请刷新后重新核对')
            if calculation['pending_bonus_count']:
                raise Problem(409, 'payroll_bonus_pending', '请先核对本月纳新、续费奖励及调整申请')
            items = calculation['items']
            if not items:
                raise Problem(409, 'payroll_empty', '该月没有可发放工资单的教师')
            note = data.get('review_note','').strip()
            if calculation['refunds'] and not note:
                raise Problem(409,'payroll_refunds','请先核对本月退款对奖励的影响并填写处理说明')
            if any(row.get('status') and row['changes'] for row in calculation['campus_checks']) and not note:
                raise Problem(409,'payroll_review_mismatch','校区审核单与最新课次不一致，请核对并填写差异处理说明')
            if any(not row['reason'].strip() for row in data['adjustments']):
                raise Problem(422,'payroll_reason','请填写每笔工资调整的原因')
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
            self._audit(db, actor, 'payroll_published', month, {'teacher_count': len(items),'review_note':note,'campus_checks':calculation['campus_checks'],'refunds':calculation['refunds']}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def payroll_question(self, token, month, text, teacher_id=None):
        self._monthly_period(month)
        def run(db,actor):
            org,user = actor['org_id'],actor['id']
            content = text.strip()
            if not content or len(content)>500:
                raise Problem(422,'payroll_text','请填写 1 至 500 字的说明')
            if teacher_id is None:
                if not actor['roles'] & {'teacher','campus_admin'}:
                    raise Problem(403,'payroll_question_scope','请以工资单收件人身份提交')
                changed = db.execute("""INSERT INTO payroll_questions(org_id,month,teacher_id,question,asked_at)
                    SELECT org_id,month,teacher_id,%s,%s FROM payroll_statements
                    WHERE org_id=%s AND month=%s AND teacher_id=%s ON CONFLICT DO NOTHING""",
                    (content,self.clock(),org,month,user)).rowcount
            else:
                self._require_payroll_reviewer(actor)
                if teacher_id==user:
                    raise Problem(403,'own_request','请其他审核员回复')
                changed = db.execute("""UPDATE payroll_questions SET answer=%s,answered_at=%s,answered_by=%s
                    WHERE org_id=%s AND month=%s AND teacher_id=%s AND answer IS NULL""",
                    (content,self.clock(),user,org,month,teacher_id)).rowcount
            if not changed:
                raise Problem(409,'payroll_question_changed','未找到对应工资单或异议已处理，请刷新')
            self._audit(db,actor,'payroll_replied' if teacher_id else 'payroll_question',teacher_id or user,
                        {'month':month},self.clock())
            return {'saved':True}
        return self.command(token,'user',run)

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
                    p.adjustment_reason,p.final_cents,p.snapshot,r.published_at,p.enrollment_bonus_cents,p.renewal_bonus_cents,
                    q.question,q.asked_at,q.answer,q.answered_at
                FROM payroll_statements p JOIN payroll_runs r ON r.org_id=p.org_id AND r.month=p.month
                LEFT JOIN payroll_questions q ON q.org_id=p.org_id AND q.month=p.month AND q.teacher_id=p.teacher_id
                WHERE p.org_id=%s AND p.month=%s AND (%s::text IS NULL OR p.teacher_id=%s)
                ORDER BY p.display_name,p.teacher_id''', (actor['org_id'], selected, teacher, teacher)).fetchall()
            return {'month': selected, 'months': [row['month'] for row in months], 'items': items,
                    'total_cents': sum(row['final_cents'] for row in items)}
        return self.command(token, 'user', run)
