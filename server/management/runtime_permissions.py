"""Campus boundaries and the fee review workflow for the unified runtime."""
import secrets

from psycopg import sql
from psycopg.types.json import Jsonb

from business.security import identifier, password_hash
from business.store import Problem, uid


MANAGED_STAFF_ROLES = frozenset(('account_admin', 'campus_admin', 'performance_reviewer'))
def is_blocked_password(password):
    return not isinstance(password,str) or not password.strip() or password.strip().casefold() in {
        '123456','12345678','123456789','password','qwerty','admin','admin123','111111','000000'}


def validate_new_password(password):
    if is_blocked_password(password) or len(password.encode('utf8'))>1024:
        raise Problem(422,'weak_password','请避开常用密码，选择个人专用密码')


def account_secret(password):
    if password is not None:
        raise Problem(422,'activation_required','只能生成一次性激活码，请由本人设置密码')
    code = secrets.token_urlsafe(12)
    return password_hash(code,enforce_length=False), code


def activation_receipt(db, org_id, user_id, now, code):
    if not code:
        return {}
    expiry = now + 86400
    db.execute('UPDATE users SET password_reset_required=TRUE,legacy_password=FALSE,activation_expires_at=%s WHERE org_id=%s AND id=%s',
               (expiry,org_id,user_id))
    return {'activation_code':code,'activation_expires_at':expiry}



def _lock_staff_roles(db, org_id):
    db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))",
               ('runtime-account-admin:' + org_id,))


def provision_first_owner(db, organization, login, *, owner_duties=True):
    """Assign an existing administrator from a trusted maintenance session."""
    with db.transaction():
        org = db.execute('SELECT id FROM organizations WHERE slug=%s FOR UPDATE',
                         (identifier(organization),)).fetchone()
        if not org:
            raise ValueError('Organization does not exist')
        user = db.execute('''SELECT u.id FROM users u JOIN roles r
            ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='admin'
            JOIN user_credentials c ON c.org_id=u.org_id AND c.user_id=u.id
            WHERE u.org_id=%s AND u.login=%s AND u.active AND NOT u.password_reset_required''',
            (org['id'], identifier(login))).fetchone()
        if not user:
            raise ValueError('Choose an active existing administrator with a password')
        current = db.execute("SELECT user_id FROM organization_staff_access WHERE org_id=%s AND role='owner'",
                             (org['id'],)).fetchone()
        if current:
            if current['user_id'] == user['id']:
                return
            raise ValueError('An owner is already assigned')
        db.execute("INSERT INTO organization_staff_access VALUES(%s,%s,'owner',NULL)", (org['id'], user['id']))
        if owner_duties and db.execute("""SELECT 1 FROM pg_attribute
                WHERE attrelid='organizations'::regclass AND attname='owner_manages_operations'
                AND NOT attisdropped""").fetchone():
            db.execute('UPDATE organizations SET owner_manages_operations=TRUE WHERE id=%s', (org['id'],))
        db.execute('''INSERT INTO audit_log(org_id,actor_type,actor_id,action,entity_id,detail,created_at)
            VALUES(%s,'user',%s,'staff_owner_provisioned',%s,%s,EXTRACT(EPOCH FROM clock_timestamp())::BIGINT)''',
            (org['id'], user['id'], user['id'], Jsonb({'source': 'maintenance'})))


def provision_first_administrator(db, organization, login, *, display_name=None, password=None):
    """Use a trusted maintenance session to establish the first organization administrator."""
    login = identifier(login)
    if (display_name is None) != (password is None):
        raise ValueError('Provide both a display name and password to create an account')
    with db.transaction():
        org = db.execute('SELECT id,owner_manages_operations FROM organizations WHERE slug=%s',
                         (identifier(organization),)).fetchone()
        if not org:
            raise ValueError('Organization does not exist')
        if org['owner_manages_operations']:
            raise ValueError('Organization operations are assigned to the owner')
        org_id = org['id']
        _lock_staff_roles(db, org_id)
        if db.execute("""SELECT 1 FROM organization_staff_access a
                JOIN users u ON u.org_id=a.org_id AND u.id=a.user_id AND u.active
                JOIN user_credentials c ON c.org_id=u.org_id AND c.user_id=u.id
                WHERE a.org_id=%s AND a.role='account_admin' AND NOT u.password_reset_required""",
                (org_id,)).fetchone():
            raise ValueError('An active administrator already exists')
        db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('runtime-login:' + login,))
        user = db.execute('''SELECT u.id,u.active,u.password_reset_required,a.role,
                c.user_id IS NOT NULL AS has_password FROM users u
                LEFT JOIN organization_staff_access a ON a.org_id=u.org_id AND a.user_id=u.id
                LEFT JOIN user_credentials c ON c.org_id=u.org_id AND c.user_id=u.id
                WHERE u.org_id=%s AND u.login=%s FOR UPDATE OF u''', (org_id, login)).fetchone()
        now = db.execute('SELECT EXTRACT(EPOCH FROM clock_timestamp())::BIGINT AS now').fetchone()['now']
        if display_name is None:
            if not user or not user['active'] or not user['has_password'] or user['password_reset_required']:
                raise ValueError('Choose an active account with a password')
            if user['role'] == 'owner':
                raise ValueError('The administrator must be separate from the owner')
            user_id = user['id']
        else:
            display_name = display_name.strip()
            if not display_name or len(display_name) > 80:
                raise ValueError('A display name of 1 to 80 characters is required')
            if user or db.execute('SELECT 1 FROM users WHERE login=%s', (login,)).fetchone():
                raise ValueError('This login is already in use')
            user_id = uid()
            db.execute('''INSERT INTO users(id,org_id,login,display_name,active,created_at,password_reset_required)
                VALUES(%s,%s,%s,%s,TRUE,%s,FALSE)''', (user_id, org_id, login, display_name, now))
            db.execute('INSERT INTO user_credentials VALUES(%s,%s,%s,%s)',
                       (org_id, user_id, password_hash(password, enforce_length=False), now))
        db.execute("""INSERT INTO organization_staff_access VALUES(%s,%s,'account_admin',NULL)
            ON CONFLICT(org_id,user_id) DO UPDATE SET role=EXCLUDED.role,campus_id=NULL""", (org_id, user_id))
        db.execute('UPDATE auth_sessions SET revoked_at=%s WHERE org_id=%s AND user_id=%s AND revoked_at IS NULL',
                   (now, org_id, user_id))
        db.execute("""INSERT INTO audit_log(org_id,actor_type,actor_id,action,entity_id,detail,created_at)
            VALUES(%s,'system',NULL,'staff_access_set',%s,%s,%s)""",
            (org_id, user_id, Jsonb({'role': 'account_admin', 'reason': '维护流程启用首个管理员'}), now))


class CampusPermissions:
    @staticmethod
    def _owner_manages_org(actor):
        return actor.get('owner_manages_operations', False) and 'owner' in actor['roles']

    @classmethod
    def _can_manage_organization(cls, actor):
        return cls._owner_manages_org(actor) or 'account_admin' in actor['roles']

    @classmethod
    def _require_organization_administrator(cls, actor):
        if not cls._can_manage_organization(actor):
            raise Problem(403, 'account_admin_required', '需要全校管理权限')

    @staticmethod
    def _require_campus_device_access(actor):
        if actor.get('owner_manages_operations') and (
                'campus_admin' not in actor['roles'] or not actor.get('campus_id')):
            raise Problem(403, 'campus_admin_required', '仅校区管理员可以管理本校区平板')

    @staticmethod
    def _require_campus_operations(actor, *, read_only=False):
        allowed = {'admin', 'campus_admin'}
        if read_only:
            allowed.add('owner')
        if not allowed & actor['roles']:
            raise Problem(403, 'admin_required', '需要校区管理员权限')

    @classmethod
    def _require_account_operations(cls, actor, *, organization_wide=False, read_only=False):
        allowed = {'admin', 'account_admin'}
        if not organization_wide:
            allowed.add('campus_admin')
        if read_only or cls._owner_manages_org(actor):
            allowed.add('owner')
        if not allowed & actor['roles']:
            raise Problem(403, 'admin_required', '需要账号管理权限')

    @staticmethod
    def _require_staff_view(actor):
        if not {'owner', 'account_admin'} & actor['roles']:
            raise Problem(403, 'account_admin_required', '需要老板或管理员身份')

    @classmethod
    def _can_edit_managed_account(cls, actor, staff_role):
        if actor.get('owner_manages_operations'):
            return (cls._owner_manages_org(actor) and staff_role not in {'owner', 'account_admin'}
                    or 'campus_admin' in actor['roles'] and staff_role is None)
        if not {'admin', 'account_admin'} & actor['roles'] or staff_role == 'owner':
            return False
        return staff_role is None or 'account_admin' in actor['roles']

    @staticmethod
    def _lock_account_administration(db, actor):
        _lock_staff_roles(db, actor['org_id'])
        if not db.execute("""SELECT 1 FROM organization_staff_access a
                JOIN users u ON u.org_id=a.org_id AND u.id=a.user_id AND u.active
                WHERE a.org_id=%s AND a.user_id=%s AND a.role=%s""",
                (actor['org_id'], actor['id'], 'owner' if actor.get('owner_manages_operations') else 'account_admin')).fetchone():
            raise Problem(403, 'account_admin_required', '管理员权限已变更，请重新登录')

    @staticmethod
    def _require_other_administrator(db, org_id, user_id):
        if not db.execute("""SELECT 1 FROM organization_staff_access a
                JOIN users u ON u.org_id=a.org_id AND u.id=a.user_id AND u.active
                JOIN user_credentials c ON c.org_id=u.org_id AND c.user_id=u.id
                WHERE a.org_id=%s AND a.user_id<>%s AND a.role='account_admin'
                  AND NOT u.password_reset_required LIMIT 1""",
                (org_id, user_id)).fetchone():
            raise Problem(409, 'last_administrator', '请先设置另一名可登录的管理员')

    @staticmethod
    def _require_campus_match(actor, campus_id):
        if actor.get('campus_id') is not None and actor['campus_id'] != campus_id:
            raise Problem(404, 'campus_scope', '在当前校区找不到该资料')

    def _scope_record(self, db, actor, table, record_id):
        if actor.get('campus_id') is None:
            return
        row = db.execute(sql.SQL('SELECT campus_id FROM {} WHERE org_id=%s AND id=%s').format(sql.Identifier(table)),
                         (actor['org_id'], record_id)).fetchone()
        self._require_campus_match(actor, row['campus_id'] if row else None)

    @staticmethod
    def _scope_teachers(db, actor, teacher_ids):
        if actor.get('campus_id') is None or not teacher_ids:
            return
        rows = db.execute('''SELECT user_id FROM teacher_campuses
            WHERE org_id=%s AND campus_id=%s AND user_id=ANY(%s)''',
            (actor['org_id'], actor['campus_id'], list(teacher_ids))).fetchall()
        if {row['user_id'] for row in rows} != set(teacher_ids):
            raise Problem(403, 'teacher_campus_scope', '跨校区教师安排须由管理员处理')

    @staticmethod
    def _scope_student_write(db, actor, student_id):
        if actor.get('campus_id') is None:
            return
        rows = db.execute('''SELECT DISTINCT c.campus_id FROM student_class_enrollments e
            JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
            WHERE e.org_id=%s AND e.student_id=%s AND e.left_at IS NULL''',
            (actor['org_id'], student_id)).fetchall()
        campuses = {row['campus_id'] for row in rows}
        if actor['campus_id'] not in campuses:
            raise Problem(404, 'campus_scope', '在当前校区找不到该学生')
        if len(campuses) != 1:
            raise Problem(403, 'shared_student', '跨校区学生资料须由管理员处理')

    @staticmethod
    def _campus_exists(db, org_id, campus_id):
        row = db.execute('SELECT id,name FROM campuses WHERE org_id=%s AND id=%s',
                         (org_id, campus_id)).fetchone()
        if not row:
            raise Problem(404, 'campus_missing', '未找到本机构的校区')
        return row

    def staff_access(self, token):
        def run(db, actor):
            self._require_staff_view(actor)
            rows = db.execute('''SELECT u.id,u.login,u.display_name,u.active,a.role,a.campus_id,c.name AS campus_name,
                ARRAY(SELECT x.campus_id FROM campus_admin_additional_access x
                      WHERE x.org_id=u.org_id AND x.user_id=u.id ORDER BY x.campus_id) AS additional_campus_ids
                FROM users u LEFT JOIN organization_staff_access a ON a.org_id=u.org_id AND a.user_id=u.id
                LEFT JOIN campuses c ON c.org_id=a.org_id AND c.id=a.campus_id
                WHERE u.org_id=%s
                ORDER BY a.role,u.display_name,u.id''', (actor['org_id'],)).fetchall()
            writable = self._can_manage_organization(actor)
            return {'items': [dict(row, editable=writable and row['role'] != 'owner') for row in rows]}
        return self.command(token, 'user', run)

    def owner_access_audit(self, token):
        def run(db, actor):
            self._require_staff_view(actor)
            rows = db.execute('''SELECT a.action,a.entity_id,a.created_at,u.display_name AS operator,
                    a.detail->>'reason' AS reason
                FROM audit_log a LEFT JOIN users u ON u.org_id=a.org_id AND u.id=a.actor_id
                WHERE a.org_id=%s AND (a.action IN ('staff_owner_provisioned','staff_access_set','class_campus_assigned',
                    'account_admin_retired',
                    'course_teaching_fee_changed','course_fee_proposed','course_fee_proposal_approved',
                    'course_fee_proposal_returned','teaching_fees_submitted','teaching_fees_returned',
                    'teaching_fees_approved','teaching_fees_settled','lesson_substitution_changed',
                    'student_class_approved','student_class_rejected','cross_campus_lesson_approved',
                    'cross_campus_lesson_rejected','teacher_account_approved','teacher_account_rejected','payroll_published',
                    'workbench_configured','workbench_submitted','workbench_returned','workbench_approved',
                    'workbench_published','workbench_renewal_supplemented','enrollment_bonus_confirmed','enrollment_bonus_excluded'))
                ORDER BY a.created_at DESC,a.seq DESC LIMIT 100''', (actor['org_id'],)).fetchall()
            return {'items': rows}
        return self.command(token, 'user', run)

    def set_staff_access(self, token, data):
        def run(db, actor):
            self._require_organization_administrator(actor)
            self._lock_account_administration(db, actor)
            org_id, role, campus_id = actor['org_id'], data['role'], data['campus_id']
            if role is not None and role not in MANAGED_STAFF_ROLES:
                raise Problem(403, 'staff_role_protected', '不能通过此入口设置老板身份')
            if role == 'account_admin' and actor.get('owner_manages_operations'):
                raise Problem(403, 'staff_role_retired', '系统管理员身份已停用')
            if (role == 'campus_admin') != (campus_id is not None):
                raise Problem(422, 'staff_campus_required', '校区管理员须绑定一个校区')
            if campus_id:
                self._campus_exists(db, org_id, campus_id)
            additional = data.get('additional_campus_ids')
            if additional is not None:
                if (additional and role != 'campus_admin') or campus_id in additional or len(set(additional)) != len(additional):
                    raise Problem(422, 'staff_campus_invalid', '请选择不同的附加管理校区')
                for extra_campus in additional:
                    self._campus_exists(db, org_id, extra_campus)
            login = identifier(data['login'])
            reason = data['reason'].strip()
            if not reason:
                raise Problem(422, 'staff_reason_required', '请填写操作原因')
            db.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s,0))", ('runtime-login:' + login,))
            user = db.execute('''SELECT u.id,u.active,NOT u.password_reset_required AND EXISTS(
                    SELECT 1 FROM user_credentials c WHERE c.org_id=u.org_id AND c.user_id=u.id) AS can_log_in
                FROM users u WHERE u.org_id=%s AND u.login=%s FOR UPDATE''',
                              (org_id, login)).fetchone()
            if data.get('user_id') and (not user or user['id'] != data['user_id']):
                raise Problem(409, 'account_changed', '登录账号已更新，请刷新后重新核对')
            now = self.clock()
            activation = {}
            if user:
                current = db.execute('SELECT role FROM organization_staff_access WHERE org_id=%s AND user_id=%s',
                                     (org_id, user['id'])).fetchone()
                current_role = current['role'] if current else None
                if current_role == 'owner':
                    raise Problem(409, 'staff_account_protected', '不能通过此入口调整老板身份')
                if data.get('password') or data.get('display_name'):
                    raise Problem(409, 'login_exists', '账号已存在，请只调整权限')
                user_id = user['id']
                if role == 'account_admin' and not (user['active'] and user['can_log_in']):
                    raise Problem(409, 'administrator_login_required', '请先启用账号并设置密码')
                if current_role == 'account_admin' and role != 'account_admin':
                    self._require_other_administrator(db, org_id, user_id)
            else:
                display_name = (data.get('display_name') or '').strip()
                if role is None or not display_name:
                    raise Problem(422, 'staff_account_required', '新账号需要姓名和身份')
                if db.execute('SELECT 1 FROM users WHERE login=%s', (login,)).fetchone():
                    raise Problem(409, 'login_exists', '这个登录账号已被使用')
                user_id = uid()
                db.execute('''INSERT INTO users(id,org_id,login,display_name,active,created_at,password_reset_required)
                    VALUES(%s,%s,%s,%s,TRUE,%s,FALSE)''', (user_id, org_id, login, display_name, now))
                hashed, code = account_secret(data.get('password'))
                db.execute('INSERT INTO user_credentials VALUES(%s,%s,%s,%s)', (org_id,user_id,hashed,now))
                activation = activation_receipt(db,org_id,user_id,now,code)
            if role is None:
                db.execute('DELETE FROM organization_staff_access WHERE org_id=%s AND user_id=%s', (org_id, user_id))
            else:
                db.execute('''INSERT INTO organization_staff_access VALUES(%s,%s,%s,%s)
                    ON CONFLICT(org_id,user_id) DO UPDATE SET role=EXCLUDED.role,campus_id=EXCLUDED.campus_id''',
                    (org_id, user_id, role, campus_id))
            if role != 'campus_admin' or additional is not None:
                db.execute('DELETE FROM campus_admin_additional_access WHERE org_id=%s AND user_id=%s',(org_id,user_id))
                for extra_campus in additional or ():
                    db.execute('INSERT INTO campus_admin_additional_access VALUES(%s,%s,%s)',(org_id,user_id,extra_campus))
            elif campus_id:
                db.execute('DELETE FROM campus_admin_additional_access WHERE org_id=%s AND user_id=%s AND campus_id=%s',
                           (org_id,user_id,campus_id))
            if actor.get('owner_manages_operations'):
                db.execute('''DELETE FROM workbench_campus_leads WHERE org_id=%s AND user_id=%s
                    AND NOT EXISTS (SELECT 1 FROM effective_campus_admin_access a
                        WHERE a.org_id=workbench_campus_leads.org_id AND a.user_id=workbench_campus_leads.user_id
                          AND a.campus_id=workbench_campus_leads.campus_id)''', (org_id, user_id))
                db.execute('''DELETE FROM campus_reward_reviewers WHERE org_id=%s AND user_id=%s
                    AND NOT EXISTS (SELECT 1 FROM effective_campus_admin_access a
                        WHERE a.org_id=campus_reward_reviewers.org_id AND a.user_id=campus_reward_reviewers.user_id
                          AND a.campus_id=campus_reward_reviewers.campus_id)''', (org_id, user_id))
            self._revoke_user_sessions(db, org_id, user_id, now)
            self._audit(db, actor, 'staff_access_set', user_id,
                        {'role': role, 'campus_id': campus_id, 'additional_campus_ids': additional, 'reason': reason}, now)
            return {'user_id': user_id, 'login': login, 'role': role, 'campus_id': campus_id, **activation}
        return self.command(token, 'user', run)

    def assign_class_campus(self, token, class_id, data):
        def run(db, actor):
            self._require_organization_administrator(actor)
            org_id, campus_id, now = actor['org_id'], data['campus_id'], self.clock()
            self._campus_exists(db, org_id, campus_id)
            self._lock_lesson_schedule(db, org_id)
            row = db.execute('SELECT campus_id FROM classes WHERE org_id=%s AND id=%s FOR UPDATE',
                             (org_id, class_id)).fetchone()
            if not row:
                raise Problem(404, 'class_missing', '未找到班级')
            if row['campus_id'] not in (None, campus_id):
                raise Problem(409, 'class_campus_locked', '已有校区的班级须通过新的班级安排转移')
            db.execute('UPDATE classes SET campus_id=%s WHERE org_id=%s AND id=%s', (campus_id, org_id, class_id))
            lessons = db.execute('''UPDATE lessons SET campus_id=%s WHERE org_id=%s AND class_id=%s AND campus_id IS NULL
                AND (%s OR starts_at>%s)''', (campus_id, org_id, class_id, data['include_history'], now)).rowcount
            # Existing devices remain unassigned until every granted class belongs to the same campus.
            devices = db.execute('''UPDATE devices d SET campus_id=%s WHERE d.org_id=%s AND d.campus_id IS NULL
                AND EXISTS(SELECT 1 FROM device_classes x WHERE x.org_id=d.org_id AND x.device_id=d.id AND x.class_id=%s)
                AND NOT EXISTS(SELECT 1 FROM device_classes x JOIN classes c ON c.org_id=x.org_id AND c.id=x.class_id
                    WHERE x.org_id=d.org_id AND x.device_id=d.id AND c.campus_id IS DISTINCT FROM %s)''',
                (campus_id, org_id, class_id, campus_id)).rowcount
            self._audit(db, actor, 'class_campus_assigned', class_id, {'campus_id': campus_id,
                        'include_history': data['include_history'], 'reason': data['reason']}, now)
            return {'campus_id': campus_id, 'lessons_assigned': lessons, 'devices_assigned': devices}
        return self.command(token, 'user', run)

    def course_fee_proposals(self, token):
        def run(db, actor):
            if not {'owner', 'account_admin', 'campus_admin'} & actor['roles']:
                raise Problem(403, 'fee_proposal_required', '需要费率申请权限')
            rows = db.execute('''SELECT p.id,p.rate_cents,p.fee_version,p.status,p.reason,p.decision_reason,p.effective_date,
                    c.name AS course_name,cp.name AS campus_name
                FROM course_fee_proposals p JOIN courses c ON c.org_id=p.org_id AND c.id=p.course_id
                JOIN campuses cp ON cp.org_id=p.org_id AND cp.id=p.campus_id
                WHERE p.org_id=%s AND (%s::text IS NULL OR p.campus_id=%s)
                ORDER BY p.submitted_at DESC,p.id''',
                (actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'items': rows}
        return self.command(token, 'user', run)

    def submit_course_fee_proposal(self, token, course_id, data):
        def run(db, actor):
            if 'campus_admin' not in actor['roles']:
                raise Problem(403, 'campus_admin_required', '仅校区管理员可以申请调整费率')
            org_id, campus_id, now = actor['org_id'], actor['campus_id'], self.clock()
            reference = data['command_ref']
            digest = self._course_fee_proposal_digest(course_id, data)
            self._lock_command(db, actor, reference)
            prior = self._prior(db, actor, reference, digest)
            if prior:
                return prior
            if not db.execute('SELECT 1 FROM classes WHERE org_id=%s AND campus_id=%s AND course_id=%s',
                              (org_id, campus_id, course_id)).fetchone():
                raise Problem(404, 'course_missing', '本校区没有使用该课程')
            effective_date = data.get('effective_date')
            if effective_date:
                self._course_fee_effective_at(effective_date, now)
            row = db.execute('''INSERT INTO course_fee_proposals(org_id,id,campus_id,course_id,rate_cents,
                    fee_version,status,reason,submitted_by,submitted_at,effective_date)
                VALUES(%s,%s,%s,%s,%s,%s,'submitted',%s,%s,%s,%s)
                ON CONFLICT(org_id,campus_id,course_id) WHERE status='submitted' DO NOTHING RETURNING id,status''',
                (org_id, uid(), campus_id, course_id, data['rate_cents'], data['expected_version'],
                 data['reason'], actor['id'], now, effective_date)).fetchone()
            if not row:
                raise Problem(409, 'fee_proposal_pending', '这门课程已有待处理的费率申请')
            result = dict(row, duplicate=False)
            self._audit(db, actor, 'course_fee_proposed', row['id'], {'course_id': course_id, 'campus_id': campus_id,
                        'rate_cents': data['rate_cents'], 'reason': data['reason']}, now)
            self._save_command(db, actor, reference, digest, result, now)
            return result
        return self.command(token, 'user', run)

    def decide_course_fee_proposal(self, token, proposal_id, data):
        def run(db, actor):
            self._require_organization_administrator(actor)
            org_id, action = actor['org_id'], data['action']
            proposal = db.execute('SELECT * FROM course_fee_proposals WHERE org_id=%s AND id=%s FOR UPDATE',
                                  (org_id, proposal_id)).fetchone()
            if not proposal or proposal['status'] != 'submitted':
                raise Problem(409, 'fee_proposal_changed', '费率申请已处理，请刷新后重试')
            if action == 'approved':
                self._write_course_teaching_fee(db, actor, proposal['course_id'], {
                    'rate_cents': proposal['rate_cents'], 'expected_version': proposal['fee_version'],
                    'effective_date': proposal['effective_date'].isoformat() if proposal['effective_date'] else None,
                    'reason': data['reason']}, self.clock())
            db.execute('UPDATE course_fee_proposals SET status=%s,decision_reason=%s WHERE org_id=%s AND id=%s',
                       (action, data['reason'], org_id, proposal_id))
            self._audit(db, actor, 'course_fee_proposal_' + action, proposal_id,
                        {'course_id': proposal['course_id'], 'reason': data['reason']}, self.clock())
            return {'id': proposal_id, 'status': action}
        return self.command(token, 'user', run)

    def fee_reviews(self, token, *, include_snapshots=True):
        def run(db, actor):
            self._require_fee_review_role(actor)
            fields = sql.SQL(',f.snapshot' if include_snapshots else '')
            rows = db.execute(sql.SQL('''SELECT f.id,f.campus_id,c.name AS campus_name,f.period,f.period_start,
                    f.status,f.version,f.reason,f.updated_at{}
                FROM teaching_fee_reviews f JOIN campuses c ON c.org_id=f.org_id AND c.id=f.campus_id
                WHERE f.org_id=%s AND (%s::text IS NULL OR f.campus_id=%s)
                ORDER BY f.period_start DESC,c.name,f.period''').format(fields),
                (actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            campuses = db.execute('''SELECT id,name FROM campuses WHERE org_id=%s
                AND (%s::text IS NULL OR id=%s) ORDER BY name,id''',
                (actor['org_id'], actor.get('campus_id'), actor.get('campus_id'))).fetchall()
            return {'items': rows, 'campuses': campuses}
        return self.command(token, 'user', run)

    def fee_review_detail(self, token, review_id):
        def run(db, actor):
            self._require_fee_review_role(actor)
            campus_id = actor.get('campus_id')
            row = db.execute('''SELECT version,snapshot FROM teaching_fee_reviews
                WHERE org_id=%s AND id=%s AND (%s::text IS NULL OR campus_id=%s)''',
                (actor['org_id'], review_id, campus_id, campus_id)).fetchone()
            if not row:
                raise Problem(404, 'review_missing', '未找到审核单')
            return row
        return self.command(token, 'user', run)

    def _fee_review_snapshot(self, db, org_id, now, period, date, campus_id):
        data = self._teaching_fee_data(db, org_id, now, period, date, campus_id=campus_id)
        lesson_fields = ('id', 'starts_at', 'class_name', 'lesson_campus_name', 'is_substitute',
                         'duration_minutes', 'arrived_count', 'rate_cents', 'total_cents')
        data['items'] = [
            {**{key: item[key] for key in ('id', 'display_name', 'total_cents', 'unrated_lessons')},
             'lessons': [{key: lesson[key] for key in lesson_fields} for lesson in item['lessons']]}
            for item in data['items']
        ]
        return data

    def preview_fee_review(self, token, campus_id, period, date):
        def run(db, actor):
            self._require_fee_review_role(actor)
            self._require_campus_match(actor, campus_id)
            self._campus_exists(db, actor['org_id'], campus_id)
            return self._fee_review_snapshot(db, actor['org_id'], self.clock(), period, date, campus_id)
        return self.command(token, 'user', run)

    @staticmethod
    def _require_fee_review_role(actor):
        if not {'owner', 'account_admin', 'campus_admin', 'performance_reviewer'} & actor['roles']:
            raise Problem(403, 'review_required', '需要课时费审核权限')

    def submit_fee_review(self, token, data):
        def run(db, actor):
            if not {'account_admin', 'campus_admin'} & actor['roles']:
                raise Problem(403, 'campus_admin_required', '仅管理员或校区管理员可以提交审核')
            org_id, campus_id, period = actor['org_id'], data['campus_id'], data['period']
            self._require_campus_match(actor, campus_id)
            self._campus_exists(db, org_id, campus_id)
            now = self.clock()
            snapshot = self._fee_review_snapshot(db, org_id, now, period, data['date'], campus_id)
            if not snapshot['closed']:
                raise Problem(409, 'review_period_open', '统计周期结束后才能提交')
            if any(item['unrated_lessons'] for item in snapshot['items']):
                raise Problem(409, 'review_rates_missing', '仍有课次缺少费率，请核对后再提交')
            if not snapshot['items']:
                raise Problem(409, 'review_empty', '本期没有可提交的授课记录')
            row = db.execute('''INSERT INTO teaching_fee_reviews VALUES(%s,%s,%s,%s,%s,'submitted',1,%s,%s,%s,%s)
                ON CONFLICT(org_id,campus_id,period,period_start) DO UPDATE SET status='submitted',
                    version=teaching_fee_reviews.version+1,snapshot=EXCLUDED.snapshot,updated_by=EXCLUDED.updated_by,
                    updated_at=EXCLUDED.updated_at,reason=EXCLUDED.reason
                WHERE teaching_fee_reviews.status='returned' RETURNING id,status,version''',
                (org_id, uid(), campus_id, period, snapshot['start'], Jsonb(snapshot), actor['id'], now, data['reason'])).fetchone()
            if not row:
                raise Problem(409, 'review_exists', '这个校区的本期明细已提交')
            self._audit(db, actor, 'teaching_fees_submitted', row['id'], {'version': row['version'],
                        'campus_id': campus_id, 'reason': data['reason']}, now)
            return row
        return self.command(token, 'user', run)

    def decide_fee_review(self, token, review_id, data):
        def run(db, actor):
            action = data['action']
            allowed = {'account_admin'} if action == 'settled' else {'account_admin', 'performance_reviewer'}
            if actor.get('owner_manages_operations'):
                allowed = {'performance_reviewer'}
            if not allowed & actor['roles']:
                raise Problem(403, 'review_role_required', '当前身份无法执行这个审核操作')
            org_id, now = actor['org_id'], self.clock()
            row = db.execute('SELECT * FROM teaching_fee_reviews WHERE org_id=%s AND id=%s FOR UPDATE',
                             (org_id, review_id)).fetchone()
            if not row:
                raise Problem(404, 'review_missing', '未找到审核单')
            allowed_states = {'approved': {'submitted'}, 'returned': {'submitted', 'approved'}, 'settled': {'approved'}}
            if row['version'] != data['expected_version'] or row['status'] not in allowed_states[action]:
                raise Problem(409, 'review_changed', '审核状态已变更，请刷新后重试')
            if action == 'settled' and row['period'] != 'month':
                raise Problem(409, 'review_month_required', '仅月度审核单可以确认结算')
            if action == 'settled':
                current = self._fee_review_snapshot(db, org_id, now, 'month', row['period_start'], row['campus_id'])
                if row['snapshot'] != current:
                    raise Problem(409, 'review_snapshot_changed', '课时费明细已变化，请由审核员退回后重新提交')
            version = row['version'] + 1
            db.execute('''UPDATE teaching_fee_reviews SET status=%s,version=%s,updated_by=%s,updated_at=%s,reason=%s
                WHERE org_id=%s AND id=%s''', (action, version, actor['id'], now, data['reason'], org_id, review_id))
            self._audit(db, actor, 'teaching_fees_' + action, review_id,
                        {'version': version, 'reason': data['reason'], 'campus_id': row['campus_id']}, now)
            return {'id': review_id, 'status': action, 'version': version}
        return self.command(token, 'user', run)
