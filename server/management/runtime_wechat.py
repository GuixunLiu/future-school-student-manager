"""Single-class pilot for WeChat guardian binding and attendance notices."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import re
import secrets
from threading import Lock
from urllib.error import URLError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from psycopg.types.json import Jsonb

from business.security import token_digest
from business.store import Problem, uid


CHINA = timezone(timedelta(hours=8))
INVITE_LIFETIME = 24 * 3600
SESSION_LIFETIME = 8 * 3600
APPLICATION_LIFETIME = 7 * 86400
APPLICATION_FIELDS = ('campus_name', 'class_name', 'student_name', 'guardian_name', 'relationship')
GUARDIAN_RELATIONSHIPS = ('父亲', '母亲', '其他监护人')
WECHAT_API = 'https://api.weixin.qq.com'
PARENT_PATH = '/v1/wechat/parents'


class WechatFailure(Exception):
    """A provider failure expressed without tokens or personal data."""


class WechatGateway:
    def __init__(self, app_id, secret, template_id, origin, org_id, class_id, clock):
        self.app_id, self.secret, self.template_id = app_id, secret, template_id
        self.origin, self.org_id, self.class_id, self.clock = origin, org_id, class_id, clock
        self._lock = Lock()
        self._token, self._expires = None, 0

    @classmethod
    def from_environment(cls, env, clock):
        if env.get('RUNTIME_WECHAT_PILOT_ENABLED') != '1':
            return None
        keys = ('APP_ID', 'APP_SECRET', 'ATTENDANCE_TEMPLATE_ID', 'PUBLIC_ORIGIN', 'PILOT_ORG_ID', 'PILOT_CLASS_ID')
        values = [env.get('RUNTIME_WECHAT_' + key, '') for key in keys]
        if not all(values) or not re.fullmatch(r'wx[a-fA-F0-9]{16}', values[0]):
            raise RuntimeError('The WeChat pilot requires all account and class settings')
        url = urlsplit(values[3])
        if url.scheme != 'https' or not url.hostname or values[3] != f'https://{url.hostname}':
            raise RuntimeError('The WeChat pilot requires an HTTPS public origin')
        return cls(*values, clock)

    def authorize_url(self, state):
        params = dict(appid=self.app_id, redirect_uri=self.origin + PARENT_PATH + '/callback',
                      response_type='code', scope='snsapi_base', state=state)
        return 'https://open.weixin.qq.com/connect/oauth2/authorize?' + urlencode(params) + '#wechat_redirect'

    @staticmethod
    def _request(path, *, query=None, body=None):
        url = WECHAT_API + path + ('?' + urlencode(query) if query else '')
        data = json.dumps(body, ensure_ascii=False).encode('utf-8') if body is not None else None
        request = Request(url, data=data, headers={'Content-Type': 'application/json'} if data else {})
        try:
            with urlopen(request, timeout=6) as response:
                result = json.loads(response.read(65536))
        except (URLError, OSError, ValueError):
            raise WechatFailure('request_outcome_unknown') from None
        if not isinstance(result, dict):
            raise WechatFailure('provider_reply_invalid')
        return result

    @staticmethod
    def _check(result):
        code = result.get('errcode', 0)
        if code:
            raise WechatFailure(f'wechat_{code}' if type(code) is int else 'provider_reply_invalid')
        return result

    def get_openid(self, code):
        result = self._check(self._request('/sns/oauth2/access_token', query=dict(
            appid=self.app_id, secret=self.secret, code=code, grant_type='authorization_code')))
        openid = result.get('openid')
        if not isinstance(openid, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', openid):
            raise WechatFailure('provider_identity_invalid')
        return openid

    def _access_token(self, *, rejected=None):
        with self._lock:
            if self._token and self._expires > self.clock() and self._token != rejected:
                return self._token
            result = self._check(self._request('/cgi-bin/stable_token', body=dict(
                grant_type='client_credential', appid=self.app_id, secret=self.secret,
                force_refresh=rejected is not None)))
            token, lifetime = result.get('access_token'), result.get('expires_in')
            if not isinstance(token, str) or not token or type(lifetime) is not int or lifetime <= 0:
                raise WechatFailure('provider_token_invalid')
            self._token, self._expires = token, self.clock() + max(lifetime - 60, 0)
            return token

    def _with_access_token(self, path, *, query=None, body=None):
        token = self._access_token()
        params = dict(query or {}, access_token=token)
        result = self._request(path, query=params, body=body)
        if result.get('errcode') in (40001, 40014, 42001):
            params['access_token'] = self._access_token(rejected=token)
            result = self._request(path, query=params, body=body)
        return self._check(result)

    def is_following(self, openid):
        result = self._with_access_token('/cgi-bin/user/info', query={'openid': openid, 'lang': 'zh_CN'})
        if result.get('subscribe') not in (0, 1):
            raise WechatFailure('provider_follow_status_invalid')
        return result['subscribe'] == 1

    def send_attendance(self, openid, payload):
        values = dict(thing8=payload['student_name'][:20], time14=payload['sign_in_time'],
                      thing18=payload['class_name'][:20], character_string26=payload['charged_hours'],
                      character_string27=payload['remaining_hours'])
        response = self._with_access_token('/cgi-bin/message/template/send', body=dict(
            touser=openid, template_id=self.template_id, url=self.origin + PARENT_PATH,
            data={key: {'value': value} for key, value in values.items()}))
        message_id = response.get('msgid')
        if type(message_id) is not int or message_id <= 0:
            raise WechatFailure('provider_receipt_missing')
        return str(message_id)


def _hours(units, scale):
    return format(Decimal(units) / scale, 'f')


class WechatAttendance:
    def _pilot(self):
        if not self.wechat:
            raise Problem(404, 'wechat_pilot_unavailable', '家长微信试点暂未开放')
        return self.wechat

    @staticmethod
    def _pilot_student(db, pilot, student_id):
        return db.execute('''SELECT s.id,s.name,c.campus_id FROM student_class_enrollments m
            JOIN students s ON s.org_id=m.org_id AND s.id=m.student_id AND s.active AND s.archived_at IS NULL
            JOIN classes c ON c.org_id=m.org_id AND c.id=m.class_id AND c.archived_at IS NULL
            WHERE m.org_id=%s AND m.class_id=%s AND m.student_id=%s AND m.left_at IS NULL''',
            (pilot.org_id, pilot.class_id, student_id)).fetchone()

    def issue_wechat_parent_invite(self, token, student_id):
        pilot = self._pilot()

        def run(db, actor):
            self._require_kind(actor, 'user')
            self._require_campus_operations(actor)
            student = self._pilot_student(db, pilot, student_id) if actor['org_id'] == pilot.org_id else None
            if not student or student['campus_id'] != actor.get('campus_id'):
                raise Problem(404, 'wechat_pilot_student_missing', '该学生不在本校区试点班级')
            raw = secrets.token_urlsafe(18)
            now = self.clock()
            db.execute('''INSERT INTO wechat_parent_invites(token_hash,org_id,student_id,issued_by,expires_at)
                VALUES(%s,%s,%s,%s,%s)''', (token_digest(raw), pilot.org_id, student_id, actor['id'], now + INVITE_LIFETIME))
            self._audit(db, actor, 'wechat_parent_invite_issued', student_id, {}, now)
            return {'code': raw, 'expires_at': now + INVITE_LIFETIME, 'parent_page': pilot.origin + PARENT_PATH}

        return self.command(token, 'user', run)

    def create_wechat_parent_session(self, openid):
        pilot = self._pilot()
        raw = secrets.token_urlsafe(32)
        with self.connect() as db:
            now = self.clock()
            db.execute('DELETE FROM wechat_parent_sessions WHERE expires_at<=%s', (now,))
            db.execute('''INSERT INTO wechat_identities(org_id,openid,created_at) VALUES(%s,%s,%s)
                ON CONFLICT DO NOTHING''', (pilot.org_id, openid, now))
            db.execute('''INSERT INTO wechat_parent_sessions VALUES(%s,%s,%s,%s)''',
                       (token_digest(raw), pilot.org_id, openid, now + SESSION_LIFETIME))
        return raw

    def _parent_openid(self, db, session):
        pilot = self._pilot()
        if isinstance(session, str) and re.fullmatch(r'[A-Za-z0-9_-]{43}', session):
            row = db.execute('''SELECT openid FROM wechat_parent_sessions
                WHERE token_hash=%s AND org_id=%s AND expires_at>%s''',
                (token_digest(session), pilot.org_id, self.clock())).fetchone()
            if row:
                return row['openid']
        raise Problem(401, 'wechat_parent_sign_in_required', '请在微信内重新登录')

    def bind_wechat_parent(self, session, code):
        pilot = self._pilot()
        with self.connect() as db:
            openid = self._parent_openid(db, session)
            if not db.execute('''SELECT 1 FROM wechat_parent_invites WHERE token_hash=%s
                AND org_id=%s AND used_at IS NULL AND expires_at>%s''',
                (token_digest(code), pilot.org_id, self.clock())).fetchone():
                raise Problem(409, 'wechat_invite_invalid', '绑定码已用过、已过期或无效，请联系校区管理员')
        if not pilot.is_following(openid):
            raise Problem(409, 'wechat_follow_required', '请先关注学校服务号')
        with self.connect() as db:
            self._parent_openid(db, session)
            now = self.clock()
            invite = db.execute('''SELECT student_id FROM wechat_parent_invites
                WHERE token_hash=%s AND org_id=%s AND used_at IS NULL AND expires_at>%s FOR UPDATE''',
                (token_digest(code), pilot.org_id, now)).fetchone()
            if not invite or not self._pilot_student(db, pilot, invite['student_id']):
                raise Problem(409, 'wechat_invite_invalid', '绑定码已用过、已过期或无效，请联系校区管理员')
            db.execute('''INSERT INTO parent_student_bindings(id,org_id,openid,student_id,bound_at)
                VALUES(%s,%s,%s,%s,%s) ON CONFLICT(org_id,openid,student_id) WHERE unbound_at IS NULL DO NOTHING''',
                (uid(), pilot.org_id, openid, invite['student_id'], now))
            db.execute('UPDATE wechat_parent_invites SET used_at=%s WHERE token_hash=%s', (now, token_digest(code)))

    def wechat_parent_students(self, session):
        pilot = self._pilot()
        with self.connect() as db:
            openid = self._parent_openid(db, session)
            rows = db.execute('''SELECT b.id,b.attendance_enabled,s.name,h.units,roster.classes
                FROM parent_student_bindings b
                JOIN students s ON s.org_id=b.org_id AND s.id=b.student_id
                JOIN student_class_enrollments m ON m.org_id=b.org_id AND m.student_id=s.id
                    AND m.class_id=%s AND m.left_at IS NULL
                JOIN classes pc ON pc.org_id=m.org_id AND pc.id=m.class_id AND pc.archived_at IS NULL
                LEFT JOIN student_balances h ON h.org_id=s.org_id AND h.student_id=s.id
                CROSS JOIN LATERAL (
                    SELECT jsonb_agg(jsonb_build_object('name', c.name, 'campus', cp.name, 'course', co.name,
                                                      'annual', ap.class_id IS NOT NULL)
                                      ORDER BY cp.name,c.name,c.id) AS classes
                    FROM student_class_enrollments e
                    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id AND c.archived_at IS NULL
                    JOIN courses co ON co.org_id=c.org_id AND co.id=c.course_id
                    LEFT JOIN campuses cp ON cp.org_id=c.org_id AND cp.id=c.campus_id
                    LEFT JOIN annual_program_classes ap ON ap.org_id=c.org_id AND ap.class_id=c.id
                    WHERE e.org_id=s.org_id AND e.student_id=s.id AND e.left_at IS NULL
                ) roster
                WHERE b.org_id=%s AND b.openid=%s AND b.unbound_at IS NULL
                    AND s.active AND s.archived_at IS NULL ORDER BY s.name,b.id''',
                (pilot.class_id, pilot.org_id, openid)).fetchall()
            for row in rows:
                row['remaining_hours'] = _hours(row['units'], self.regular_charge_units) if row['units'] is not None else None
            return rows

    def wechat_parent_applications(self, session):
        pilot = self._pilot()
        with self.connect() as db:
            openid = self._parent_openid(db, session)
            return db.execute('''SELECT student_name, class_name, campus_name,
                CASE WHEN status='pending' AND created_at<=%s THEN 'expired' ELSE status END AS status
                FROM wechat_parent_applications WHERE org_id=%s AND openid=%s
                ORDER BY created_at DESC,id DESC LIMIT 12''',
                (self.clock() - APPLICATION_LIFETIME, pilot.org_id, openid)).fetchall()

    def wechat_open_classroom(self, session):
        pilot = self._pilot()
        with self.connect() as db:
            self._parent_openid(db, session)
            return db.execute('''SELECT p.name AS campus_name,c.name AS class_name
                FROM classes c JOIN campuses p ON p.org_id=c.org_id AND p.id=c.campus_id
                WHERE c.org_id=%s AND c.id=%s AND c.archived_at IS NULL
                AND EXISTS (SELECT 1 FROM teacher_classes t WHERE t.org_id=c.org_id AND t.class_id=c.id)''',
                (pilot.org_id, pilot.class_id)).fetchone()

    def apply_wechat_parent(self, session, data):
        pilot = self._pilot()
        fields = {key: data.get(key, '').strip() for key in APPLICATION_FIELDS}
        if (any(not value or len(value) > 80 for value in fields.values())
                or fields['relationship'] not in GUARDIAN_RELATIONSHIPS):
            raise Problem(422, 'wechat_application_invalid', '请填写校区、班级、姓名和监护人关系')
        with self.connect() as db:
            openid = self._parent_openid(db, session)
            db.execute('SELECT pg_advisory_xact_lock(hashtext(%s), hashtext(%s))',
                       (pilot.org_id, openid + ':wechat_application'))
            now = self.clock()
            existing = db.execute('''SELECT 1 FROM wechat_parent_applications WHERE org_id=%s AND openid=%s
                AND campus_name=%s AND class_name=%s AND student_name=%s AND status='pending' AND created_at>%s''',
                (pilot.org_id, openid, fields['campus_name'], fields['class_name'], fields['student_name'],
                 now - APPLICATION_LIFETIME)).fetchone()
            if existing:
                return
            recent = db.execute('''SELECT COUNT(*) AS total FROM wechat_parent_applications
                WHERE org_id=%s AND openid=%s AND created_at>%s''',
                (pilot.org_id, openid, now - 86400)).fetchone()
            if recent['total'] >= 5:
                raise Problem(429, 'wechat_application_limit', '今天已提交多次，请明天再试或联系任课老师')
            classroom = db.execute('''SELECT c.id FROM classes c JOIN campuses p ON p.org_id=c.org_id AND p.id=c.campus_id
                WHERE c.org_id=%s AND c.id=%s AND c.name=%s AND p.name=%s AND c.archived_at IS NULL
                AND EXISTS (SELECT 1 FROM teacher_classes t WHERE t.org_id=c.org_id AND t.class_id=c.id)''',
                (pilot.org_id, pilot.class_id, fields['class_name'], fields['campus_name'])).fetchone()
            if not classroom:
                raise Problem(422, 'wechat_application_class_invalid', '请核对校区和班级全称，或联系任课老师')
            if not pilot.is_following(openid):
                raise Problem(409, 'wechat_follow_required', '请先关注学校服务号，再提交申请')
            db.execute('''INSERT INTO wechat_parent_applications
                (id,org_id,openid,class_id,campus_name,class_name,student_name,guardian_name,relationship,created_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
                (uid(), pilot.org_id, openid, classroom['id'], *fields.values(), now))

    def wechat_teacher_can_review(self, identity):
        pilot = self.wechat
        if not pilot or pilot.org_id != identity['org_id'] or 'teacher' not in identity['roles']:
            return False
        with self.connect() as db:
            return bool(db.execute('''SELECT 1 FROM teacher_classes t JOIN classes c ON c.org_id=t.org_id AND c.id=t.class_id
                WHERE t.org_id=%s AND t.user_id=%s AND t.class_id=%s AND c.archived_at IS NULL''',
                (pilot.org_id, identity['id'], pilot.class_id)).fetchone())

    def wechat_teacher_applications(self, token):
        pilot = self._pilot()

        def run(db, actor):
            self._require_teacher(actor)
            rows = db.execute('''SELECT a.id,a.class_name,a.student_name,a.guardian_name,a.relationship,a.created_at,
                matches.students
                FROM wechat_parent_applications a JOIN teacher_classes t ON t.org_id=a.org_id
                    AND t.class_id=a.class_id AND t.user_id=%s
                JOIN classes c ON c.org_id=a.org_id AND c.id=a.class_id AND c.archived_at IS NULL
                CROSS JOIN LATERAL (
                    SELECT COALESCE(jsonb_agg(jsonb_build_object('id',s.id,'name',s.name,'external_ref',s.external_ref)
                                                 ORDER BY s.external_ref),'[]'::jsonb) AS students
                    FROM student_class_enrollments e JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id
                    WHERE e.org_id=a.org_id AND e.class_id=a.class_id AND e.left_at IS NULL
                        AND s.active AND s.archived_at IS NULL AND s.name=a.student_name
                ) matches
                WHERE a.org_id=%s AND a.org_id=%s AND a.class_id=%s AND a.status='pending' AND a.created_at>%s
                ORDER BY a.created_at,a.id LIMIT 100''',
                (actor['id'], actor['org_id'], pilot.org_id, pilot.class_id, self.clock() - APPLICATION_LIFETIME)).fetchall()
            history = db.execute('''SELECT a.class_name,a.student_name,a.status,a.decided_at
                FROM wechat_parent_applications a
                JOIN teacher_classes t ON t.org_id=a.org_id AND t.class_id=a.class_id AND t.user_id=%s
                JOIN classes c ON c.org_id=a.org_id AND c.id=a.class_id AND c.archived_at IS NULL
                WHERE a.org_id=%s AND a.org_id=%s AND a.class_id=%s AND a.decided_by=%s
                    AND a.status IN ('approved','declined')
                ORDER BY a.decided_at DESC,a.id LIMIT 50''',
                (actor['id'], actor['org_id'], pilot.org_id, pilot.class_id, actor['id'])).fetchall()
            return {'items': rows, 'history': history}

        return self.command(token, 'user', run)

    def decide_wechat_application(self, token, request_id, decision, student_id, identity_confirmed):
        pilot = self._pilot()

        def run(db, actor):
            self._require_teacher(actor)
            now = self.clock()
            application = db.execute('''SELECT a.* FROM wechat_parent_applications a
                JOIN teacher_classes t ON t.org_id=a.org_id AND t.class_id=a.class_id AND t.user_id=%s
                JOIN classes c ON c.org_id=a.org_id AND c.id=a.class_id AND c.archived_at IS NULL
                WHERE a.id=%s AND a.org_id=%s AND a.org_id=%s AND a.class_id=%s AND a.created_at>%s
                FOR UPDATE OF a FOR SHARE OF t,c''',
                (actor['id'], request_id, actor['org_id'], pilot.org_id, pilot.class_id,
                 now - APPLICATION_LIFETIME)).fetchone()
            if not application:
                raise Problem(404, 'wechat_application_missing', '没有这条待处理申请')
            if application['status'] != 'pending':
                raise Problem(409, 'wechat_application_decided', '这条申请已由任课老师处理')
            if decision == 'approved':
                if not identity_confirmed or not student_id:
                    raise Problem(422, 'wechat_application_identity_required', '请选择学生并确认已核实监护人身份')
                student = self._teacher_student(db, actor, student_id, application['class_id'], lock=True)
                if student['name'] != application['student_name'] or not self._pilot_student(db, pilot, student_id):
                    raise Problem(409, 'wechat_application_student_mismatch', '请选择与申请姓名一致的本班学生')
                db.execute('''INSERT INTO parent_student_bindings(id,org_id,openid,student_id,bound_at)
                    VALUES(%s,%s,%s,%s,%s) ON CONFLICT(org_id,openid,student_id) WHERE unbound_at IS NULL DO NOTHING''',
                    (uid(), pilot.org_id, application['openid'], student_id, now))
            db.execute('''UPDATE wechat_parent_applications SET status=%s, decided_at=%s, decided_by=%s,student_id=%s
                WHERE id=%s''', (decision, now, actor['id'], student_id if decision == 'approved' else None, request_id))
            self._audit(db, actor, 'wechat_parent_application_decided', request_id, {'status': decision}, now)
            return {'status': decision}

        return self.command(token, 'user', run)

    def set_parent_alerts(self, session, binding_id, enabled):
        pilot = self._pilot()
        with self.connect() as db:
            openid = self._parent_openid(db, session)
            changed = db.execute('''UPDATE parent_student_bindings SET attendance_enabled=%s
                WHERE org_id=%s AND id=%s AND openid=%s AND unbound_at IS NULL''',
                (enabled, pilot.org_id, binding_id, openid))
            if not changed.rowcount:
                raise Problem(404, 'binding_missing', '未找到有效绑定，请刷新页面')
            if not enabled:
                db.execute("""UPDATE notification_outbox SET status='failed',last_error='attendance_disabled'
                    WHERE org_id=%s AND binding_id=%s AND kind='attendance' AND status='pending'""",
                    (pilot.org_id, binding_id))

    def unbind_wechat_parent(self, session, binding_id):
        pilot = self._pilot()
        with self.connect() as db:
            openid = self._parent_openid(db, session)
            db.execute('''UPDATE parent_student_bindings SET unbound_at=%s WHERE id=%s AND org_id=%s
                AND openid=%s AND unbound_at IS NULL''', (self.clock(), binding_id, pilot.org_id, openid))

    def _queue_wechat_attendance(self, db, actor, fact, balance_units, occurred_at, now):
        pilot = self.wechat
        if not pilot or actor['org_id'] != pilot.org_id or fact['class_id'] != pilot.class_id or balance_units is None:
            return
        org, student_id = actor['org_id'], fact['student_id']
        student = self._pilot_student(db, pilot, student_id)
        if not student:
            return
        class_name = db.execute('SELECT name FROM classes WHERE org_id=%s AND id=%s',
                                (org, pilot.class_id)).fetchone()['name']
        payload = dict(lesson_id=fact['lesson_id'], student_name=student['name'], class_name=class_name,
            sign_in_time=datetime.fromtimestamp(occurred_at, CHINA).strftime('%Y-%m-%d %H:%M:%S'),
            charged_hours=_hours(fact['charge_units'], self.regular_charge_units),
            remaining_hours=_hours(balance_units, self.regular_charge_units))
        bindings = db.execute('''SELECT id FROM parent_student_bindings WHERE org_id=%s AND student_id=%s
            AND attendance_enabled AND unbound_at IS NULL AND bound_at<=%s FOR SHARE''',(org,student_id,occurred_at)).fetchall()
        for binding in bindings:
            db.execute('''INSERT INTO notification_outbox(id,org_id,binding_id,student_id,kind,source_event_id,
                payload,status,attempts,next_attempt_at,created_at) VALUES(%s,%s,%s,%s,'attendance',%s,%s,'pending',0,%s,%s)
                ON CONFLICT(org_id,kind,source_event_id,binding_id) DO NOTHING''',
                (uid(),org,binding['id'],student_id,fact['lesson_id'],Jsonb(payload),now,now))

    def send_next_wechat_attendance(self):
        pilot = self._pilot()
        with self.connect() as db:
            task = db.execute('''SELECT id FROM notification_outbox WHERE org_id=%s AND kind='attendance'
                AND status='pending' AND next_attempt_at<=%s ORDER BY next_attempt_at,id LIMIT 1 FOR UPDATE SKIP LOCKED''',
                (pilot.org_id,self.clock())).fetchone()
            if not task:
                return False
            db.execute("UPDATE notification_outbox SET status='sending',attempts=attempts+1 WHERE id=%s", (task['id'],))
        with self.connect() as db:
            record = db.execute('''SELECT b.openid,o.payload FROM notification_outbox o
                JOIN parent_student_bindings b ON b.org_id=o.org_id AND b.id=o.binding_id AND b.unbound_at IS NULL AND b.attendance_enabled
                JOIN attendance_records a ON a.org_id=o.org_id AND a.lesson_id=o.source_event_id
                    AND a.student_id=o.student_id AND a.status='arrived'
                JOIN lessons l ON l.org_id=a.org_id AND l.id=a.lesson_id AND l.state='scheduled' AND l.class_id=%s
                JOIN students s ON s.org_id=o.org_id AND s.id=o.student_id AND s.active AND s.archived_at IS NULL
                JOIN student_class_enrollments e ON e.org_id=s.org_id AND e.student_id=s.id
                    AND e.class_id=l.class_id AND e.left_at IS NULL
                WHERE o.id=%s FOR SHARE OF b,a,l,s,e''',(pilot.class_id,task['id'])).fetchone()
            message_id, error = None, 'binding_or_attendance_inactive'
            if record:
                try:
                    if pilot.is_following(record['openid']):
                        message_id = pilot.send_attendance(record['openid'], record['payload'])
                    else:
                        error = 'not_following'
                except WechatFailure as failure:
                    error = str(failure)
            db.execute('''UPDATE notification_outbox SET status=%s,provider_message_id=%s,last_error=%s,sent_at=%s
                WHERE id=%s AND status='sending' ''',
                ('sent' if message_id else 'failed',message_id,None if message_id else error,
                 self.clock() if message_id else None,task['id']))
        return True
