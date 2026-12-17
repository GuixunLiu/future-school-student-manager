"""Explicit identity links between independent existing student ledgers."""
from hashlib import sha256
import json

from business.store import Problem, uid


class CourseAccounts:
    def _course_accounts(self, db, actor, student_id):
        self._require_campus_administrator(actor)
        self._scope_student_write(db,actor,student_id)
        org,campus = actor['org_id'],actor['campus_id']
        rows = db.execute("""WITH source AS (
            SELECT s.name,l.person_id FROM students s LEFT JOIN course_account_links l
             ON l.org_id=s.org_id AND l.student_id=s.id AND l.campus_id=%s
            WHERE s.org_id=%s AND s.id=%s AND s.archived_at IS NULL)
            SELECT s.id,s.name,s.external_ref,l.person_id,l.campus_id AS linked_campus,
              b.units,b.revision,
              (SELECT count(*) FROM parent_student_bindings p WHERE p.org_id=s.org_id
               AND p.student_id=s.id AND p.unbound_at IS NULL) AS guardian_count,
              (SELECT count(*) FROM attendance_records a WHERE a.org_id=s.org_id
               AND a.student_id=s.id AND a.status='arrived') AS attended,
              array_agg(c.name ORDER BY c.name,c.id) AS classes,
              array_agg(DISTINCT co.name ORDER BY co.name) AS courses,
              bool_and(ac.class_id IS NOT NULL) AS annual_only,
              bool_or(ac.class_id IS NOT NULL) AS includes_annual,
              count(DISTINCT c.course_id) FILTER (WHERE ac.class_id IS NULL) AS paid_courses
            FROM source x JOIN students s ON s.org_id=%s AND s.archived_at IS NULL
            JOIN student_class_enrollments e ON e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL
            JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
            JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
            LEFT JOIN annual_program_classes ac ON ac.org_id=c.org_id AND ac.class_id=c.id
            LEFT JOIN student_balances b ON b.org_id=s.org_id AND b.student_id=s.id
            LEFT JOIN course_account_links l ON l.org_id=s.org_id AND l.student_id=s.id
            WHERE s.name=x.name OR (l.person_id=x.person_id AND l.campus_id=%s)
            GROUP BY s.org_id,s.id,s.name,s.external_ref,l.person_id,l.campus_id,b.units,b.revision
            HAVING bool_and(c.campus_id IS NOT DISTINCT FROM %s)
            ORDER BY s.id""",(campus,org,student_id,org,campus,campus)).fetchall()
        source = next((r for r in rows if r['id']==student_id),None)
        if not source or source['linked_campus'] not in (None,campus):
            raise Problem(409,'account_scope','请先核对原档案和校区归属')
        key = sha256(json.dumps([org,campus,student_id,rows],sort_keys=True).encode()).hexdigest()
        for row in rows:
            row['linked'] = row['id']==student_id or bool(source['person_id'] and row['person_id']==source['person_id'])
            row['available'] = not row['person_id'] and not row['linked']
            row.pop('linked_campus')
        return dict(items=rows,version=key,student_id=student_id)

    def course_accounts(self, token, student_id, change=None):
        def run(db,actor):
            org,campus = actor['org_id'],actor.get('campus_id')
            if change is not None:
                self._require_campus_administrator(actor)
                self._lock_lesson_schedule(db,org)
            info = self._course_accounts(db,actor,student_id)
            if change is None:
                return info
            if info['version']!=change['version']:
                raise Problem(409,'account_changed','档案或余额已变化，请重新打开核对')
            target = change['target_id']
            other = next((r for r in info['items'] if r['id']==target),None)
            if not other or target==student_id or not change['reason'].strip():
                raise Problem(422,'account_target','请核对同校区的学生档案并填写依据')
            if change['action']=='unlink' and other['linked']:
                db.execute('DELETE FROM course_account_links WHERE org_id=%s AND campus_id=%s AND student_id=%s',
                           (org,campus,target))
            elif change['action']=='link' and other['available']:
                self._link_course_account(db,actor,student_id,target,info)
            else:
                raise Problem(409,'account_changed','该档案已有关联或无法解除，请核对')
            self._audit(db,actor,'course_account_'+change['action'],student_id,
                        {'target_id':target,'reason':change['reason'].strip()},self.clock())
            return self._course_accounts(db,actor,student_id)
        return self.command(token,'user',run)

    def _link_course_account(self, db, actor, source_id, target_id, info):
        self._require_campus_administrator(actor)
        source = next(r for r in info['items'] if r['id']==source_id)
        org,campus = actor['org_id'],actor['campus_id']
        person = source['person_id'] or uid()
        for student in ([target_id] if source['person_id'] else [source_id,target_id]):
            db.execute('INSERT INTO course_account_links VALUES(%s,%s,%s,%s,%s,%s)',
                       (org,campus,person,student,self.clock(),actor['id']))
