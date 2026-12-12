"""Scoped work submissions and enrollment bonuses for the PostgreSQL runtime."""
import base64
import binascii
from collections import Counter
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
import re

from psycopg import sql
from psycopg.types.json import Jsonb

from business.store import Problem, uid
from .runtime_workbench_forms import CAMPUS_WEEK_MONTH_TARGETS, FORMS, TEACHER_OPTIONS


CHINA_TZ = timezone(timedelta(hours=8))
IMAGE_PART_LIMIT = 512 * 1024
IMAGE_PARTS_MAX = 2047  # Keep assembled images below PostgreSQL's bytea limit.
CAMPUS_FORMS = tuple(key for key, form in FORMS.items() if form['owner'] == 'campus')
STAFF_ROLES = {'teacher', 'campus_admin', 'performance_reviewer', 'owner', 'account_admin', 'admin'}
MONTH_PLAN_FORMS = ('campus_plan', 'teacher_plan')
MONTH_REPORT_FORMS = ('campus_month', 'teacher_month')
TEACHER_MONTHLY_FORMS = ('teacher_plan', 'teacher_month')
CAMPUS_MONTHLY_FORMS = ('campus_plan', 'campus_month')
CAMPUS_REVIEW_FORMS = ('campus_week', *CAMPUS_MONTHLY_FORMS)
PRIOR_WEEK_FORMS = ('feedback', 'feedback_statistics', 'training')
DECEMBER_WEEKLY_PLAN_LAUNCH_WEEK = date(2026, 11, 30)
DECEMBER_WEEKLY_PLAN_TARGETS_CLOSE = date(2026, 12, 9)
WORKBENCH_RECORD_SOURCE = """FROM workbench_submissions s
    JOIN users u ON u.org_id=s.org_id AND u.id=s.submitted_by
    LEFT JOIN teacher_campuses t ON t.org_id=s.org_id AND t.user_id=s.submitted_by
        AND s.campus_id IS NULL AND s.kind IN ('teacher_plan','teacher_month')
    LEFT JOIN campuses c ON c.org_id=s.org_id AND c.id=coalesce(s.campus_id,t.campus_id)"""
RENEWAL_REPORT_SOURCE = """renewal_records r LEFT JOIN (
    SELECT DISTINCT ON (org_id,entity_id) org_id,entity_id,(detail->>'occurred_at')::bigint AS occurred_at
    FROM audit_log WHERE action='renewal_business_date_corrected'
    ORDER BY org_id,entity_id,seq DESC
) correction ON correction.org_id=r.org_id AND correction.entity_id=r.id"""
RENEWAL_REPORT_TIME = 'COALESCE(correction.occurred_at,r.occurred_at)'
RENEWAL_DETAIL_SOURCE = RENEWAL_REPORT_SOURCE + """ LEFT JOIN (
    SELECT DISTINCT ON (org_id,entity_id) org_id,entity_id,(detail->>'gifted_units')::integer AS gifted_units
    FROM audit_log WHERE action='renewal_gift_hours_classified'
    ORDER BY org_id,entity_id,seq DESC
) gifts ON gifts.org_id=r.org_id AND gifts.entity_id=r.id AND gifts.gifted_units BETWEEN 0 AND r.units_added"""
RENEWAL_DETAIL_GIFTS = 'COALESCE(r.gifted_units,gifts.gifted_units)'


def day_value(value):
    try:
        day = date.fromisoformat(value)
        if day.isoformat() != value or not 2000 <= day.year <= 2099:
            raise ValueError()
        return day
    except (ValueError, TypeError):
        raise Problem(422, 'workbench_date', '请选择有效日期') from None


def period_keys(day):
    return {'week': day - timedelta(days=day.weekday()), 'month': day.replace(day=1)}


def midnight(day):
    return int(datetime.combine(day, time.min, CHINA_TZ).timestamp())


def next_month(day):
    return (day.replace(day=28) + timedelta(days=4)).replace(day=1)


def campus_week_month(period):
    return (period + timedelta(days=3)).replace(day=1)


def campus_week_first_period(period):
    return period_keys(campus_week_month(period) + timedelta(days=3))['week']


def campus_week_target_catchup(period, now):
    return (period == DECEMBER_WEEKLY_PLAN_LAUNCH_WEEK
            and midnight(period + timedelta(days=1)) + 12 * 3600 <= now
            < midnight(DECEMBER_WEEKLY_PLAN_TARGETS_CLOSE))


def clean_value(field, value):
    label, kind = field['label'], field['type']
    text = value.strip() if isinstance(value, str) else ''
    if not text or len(text) > 1600 or '\x00' in text:
        raise Problem(422, 'workbench_field', f'请填写「{label}」')
    if kind == 'date':
        return day_value(text).isoformat()
    if kind == 'text' or (kind == 'yesno' and text in {'是', '否'}):
        return text
    limits = {'count': (0, 100_000_000, 0), 'decimal': (0, 100_000_000, 2),
              'signed': (-100_000_000, 100_000_000, 2), 'percent': (0, 100, 2)}
    if kind in limits and re.fullmatch(r'-?[0-9]{1,9}(?:\.[0-9]{1,2})?', text):
        low, high, places = limits[kind]
        try:
            number = Decimal(text)
            if number.is_finite() and low <= number <= high and number.as_tuple().exponent >= -places:
                return format(number, 'f')
        except InvalidOperation:
            pass
    raise Problem(422, 'workbench_field', f'请核对「{label}」的格式或数值')


def clean_payload(form, rows, enabled, *, old_fields=(), partial=False, required_fields=()):
    if not 1 <= len(rows) <= (200 if form.get('repeated') else 1):
        raise Problem(422, 'workbench_rows', '请填写表单项目')
    allowed = {field['key'] for field in form['fields']}
    if form.get('notes'):
        allowed.update(field['key'] + '_note' for field in form['fields'])
    result = []
    for row in rows:
        if row.keys() - allowed:
            raise Problem(422, 'workbench_field', '表单栏目已变化，请刷新后重试')
        values = {}
        for field in form['fields']:
            key = field['key']
            if partial and key not in required_fields and not row.get(key, '').strip():
                continue
            if not field['optional'] or key in enabled or key in old_fields or row.get(key):
                values[key] = clean_value(field, row.get(key))
            if form.get('notes') and row.get(key + '_note'):
                values[key + '_note'] = clean_value({'label': '备注', 'type': 'text'}, row[key + '_note'])
        result.append(values)
    return result


def decode_picture_data(encoded, limit):
    try:
        content = base64.b64decode(encoded, validate=True)
    except (ValueError, binascii.Error):
        content = b''
    if not 0 < len(content) <= limit:
        raise Problem(422, 'workbench_picture_upload', '截图分片无效，请重新提交')
    return content


def read_picture(content):
    if content.startswith(b'\x89PNG\r\n\x1a\n'):
        media_type = 'image/png'
    elif content.startswith(b'\xff\xd8\xff'):
        media_type = 'image/jpeg'
    elif content.startswith(b'RIFF') and content[8:12] == b'WEBP':
        media_type = 'image/webp'
    else:
        raise Problem(422, 'workbench_picture_type', '请选择 PNG、JPEG 或 WebP 截图')
    return media_type, content


class Workbench:
    @staticmethod
    def _workbench_settings(db, org_id):
        row = db.execute('SELECT enrollment_bonus_cents,teacher_options FROM workbench_settings WHERE org_id=%s',
                         (org_id,)).fetchone()
        return dict(row) if row else {'enrollment_bonus_cents': None, 'teacher_options': []}

    @staticmethod
    def _workbench_teacher_campus(db, actor):
        row = db.execute('SELECT campus_id FROM teacher_campuses WHERE org_id=%s AND user_id=%s',
                         (actor['org_id'], actor['id'])).fetchone()
        return row['campus_id'] if row else None

    def _workbench_scope(self, db, actor, form, *, lock_weekly_lead=False):
        owner = form['owner']
        if owner == 'reviewer' and 'performance_reviewer' in actor['roles']:
            return 'organization', None
        if owner == 'teacher' and 'teacher' in actor['roles']:
            return actor['id'], self._workbench_teacher_campus(db, actor)
        campus = actor.get('campus_id')
        if owner == 'campus' and 'campus_admin' in actor['roles'] and campus:
            scope = (actor['org_id'], campus, actor['id'])
            if form is FORMS['campus_week']:
                lock = ' FOR SHARE OF l' if lock_weekly_lead else ''
                lead = db.execute('''SELECT 1 FROM workbench_weekly_plan_leads l
                    JOIN effective_campus_admin_access a ON a.org_id=l.org_id AND a.campus_id=l.campus_id AND a.user_id=l.user_id
                    JOIN users u ON u.org_id=l.org_id AND u.id=l.user_id AND u.active
                    WHERE l.org_id=%s AND l.campus_id=%s AND l.user_id=%s''' + lock, scope).fetchone()
            else:
                lead = db.execute('SELECT 1 FROM workbench_campus_leads WHERE org_id=%s AND campus_id=%s AND user_id=%s',
                                  scope).fetchone()
            if lead:
                return campus, campus
        return None

    @staticmethod
    def _workbench_record_visible(actor, row):
        kind, status, roles = row['kind'], row['status'], actor['roles']
        reviewer = 'performance_reviewer' in roles
        same_campus = ('campus_admin' in roles and actor['campus_id'] is not None
                       and actor['campus_id'] == row['filing_campus_id'])
        if kind in TEACHER_MONTHLY_FORMS:
            return (('teacher' in roles and row['submitted_by'] == actor['id'])
                    or (same_campus and status != 'draft') or (reviewer and status == 'approved'))
        if kind == 'kpi' and not reviewer:
            return False
        return ((reviewer and status != 'draft')
                or (kind in CAMPUS_FORMS and same_campus and status != 'draft')
                or (kind in CAMPUS_FORMS and 'owner' in roles and status in ('submitted', 'approved')))

    @staticmethod
    def _workbench_can_review(actor, row):
        if row['status'] != 'submitted' or row['submitted_by'] == actor['id']:
            return False
        if row['kind'] in TEACHER_MONTHLY_FORMS:
            return ('campus_admin' in actor['roles'] and actor['campus_id'] is not None
                    and actor['campus_id'] == row['filing_campus_id'])
        return 'performance_reviewer' in actor['roles'] and FORMS[row['kind']]['owner'] != 'reviewer'

    @staticmethod
    def _workbench_feedback_teachers(db, org_id):
        teachers = db.execute("""SELECT u.id,u.display_name AS name,u.login,c.id AS campus_id,c.name AS campus_name
            FROM users u JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
            LEFT JOIN teacher_campuses t ON t.org_id=u.org_id AND t.user_id=u.id
            LEFT JOIN campuses c ON c.org_id=t.org_id AND c.id=t.campus_id
            WHERE u.org_id=%s AND u.active ORDER BY c.name,u.display_name,u.login""", (org_id,)).fetchall()
        duplicates = Counter((t['campus_id'], t['name']) for t in teachers)
        for teacher in teachers:
            login = teacher.pop('login')
            if duplicates[teacher['campus_id'], teacher['name']] > 1:
                teacher['label'] = f"{teacher['name']}（{login}）"
        return teachers

    def _workbench_feedback_rows(self, db, org_id, supplied, previous):
        teacher_ids = [row.get('teacher_id') for row in supplied]
        names = {}
        if any(teacher_ids):
            names.update((row['teacher_id'], row['teacher']) for row in previous if row.get('teacher_id'))
            names.update((teacher['id'], teacher['name']) for teacher in self._workbench_feedback_teachers(db, org_id))
        rows = [{key: value for key, value in row.items() if key != 'teacher_id'} for row in supplied]
        for row, teacher_id in zip(rows, teacher_ids):
            if teacher_id:
                if teacher_id not in names:
                    raise Problem(422, 'workbench_feedback_teacher', '教师名单已变化，请刷新后重新选择老师')
                row['teacher'] = names[teacher_id]
        cleaned = clean_payload(FORMS['feedback_statistics'], rows, ())
        for row, teacher_id in zip(cleaned, teacher_ids):
            if teacher_id:
                row['teacher_id'] = teacher_id
        return cleaned

    def _workbench_deadline(self, db, org_id, kind, period):
        if kind == 'campus_week':
            if period == DECEMBER_WEEKLY_PLAN_LAUNCH_WEEK:
                # December's first week closed before the weekly plan was enabled for all campuses.
                return midnight(DECEMBER_WEEKLY_PLAN_TARGETS_CLOSE)
            return midnight(period + timedelta(days=1)) + 12 * 3600
        month = period.replace(day=1)
        _, _, end = self._monthly_period(month.isoformat()[:7])
        if kind == 'kpi':
            return end + 14 * 86400 + 12 * 3600
        override = db.execute('SELECT last_workday FROM workbench_month_deadlines WHERE org_id=%s AND month=%s',
                              (org_id, month.isoformat()[:7])).fetchone()
        last_day = override['last_workday'] if override else datetime.fromtimestamp(end - 1, CHINA_TZ).date()
        if not override:
            last_day -= timedelta(days=max(last_day.weekday() - 4, 0))
        return midnight(last_day) + 12 * 3600

    def _workbench_filing_window(self, db, org_id, kind, period, *, subject=None):
        if kind in PRIOR_WEEK_FORMS:
            opens_at = midnight(period + timedelta(days=7))
            return opens_at, midnight(period + timedelta(days=9)) if kind == 'feedback' else None
        if kind in MONTH_PLAN_FORMS or kind in MONTH_REPORT_FORMS:
            boundary = period if kind in MONTH_PLAN_FORMS else next_month(period)
            closes_on = boundary + timedelta(days=2)
            if kind in TEACHER_MONTHLY_FORMS:
                extension = db.execute("""SELECT closes_on FROM workbench_teacher_filing_extensions
                    WHERE org_id=%s AND kind=%s AND period_key=%s""", (org_id, kind, period)).fetchone()
                if extension:
                    closes_on = max(closes_on, extension['closes_on'])
            if kind == 'teacher_plan' and subject:
                account_extension = db.execute('''SELECT closes_on FROM workbench_teacher_plan_account_extensions
                    WHERE org_id=%s AND user_id=%s AND period_key=%s''', (org_id, subject, period)).fetchone()
                if account_extension:
                    closes_on = max(closes_on, account_extension['closes_on'])
            return midnight(boundary - timedelta(days=2)), midnight(closes_on)
        return midnight(period), self._workbench_deadline(db, org_id, kind, period)

    @staticmethod
    def _workbench_plan_targets(db, org_id, kind, period, subject):
        plan = db.execute("""SELECT payload FROM workbench_submissions WHERE org_id=%s AND kind=%s
            AND period_key=%s AND subject_key=%s AND status IN ('submitted','approved')""",
            (org_id, kind, period, subject)).fetchone()
        return plan['payload']['rows'][0] if plan else {}

    @staticmethod
    def _workbench_campus_week_targets(db, org_id, first_week, campus):
        first = db.execute("""SELECT coalesce(h.payload,s.payload)->'rows'->0 AS values
            FROM workbench_submissions s
            LEFT JOIN LATERAL (
                SELECT h.payload FROM workbench_submission_history h
                WHERE h.org_id=s.org_id AND h.submission_id=s.id AND h.action='submitted'
                ORDER BY h.revision DESC LIMIT 1
            ) h ON s.status='returned'
            WHERE s.org_id=%s AND s.kind='campus_week' AND s.subject_key=%s AND s.period_key=%s
              AND (s.status IN ('submitted','approved') OR h.payload IS NOT NULL)""",
            (org_id, campus, first_week)).fetchone()
        values = first['values'] if first else {}
        if values and all(key in values for key in CAMPUS_WEEK_MONTH_TARGETS):
            return {key: values[key] for key in CAMPUS_WEEK_MONTH_TARGETS}
        return {}

    def _workbench_defaults(self, db, actor, kind, period, campus):
        if kind not in ('campus_month', 'teacher_month'):
            return {}, {}
        org_id = actor['org_id']
        now = self.clock()
        if kind == 'teacher_month':
            report = self._teaching_fee_data(db, org_id, now, 'month', period.isoformat(), teacher_filter=actor['id'])
            lessons = [lesson for item in report['items'] for lesson in item['lessons']]
            expected = sum(lesson['expected_count'] for lesson in lessons)
            arrived = sum(lesson['arrived_count'] for lesson in lessons)
            actual = {'attendance': str(round(100 * arrived / expected, 2))} if expected else {}
            return actual, self._workbench_plan_targets(db, org_id, 'teacher_plan', period, actor['id'])
        start = midnight(period)
        end = self._monthly_period(period.isoformat()[:7])[2]
        stats = self._monthly_report_data(db, org_id, period, start, end, now, campus)['overall']
        values = {key: str(stats[key]) for key in ('new_students', 'renewal_students')}
        if kind == 'campus_month':
            count = db.execute('''SELECT count(DISTINCT s.id) AS total FROM students s
                JOIN student_class_enrollments e ON e.org_id=s.org_id AND e.student_id=s.id
                JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id
                WHERE s.org_id=%s AND s.active AND c.campus_id=%s AND e.joined_at<%s
                  AND (e.left_at IS NULL OR e.left_at>=%s)''', (org_id, campus, end, end)).fetchone()['total']
            values['students'] = str(count)
            report = self._teaching_fee_data(db, org_id, now, 'month', period.isoformat(), campus_id=campus)
            lessons = [lesson for item in report['items'] for lesson in item['lessons']]
            expected = sum(lesson['expected_count'] for lesson in lessons)
            if expected:
                values['attendance'] = str(round(100 * sum(lesson['arrived_count'] for lesson in lessons) / expected, 2))
            return values, self._workbench_plan_targets(db, org_id, 'campus_plan', period, campus)
        return values, {}

    def workbench_overview(self, token, selected):
        day = day_value(selected)
        periods = period_keys(day)
        previous_week = periods['week'] - timedelta(days=7)
        month = periods['month']
        following = next_month(month)
        plan_month = following if day >= following - timedelta(days=2) else month
        previous = (month - timedelta(days=1)).replace(day=1)
        report_month = previous if day.day <= 2 else month

        def run(db, actor):
            self._require_kind(actor, 'user')
            org_id = actor['org_id']
            roles = actor['roles']
            if not STAFF_ROLES & roles:
                raise Problem(403, 'workbench_staff', '需要教职工账号')
            reviewer = 'performance_reviewer' in roles
            owner = 'owner' in roles
            administrator = self._can_manage_organization(actor)
            campus = actor['campus_id'] if 'campus_admin' in roles else None
            now = self.clock()
            settings = self._workbench_settings(db, org_id)
            _, teacher_report_cutoff = self._workbench_filing_window(db, org_id, 'teacher_month', previous)
            teacher_report_month = previous if midnight(day) < teacher_report_cutoff else month
            candidates = db.execute(f"""SELECT s.id,s.kind,s.period_key,s.subject_key,s.submitted_by,
                    s.status,s.revision,u.display_name AS author,c.name AS campus_name,c.id AS filing_campus_id
                {WORKBENCH_RECORD_SOURCE}
                WHERE s.org_id=%s AND (s.period_key IN (%s,%s)
                    OR (s.kind=ANY(%s) AND s.period_key=%s)
                    OR (s.kind=ANY(%s) AND s.period_key=%s)
                    OR (s.kind='campus_month' AND s.period_key=%s)
                    OR (s.kind='teacher_month' AND s.period_key=%s)
                    OR (s.status='submitted' AND ((s.kind=ANY(%s) AND c.id=%s)
                        OR (s.kind=ANY(%s) AND %s)))
                    OR (%s AND s.kind=ANY(%s) AND s.status='approved' AND s.updated_at>=%s AND s.updated_at<%s))
                  AND (s.kind<>'kpi' OR %s)
                ORDER BY c.name,u.display_name,s.kind,s.period_key DESC""",
                (org_id, periods['week'], month, list(PRIOR_WEEK_FORMS), previous_week,
                 list(MONTH_PLAN_FORMS), plan_month,
                 report_month, teacher_report_month, list(TEACHER_MONTHLY_FORMS), campus,
                 list(CAMPUS_REVIEW_FORMS), reviewer, reviewer, list(TEACHER_MONTHLY_FORMS),
                 midnight(periods['week']), midnight(periods['week'] + timedelta(days=7)), reviewer)).fetchall()
            tasks, own_keys = [], set()
            for kind, form in FORMS.items():
                if kind == 'kpi':
                    continue
                scope = self._workbench_scope(db, actor, form)
                if not scope:
                    continue
                subject, subject_campus = scope
                period = periods[form['period']]
                if kind in PRIOR_WEEK_FORMS:
                    period = previous_week
                elif kind in MONTH_PLAN_FORMS:
                    period = plan_month
                elif kind == 'teacher_month':
                    period = teacher_report_month
                elif kind == 'campus_month':
                    period = report_month
                own_keys.add((kind, period, subject))
                current = db.execute("""SELECT id,status,revision FROM workbench_submissions
                    WHERE org_id=%s AND kind=%s AND period_key=%s AND subject_key=%s""",
                    (org_id, kind, period, subject)).fetchone()
                opens_at, deadline = self._workbench_filing_window(db, org_id, kind, period, subject=subject)
                can_edit = current['status'] == 'returned' if current else False
                if opens_at <= now and (deadline is None or now < deadline):
                    can_edit |= not current or current['status'] == 'draft'
                filing_state = ('upcoming' if now < opens_at else 'closed' if deadline is not None and now >= deadline else 'open')
                tasks.append(dict(kind=kind, title=form['title'], period=period.isoformat(), deadline=deadline,
                                  opens_at=opens_at, filing_state=filing_state, editable=can_edit,
                                  campus_id=subject_campus, **(dict(current) if current else {})))
            progress = []
            if owner or administrator or campus:
                progress = db.execute("""WITH tasks AS (
                    SELECT u.id AS subject,t.campus_id,
                           p.kind,p.period FROM users u
                    JOIN roles r ON r.org_id=u.org_id AND r.user_id=u.id AND r.role='teacher'
                    LEFT JOIN teacher_campuses t ON t.org_id=u.org_id AND t.user_id=u.id
                    CROSS JOIN (VALUES ('feedback',%s::date),('teacher_plan',%s),('teacher_month',%s)) p(kind,period)
                    WHERE u.org_id=%s AND u.active
                    UNION ALL
                    SELECT l.campus_id,l.campus_id,p.kind,p.period FROM workbench_campus_leads l
                    JOIN users u ON u.org_id=l.org_id AND u.id=l.user_id AND u.active
                    JOIN effective_campus_admin_access a ON a.org_id=l.org_id AND a.user_id=l.user_id
                        AND a.campus_id=l.campus_id
                    CROSS JOIN (VALUES ('activities',%s::date),
                                       ('campus_plan',%s),('campus_month',%s)) p(kind,period)
                    WHERE l.org_id=%s
                    UNION ALL
                    SELECT l.campus_id,l.campus_id,'campus_week',%s::date
                    FROM workbench_weekly_plan_leads l
                    JOIN effective_campus_admin_access a ON a.org_id=l.org_id AND a.user_id=l.user_id AND a.campus_id=l.campus_id
                    JOIN users u ON u.org_id=l.org_id AND u.id=l.user_id AND u.active
                    WHERE l.org_id=%s
                    )
                    SELECT c.name AS campus_name,t.kind,t.period,coalesce(s.status,'missing') AS status,count(*) AS total
                    FROM tasks t LEFT JOIN campuses c ON c.org_id=%s AND c.id=t.campus_id
                    LEFT JOIN workbench_submissions s ON s.org_id=%s AND s.kind=t.kind
                        AND s.period_key=t.period AND s.subject_key=t.subject
                    WHERE (%s::text IS NULL OR t.campus_id=%s)
                    GROUP BY c.name,t.kind,t.period,coalesce(s.status,'missing') ORDER BY c.name,t.kind,status""",
                    (previous_week, plan_month, teacher_report_month, org_id,
                     periods['week'], plan_month, report_month, org_id, periods['week'], org_id,
                     org_id, org_id, campus, campus)).fetchall()
            records = []
            for row in candidates:
                if (row['kind'], row['period_key'], row['subject_key']) in own_keys:
                    continue
                own_record = (row['submitted_by'] == actor['id'] and row['kind'] not in TEACHER_MONTHLY_FORMS
                              and row['kind'] != 'campus_week')
                if own_record or self._workbench_record_visible(actor, row):
                    reviewable = self._workbench_can_review(actor, row)
                    row['campus_id'] = row.pop('filing_campus_id')
                    records.append(dict(row, title=FORMS[row['kind']]['title'], reviewable=reviewable))
            progress = [dict(row, title=FORMS[row['kind']]['title']) for row in progress]
            return dict(tasks=tasks, records=records, progress=progress, settings=administrator,
                        campus_settings=bool(campus and actor.get('owner_manages_operations')),
                        weekly_plan_lead_settings=reviewer,
                        enrollment=bool(campus or owner or reviewer))
        return self.command(token, 'user', run)

    def _workbench_record(self, db, actor, submission_id, *, locked=False):
        suffix = ' FOR UPDATE OF s' if locked else ''
        row = db.execute(f'''SELECT s.*,u.display_name AS author,c.name AS campus_name,c.id AS filing_campus_id
            {WORKBENCH_RECORD_SOURCE}
            WHERE s.org_id=%s AND s.id=%s{suffix}''', (actor['org_id'], submission_id)).fetchone()
        if row:
            if row['kind'] == 'kpi' and 'performance_reviewer' not in actor['roles']:
                raise Problem(404, 'workbench_missing', '未找到该填报记录')
            scope = self._workbench_scope(db, actor, FORMS[row['kind']])
            if self._workbench_record_visible(actor, row) or (scope and scope[0] == row['subject_key']):
                return row
        raise Problem(404, 'workbench_missing', '未找到该填报记录')

    def workbench_form(self, token, kind, selected, submission_id=None):
        day = day_value(selected)

        def run(db, actor):
            self._require_kind(actor, 'user')
            row = self._workbench_record(db, actor, submission_id) if submission_id else None
            actual_kind = row['kind'] if row else kind
            if actual_kind == 'kpi' and not row:
                raise Problem(404, 'workbench_missing', '请通过 KPI 考核结果导入 Excel')
            form = FORMS.get(actual_kind)
            scope = self._workbench_scope(db, actor, form) if form else None
            if not form or not (row or scope):
                raise Problem(404, 'workbench_missing', '未找到该填报项目')
            org_id = actor['org_id']
            new_period = period_keys(day)[form['period']]
            if row is None:
                existing = db.execute("""SELECT id FROM workbench_submissions
                    WHERE org_id=%s AND kind=%s AND period_key=%s AND subject_key=%s""",
                    (org_id, actual_kind, new_period, scope[0])).fetchone()
                if existing:
                    row = self._workbench_record(db, actor, existing['id'])
            period = row['period_key'] if row else new_period
            owned = bool(scope and (not row or row['subject_key'] == scope[0]))
            subject = row['subject_key'] if row else scope[0]
            opens_at, deadline = self._workbench_filing_window(db, org_id, actual_kind, period, subject=subject)
            now = self.clock()
            open_period = opens_at <= now and (deadline is None or now < deadline)
            editable = actual_kind != 'kpi' and owned and ((row and row['status'] == 'returned') or
                                  (open_period and (not row or row['status'] == 'draft')))
            action = 'review' if row and self._workbench_can_review(actor, row) else None
            prefill, targets = self._workbench_defaults(db, actor, actual_kind, period, scope[1]) if owned else ({}, {})
            payload = row['payload'] if row else {'rows': [], 'pictures': []}
            enabled = self._workbench_settings(db, org_id)['teacher_options']
            feedback_teachers = (self._workbench_feedback_teachers(db, org_id)
                                 if editable and actual_kind == 'feedback_statistics' else None)
            rows = payload['rows'] or [prefill]
            extra = {}
            if actual_kind == 'campus_week':
                first_week = campus_week_first_period(period)
                locked = period != first_week
                missing = False
                if editable and locked:
                    first_targets = self._workbench_campus_week_targets(db, org_id, first_week, scope[1])
                    missing = not first_targets
                    rows = [{**{key: value for key, value in rows[0].items() if key not in CAMPUS_WEEK_MONTH_TARGETS},
                             **first_targets}]
                extra['monthly_revenue'] = dict(month=campus_week_month(period).strftime('%Y-%m'),
                                                first_week=first_week.isoformat(), locked=locked, missing=missing,
                                                catchup=bool(editable and campus_week_target_catchup(period, now)))
            return dict(form=form, kind=actual_kind, period=period.isoformat(), opens_at=opens_at, deadline=deadline,
                        id=row['id'] if row else None, author=row['author'] if row else actor['display_name'],
                        campus_name=row['campus_name'] if row else actor.get('staff_campus_name'),
                        status=row['status'] if row else None, revision=row['revision'] if row else 0,
                        editable=bool(editable), action=action, note=row['note'] if row else None,
                        rows=rows, pictures=payload.get('pictures', []),
                        targets=payload.get('targets', targets),
                        teacher_options=enabled, feedback_teachers=feedback_teachers, **extra)
        return self.command(token, 'user', run)

    def save_workbench_form(self, token, data):
        if data['kind'] == 'kpi':
            raise Problem(422, 'kpi_import_required', '请通过 KPI 考核结果导入 Excel')
        form = FORMS.get(data['kind'])
        if not form:
            raise Problem(404, 'workbench_missing', '未找到该填报项目')
        period = period_keys(day_value(data['period']))[form['period']]

        def run(db, actor):
            self._require_kind(actor, 'user')
            scope = self._workbench_scope(db, actor, form, lock_weekly_lead=True)
            if not scope:
                raise Problem(403, 'workbench_submit_scope', '当前账号没有该项目的填报权限')
            subject, campus = scope
            org_id, kind = actor['org_id'], data['kind']
            key = f'workbench:{org_id}:{kind}:{period}:{subject}'
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (key,))
            row = db.execute("""SELECT id,payload,status,revision FROM workbench_submissions
                WHERE org_id=%s AND kind=%s AND period_key=%s AND subject_key=%s FOR UPDATE""",
                (org_id, kind, period, subject)).fetchone()
            if data['revision'] != (row['revision'] if row else 0):
                raise Problem(409, 'workbench_changed', '记录已更新，请刷新后重新填写')
            status = row['status'] if row else None
            now = self.clock()
            opens_at, deadline = self._workbench_filing_window(db, org_id, kind, period, subject=subject)
            if status not in (None, 'draft', 'returned'):
                raise Problem(409, 'workbench_read_only', '记录已提交，请联系负责审核的管理员')
            if status != 'returned' and (now < opens_at or (deadline is not None and now >= deadline)):
                raise Problem(409, 'workbench_closed', '当前日期超出此任务的填报时间')
            if data['action'] not in ('draft', 'submitted'):
                raise Problem(422, 'workbench_action', '请选择保存或提交')
            if kind in TEACHER_MONTHLY_FORMS and data['action'] == 'submitted' and campus is None:
                raise Problem(409, 'workbench_teacher_campus', '请先设置教师所属校区，以便提交给对应校区管理员')
            uploads = data.get('upload_ids', [])
            if not form.get('pictures') and (data['picture_ids'] or uploads):
                raise Problem(422, 'workbench_picture_scope', '只有反馈截图可以上传图片')
            payload_before = row['payload'] if row else {}
            ids = data['picture_ids']
            if len(ids) != len(set(ids)) or not set(ids) <= set(payload_before.get('pictures', [])):
                raise Problem(422, 'workbench_picture_scope', '请刷新后重新选择截图')
            if form.get('pictures') and data['action'] == 'submitted' and not (ids or uploads):
                raise Problem(422, 'workbench_picture_count', '提交前请至少添加一张反馈截图')
            pictures = self._workbench_staged_pictures(db, actor, uploads, now) if uploads else []
            new_pictures = [(uid(), upload_id, media_type) for upload_id, media_type in pictures]
            if kind == 'feedback_statistics':
                rows = self._workbench_feedback_rows(db, org_id, data['rows'], payload_before.get('rows', []))
            else:
                enabled = self._workbench_settings(db, org_id)['teacher_options']
                old_fields = set(payload_before.get('rows', [{}])[0]) & set(TEACHER_OPTIONS)
                supplied = data['rows']
                if kind == 'campus_week' and (first_week := campus_week_first_period(period)) != period:
                    first_targets = self._workbench_campus_week_targets(db, org_id, first_week, campus)
                    if data['action'] == 'submitted' and not first_targets:
                        raise Problem(409, 'workbench_monthly_revenue_missing', '请先提交本月第一周的营收目标')
                    supplied = [{**{key: value for key, value in item.items() if key not in CAMPUS_WEEK_MONTH_TARGETS},
                                 **first_targets} for item in supplied]
                week_draft = kind == 'campus_week' and data['action'] == 'draft'
                target_catchup = kind == 'campus_week' and campus_week_target_catchup(period, now)
                if target_catchup and payload_before.get('rows'):
                    prior_weekly = {key: value for key, value in payload_before['rows'][0].items()
                                    if key not in CAMPUS_WEEK_MONTH_TARGETS}
                    supplied = [{**prior_weekly, **item} for item in supplied]
                rows = clean_payload(form, supplied, enabled, old_fields=old_fields,
                                     partial=week_draft or target_catchup,
                                     required_fields=CAMPUS_WEEK_MONTH_TARGETS if target_catchup and not week_draft else ())
            _, targets = self._workbench_defaults(db, actor, kind, period, campus) if kind in MONTH_REPORT_FORMS else ({}, {})
            payload = dict(rows=rows, pictures=ids + [item[0] for item in new_pictures])
            if kind in MONTH_REPORT_FORMS:
                payload['targets'] = targets
            submission_id = row['id'] if row else uid()
            revision = data['revision'] + 1
            next_status = 'returned' if data['action'] == 'draft' and status == 'returned' else data['action']
            db.execute("""INSERT INTO workbench_submissions(id,org_id,kind,period_key,subject_key,campus_id,
                    submitted_by,status,payload,revision,updated_at)
                VALUES(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT(org_id,kind,period_key,subject_key) DO UPDATE SET
                    submitted_by=excluded.submitted_by,campus_id=excluded.campus_id,status=excluded.status,
                    payload=excluded.payload,revision=excluded.revision,updated_at=excluded.updated_at,
                    note=CASE WHEN excluded.status='returned' THEN workbench_submissions.note ELSE NULL END""",
                (submission_id, org_id, kind, period, subject, campus, actor['id'], next_status, Jsonb(payload),
                 revision, now))
            for picture_id, upload_id, media_type in new_pictures:
                db.execute("""INSERT INTO workbench_pictures
                    SELECT %s,%s,%s,%s,string_agg(content,''::bytea ORDER BY part)
                    FROM workbench_picture_upload_parts WHERE org_id=%s AND user_id=%s AND upload_id=%s""",
                    (org_id, submission_id, picture_id, media_type, org_id, actor['id'], upload_id))
            if form.get('pictures'):
                db.execute("""DELETE FROM workbench_pictures p WHERE p.org_id=%s AND p.submission_id=%s
                    AND NOT (p.id=ANY(%s)) AND NOT EXISTS (
                        SELECT 1 FROM workbench_submission_history h WHERE h.org_id=p.org_id
                        AND h.submission_id=p.submission_id AND h.payload->'pictures' ? p.id)""",
                    (org_id, submission_id, payload['pictures']))
            if data['action'] == 'submitted':
                db.execute('INSERT INTO workbench_submission_history VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                           (org_id, submission_id, revision, 'submitted', actor['id'], Jsonb(payload), None, now))
                self._audit(db, actor, 'workbench_submitted', submission_id, {'kind': kind}, now)
            if uploads:
                db.execute('DELETE FROM workbench_picture_uploads WHERE org_id=%s AND user_id=%s AND id=ANY(%s)',
                           (org_id, actor['id'], uploads))
            return dict(id=submission_id, revision=revision, status=next_status)
        return self.command(token, 'user', run)

    @staticmethod
    def _lock_workbench_picture_uploads(db, actor):
        key = 'workbench-pictures:' + actor['org_id'] + ':' + actor['id']
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', (key,))

    def _workbench_staged_pictures(self, db, actor, ids, now):
        self._lock_workbench_picture_uploads(db, actor)
        if len(set(ids)) != len(ids):
            raise Problem(422, 'workbench_picture_upload', '请移除重复的截图')
        rows = db.execute('''SELECT u.id,substring(first.content FROM 1 FOR 12) AS signature
            FROM workbench_picture_uploads u JOIN workbench_picture_upload_parts first
                ON first.org_id=u.org_id AND first.user_id=u.user_id AND first.upload_id=u.id AND first.part=0
            WHERE u.org_id=%s AND u.user_id=%s AND u.id=ANY(%s) AND u.expires_at>%s
              AND u.part_count=(SELECT count(*) FROM workbench_picture_upload_parts p
                  WHERE p.org_id=u.org_id AND p.user_id=u.user_id AND p.upload_id=u.id)''',
            (actor['org_id'], actor['id'], ids, now)).fetchall()
        if len(rows) != len(ids):
            raise Problem(422, 'workbench_picture_upload', '截图尚未传完或已过期，请重新提交')
        formats = {row['id']: read_picture(row['signature'])[0] for row in rows}
        return [(upload_id, formats[upload_id]) for upload_id in ids]

    def stage_workbench_picture(self, token, data):
        def run(db, actor):
            if 'teacher' not in actor['roles']:
                raise Problem(403, 'workbench_submit_scope', '需要教师身份')
            part, total = data['part'], data['part_count']
            if not 0 <= part < total <= IMAGE_PARTS_MAX:
                raise Problem(422, 'workbench_picture_upload', '截图分段无效，请重新提交')
            content = decode_picture_data(data['content'], IMAGE_PART_LIMIT)
            if part < total - 1 and len(content) != IMAGE_PART_LIMIT:
                raise Problem(422, 'workbench_picture_upload', '截图分段无效，请重新提交')
            if part == 0:
                read_picture(content)
            self._lock_workbench_picture_uploads(db, actor)
            org_id, user_id, upload_id = actor['org_id'], actor['id'], data['upload_id']
            now = self.clock()
            db.execute('DELETE FROM workbench_picture_uploads WHERE org_id=%s AND expires_at<=%s', (org_id, now))
            key = (org_id, user_id, upload_id)
            existing = db.execute('SELECT part_count FROM workbench_picture_uploads WHERE org_id=%s AND user_id=%s AND id=%s',
                                  key).fetchone()
            if not existing:
                db.execute('INSERT INTO workbench_picture_uploads VALUES(%s,%s,%s,%s,%s)', (*key, total, now + 7200))
            elif existing['part_count'] != total:
                raise Problem(409, 'workbench_picture_upload', '截图已改变，请移除后重新添加')
            else:
                db.execute('UPDATE workbench_picture_uploads SET expires_at=%s WHERE org_id=%s AND user_id=%s AND id=%s',
                           (now + 7200, *key))
            previous = db.execute('''SELECT content FROM workbench_picture_upload_parts
                WHERE org_id=%s AND user_id=%s AND upload_id=%s AND part=%s''', (*key, part)).fetchone()
            if previous and previous['content'] != content:
                raise Problem(409, 'workbench_picture_upload', '截图已改变，请移除后重新添加')
            if not previous:
                db.execute('INSERT INTO workbench_picture_upload_parts VALUES(%s,%s,%s,%s,%s)', (*key, part, content))
            return {'received': True}
        return self.command(token, 'user', run)

    def decide_workbench_form(self, token, submission_id, data):
        def run(db, actor):
            self._require_kind(actor, 'user')
            row = self._workbench_record(db, actor, submission_id, locked=True)
            action, note = data['action'], data['note'].strip()
            if row['status'] != 'submitted' or row['revision'] != data['revision']:
                raise Problem(409, 'workbench_changed', '记录已更新，请刷新后审核')
            if not self._workbench_can_review(actor, row):
                raise Problem(403, 'workbench_review_scope', '当前身份没有该材料的审核权限')
            if action not in ('returned', 'approved') or (action == 'returned' and not note):
                raise Problem(422, 'workbench_decision', '请选择允许的审核操作并填写退回原因')
            now, revision = self.clock(), row['revision'] + 1
            db.execute('''UPDATE workbench_submissions SET status=%s,note=%s,revision=%s,updated_at=%s
                WHERE org_id=%s AND id=%s''', (action, note or None, revision, now, actor['org_id'], submission_id))
            db.execute('INSERT INTO workbench_submission_history VALUES(%s,%s,%s,%s,%s,%s,%s,%s)',
                       (actor['org_id'], submission_id, revision, action, actor['id'], Jsonb(row['payload']), note, now))
            self._audit(db, actor, 'workbench_' + action, submission_id, {'kind': row['kind']}, now)
            return dict(id=submission_id, status=action, revision=revision)
        return self.command(token, 'user', run)

    def workbench_picture(self, token, submission_id, picture_id):
        def run(db, actor):
            self._require_kind(actor, 'user')
            row = self._workbench_record(db, actor, submission_id)
            picture = db.execute('''SELECT media_type,content FROM workbench_pictures
                WHERE org_id=%s AND submission_id=%s AND id=%s''',
                (actor['org_id'], submission_id, picture_id)).fetchone()
            if not picture or picture_id not in row['payload'].get('pictures', []):
                raise Problem(404, 'workbench_picture_missing', '未找到该截图')
            return picture
        return self.command(token, 'user', run)

    @staticmethod
    def _lock_workbench_payroll(db, org_id, month):
        db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('payroll:' + org_id + ':' + month,))
        if db.execute('SELECT 1 FROM payroll_runs WHERE org_id=%s AND month=%s', (org_id, month)).fetchone():
            raise Problem(409, 'payroll_published', '该月工资单已发放')

    def _record_enrollment_bonus(self, db, actor, enrollment_id, occurred_at):
        month = datetime.fromtimestamp(occurred_at, CHINA_TZ).date().isoformat()[:7]
        self._lock_workbench_payroll(db, actor['org_id'], month)
        db.execute('''INSERT INTO enrollment_bonus_claims(enrollment_id,org_id,campus_id,recipient_id,month,split_teachers)
            VALUES(%s,%s,%s,%s,%s,TRUE)''', (enrollment_id, actor['org_id'], actor['campus_id'], actor['id'], month))

    def workbench_enrollment(self, token, selected, monthly=False, summary_only=False):
        day = day_value(selected)
        week = period_keys(day)['week']
        month = day.isoformat()[:7]
        if monthly:
            first = day.replace(day=1)
            last = next_month(first)
        else:
            first, last = week, week + timedelta(days=7)
        start, end = midnight(first), midnight(last)

        def run(db, actor):
            roles, org_id = actor['roles'], actor['org_id']
            reviewer, owner = 'performance_reviewer' in roles, 'owner' in roles
            campus = actor['campus_id'] if 'campus_admin' in roles else None
            if not (campus or reviewer or owner):
                raise Problem(403, 'workbench_enrollment_scope', '没有纳新和续费材料的查看权限')
            if monthly and not reviewer:
                raise Problem(403, 'payroll_reviewer_required', '需要绩效审核员身份')
            if summary_only:
                if not monthly:
                    raise Problem(422, 'workbench_period', '月度看板请选择月份')
                summary = db.execute(f'''WITH history AS (
                        SELECT * FROM workbench_historical_registrations
                        WHERE org_id=%s AND occurred_on>=%s AND occurred_on<%s
                    ), payments AS (
                        SELECT r.student_id AS student_key,r.amount_cents FROM {RENEWAL_REPORT_SOURCE}
                        WHERE r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s
                        UNION ALL
                        SELECT coalesce(student_id,'history:'||campus_id||':'||student_name),amount_cents
                        FROM history WHERE kind='renewal'
                    ), registrations AS (
                        SELECT NULL::integer AS amount_cents FROM enrollment_records e
                        WHERE e.org_id=%s AND e.occurred_at>=%s AND e.occurred_at<%s
                        UNION ALL
                        SELECT amount_cents FROM history WHERE kind='enrollment'
                    ) SELECT
                    (SELECT count(*) FROM registrations) AS new_students,
                    (SELECT coalesce(sum(amount_cents),0) FROM registrations) AS enrollment_amount_cents,
                    (SELECT count(*) FROM registrations WHERE amount_cents IS NULL) AS unrecorded_enrollment_amounts,
                    (SELECT count(*) FROM enrollment_records e JOIN enrollment_bonus_claims b
                        ON b.org_id=e.org_id AND b.enrollment_id=e.id AND b.status='pending'
                        WHERE e.org_id=%s AND e.occurred_at>=%s AND e.occurred_at<%s) +
                    (SELECT count(*) FROM history h JOIN workbench_historical_enrollment_rewards b
                        ON b.org_id=h.org_id AND b.enrollment_id=h.id AND b.status='pending') AS pending_enrollment_bonuses,
                    count(DISTINCT student_key) AS renewal_students,count(*) AS renewal_events,
                    coalesce(sum(amount_cents),0) AS renewal_amount_cents FROM payments''',
                    (org_id,first,last,org_id,start,end,org_id,start,end,org_id,start,end)).fetchone()
                return {'month': month, 'summary': summary}
            if owner:
                counts = db.execute(f'''SELECT c.name AS campus_name,
                    (SELECT count(*) FROM enrollment_records e JOIN classes cl ON cl.org_id=e.org_id
                        AND cl.id=e.class_id WHERE e.org_id=c.org_id AND cl.campus_id=c.id
                        AND e.occurred_at>=%s AND e.occurred_at<%s) +
                    (SELECT count(*) FROM workbench_historical_registrations h WHERE h.org_id=c.org_id
                        AND h.campus_id=c.id AND h.kind='enrollment' AND NOT h.month_only
                        AND h.occurred_on>=%s AND h.occurred_on<%s) AS new_students,
                    (SELECT count(DISTINCT student_key) FROM (
                        SELECT r.student_id AS student_key FROM {RENEWAL_REPORT_SOURCE} WHERE r.org_id=c.org_id
                        AND r.campus_id=c.id AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s
                        UNION ALL
                        SELECT coalesce(h.student_id,'history:'||h.campus_id||':'||h.student_name)
                        FROM workbench_historical_registrations h WHERE h.org_id=c.org_id
                        AND h.campus_id=c.id AND h.kind='renewal' AND NOT h.month_only
                        AND h.occurred_on>=%s AND h.occurred_on<%s
                    ) payments) AS renewal_students
                    FROM campuses c WHERE c.org_id=%s ORDER BY c.name''',
                    (start,end,first,last,start,end,first,last,org_id)).fetchall()
                return dict(week=week, counts=counts, enrollments=[], renewals=[], reviewer=False, campus=False)
            enrolled = db.execute('''SELECT e.id,s.name AS student_name,e.workbench_grade AS grade,
                    e.workbench_contact AS contact,co.name AS course_name,e.occurred_at,e.source_ref,
                    rec.display_name AS recommended_teacher,trial.display_name AS trial_teacher,
                    u.display_name AS operator,c.id AS campus_id,c.name AS campus_name,
                    b.status,b.cents,b.month,b.note,b.split_teachers,NULL::integer AS amount_cents,
                    ob.units AS opening_units,e.gifted_units
                FROM enrollment_records e JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id
                JOIN classes cl ON cl.org_id=e.org_id AND cl.id=e.class_id
                LEFT JOIN courses co ON co.org_id=cl.org_id AND co.id=cl.course_id
                LEFT JOIN campuses c ON c.org_id=cl.org_id AND c.id=cl.campus_id
                JOIN users u ON u.org_id=e.org_id AND u.id=e.actor_id
                LEFT JOIN opening_balances ob ON ob.org_id=e.org_id AND ob.student_id=e.student_id AND ob.review_ref=e.source_ref
                LEFT JOIN users rec ON rec.org_id=e.org_id AND rec.id=e.recommended_teacher_id
                LEFT JOIN users trial ON trial.org_id=e.org_id AND trial.id=e.trial_teacher_id
                LEFT JOIN enrollment_bonus_claims b ON b.org_id=e.org_id AND b.enrollment_id=e.id
                WHERE e.org_id=%s AND e.occurred_at>=%s AND e.occurred_at<%s
                  AND (%s::text IS NULL OR cl.campus_id=%s) ORDER BY e.occurred_at,e.id''',
                (org_id, start, end, campus, campus)).fetchall()
            renewals = db.execute(f'''SELECT r.id,r.student_id,s.name AS student_name,
                    d.grade,d.contact,d.previous_course,
                    co.name AS course_name,{RENEWAL_REPORT_TIME} AS occurred_at,r.source_ref,c.id AS campus_id,c.name AS campus_name,
                    u.display_name AS followup_teacher,r.renewal_bonus_cents,r.amount_cents,r.units_added,
                    {RENEWAL_DETAIL_GIFTS} AS gifted_units
                FROM {RENEWAL_DETAIL_SOURCE} JOIN students s ON s.org_id=r.org_id AND s.id=r.student_id
                JOIN courses co ON co.org_id=r.org_id AND co.id=r.course_id
                LEFT JOIN campuses c ON c.org_id=r.org_id AND c.id=r.campus_id
                LEFT JOIN users u ON u.org_id=r.org_id AND u.id=r.followup_teacher_id
                LEFT JOIN workbench_renewal_details d ON d.org_id=r.org_id AND d.renewal_id=r.id
                WHERE r.org_id=%s AND {RENEWAL_REPORT_TIME}>=%s AND {RENEWAL_REPORT_TIME}<%s
                  AND (%s::text IS NULL OR r.campus_id=%s) ORDER BY occurred_at,r.id''',
                (org_id, start, end, campus, campus)).fetchall()
            history = db.execute('''SELECT h.id,h.kind,h.student_id,h.student_name,h.course_name,h.amount_cents,
                    h.month_only,h.grade,h.previous_course,h.source_channel,
                    h.recommended_teacher,h.trial_teacher,h.followup_teacher,h.renewal_bonus_cents,h.campus_id,c.name AS campus_name,
                    h.occurred_on,TRUE AS historical,b.status,b.cents,b.month,b.note,b.award_cents,
                    (b.enrollment_id IS NOT NULL) AS split_teachers
                FROM workbench_historical_registrations h JOIN campuses c ON c.org_id=h.org_id AND c.id=h.campus_id
                LEFT JOIN workbench_historical_enrollment_rewards b ON b.org_id=h.org_id AND b.enrollment_id=h.id
                WHERE h.org_id=%s AND h.occurred_on>=%s AND h.occurred_on<%s
                    AND (%s OR NOT h.month_only)
                    AND (%s::text IS NULL OR h.campus_id=%s)''', (org_id,first,last,monthly,campus,campus)).fetchall()
            for row in history:
                row['occurred_at'] = midnight(row.pop('occurred_on'))
                records = enrolled if row.pop('kind')=='enrollment' else renewals
                records.append(row)
            enrolled.sort(key=lambda row: (row['occurred_at'],row['id']))
            renewals.sort(key=lambda row: (row['occurred_at'],row['id']))
            cutoff = self._workbench_deadline(db, org_id, 'campus_month', day.replace(day=1))
            rate = self._workbench_settings(db, org_id)['enrollment_bonus_cents'] if reviewer else None
            result = dict(week=week, enrollments=enrolled, renewals=renewals, reviewer=reviewer, campus=bool(campus),
                          bonus_cents=rate, month=month, cutoff=cutoff)
            if monthly:
                result['campuses'] = db.execute('SELECT id,name FROM campuses WHERE org_id=%s ORDER BY name,id',
                                                (org_id,)).fetchall()
            return result
        return self.command(token, 'user', run)

    def supplement_workbench_renewal(self, token, renewal_id, data):
        def run(db, actor):
            campus = actor.get('campus_id')
            if 'campus_admin' not in actor['roles'] or not campus:
                raise Problem(403, 'workbench_enrollment_scope', '仅本校区管理员可补填续费资料')
            row = db.execute(f'''SELECT {RENEWAL_REPORT_TIME} AS occurred_at FROM {RENEWAL_REPORT_SOURCE}
                WHERE r.org_id=%s AND r.campus_id=%s AND r.id=%s FOR UPDATE OF r''',
                (actor['org_id'], campus, renewal_id)).fetchone()
            if not row:
                raise Problem(404, 'renewal_missing', '未找到该校区的续费记录')
            month = datetime.fromtimestamp(row['occurred_at'], CHINA_TZ).date().replace(day=1)
            now = self.clock()
            if now >= self._workbench_deadline(db, actor['org_id'], 'campus_month', month):
                raise Problem(409, 'workbench_closed', '该月续费填报已经截止')
            fields = [clean_value({'label': label, 'type': 'text'}, data[key])
                      for key, label in [('grade', '年级'), ('contact', '联系电话'), ('previous_course', '原课程名称')]]
            db.execute('''INSERT INTO workbench_renewal_details(renewal_id,org_id,grade,contact,previous_course)
                VALUES(%s,%s,%s,%s,%s)
                ON CONFLICT(renewal_id) DO UPDATE SET grade=excluded.grade,
                    contact=excluded.contact,previous_course=excluded.previous_course''',
                (renewal_id, actor['org_id'], *fields))
            self._audit(db, actor, 'workbench_renewal_supplemented', renewal_id, {}, now)
            return {'saved': True}
        return self.command(token, 'user', run)

    def decide_enrollment_bonus(self, token, enrollment_id, data):
        def run(db, actor):
            self._require_payroll_reviewer(actor)
            org_id = actor['org_id']
            claim = db.execute('''SELECT month,FALSE AS historical,NULL AS award_cents
                FROM enrollment_bonus_claims WHERE org_id=%s AND enrollment_id=%s
                UNION ALL SELECT month,TRUE,award_cents FROM workbench_historical_enrollment_rewards WHERE org_id=%s AND enrollment_id=%s''',
                (org_id,enrollment_id,org_id,enrollment_id)).fetchone()
            if not claim:
                raise Problem(404, 'workbench_bonus_missing', '未找到该纳新奖励')
            self._lock_workbench_payroll(db, org_id, claim['month'])
            table = sql.Identifier('workbench_historical_enrollment_rewards' if claim['historical'] else 'enrollment_bonus_claims')
            current = db.execute(sql.SQL('SELECT status FROM {} WHERE org_id=%s AND enrollment_id=%s FOR UPDATE').format(table),
                                 (org_id,enrollment_id)).fetchone()
            status, note = data['action'], data['note'].strip()
            if current['status'] == status:
                return {'status': status}
            if current['status'] != 'pending':
                raise Problem(409, 'workbench_bonus_decided', '该笔奖励已审核')
            cents = None
            if status == 'confirmed':
                cents = claim['award_cents'] if claim['historical'] else self._workbench_settings(db, org_id)['enrollment_bonus_cents']
            if status == 'confirmed' and not cents:
                raise Problem(409, 'workbench_bonus_unset', '请先由系统管理员设置每笔纳新奖励金额')
            if status == 'confirmed' and cents != data.get('expected_cents'):
                raise Problem(409, 'workbench_bonus_changed', '纳新奖励金额已变化，请刷新后重新核对')
            if status == 'excluded' and not note:
                raise Problem(422, 'workbench_bonus_reason', '请填写不计奖的原因')
            now = self.clock()
            db.execute(sql.SQL('''UPDATE {} SET status=%s,cents=%s,decided_by=%s,decided_at=%s,note=%s
                WHERE org_id=%s AND enrollment_id=%s''').format(table),
                (status,cents,actor['id'],now,note or None,org_id,enrollment_id))
            self._audit(db, actor, 'enrollment_bonus_' + status, enrollment_id, {'cents': cents}, now)
            return {'status': status}
        return self.command(token, 'user', run)

    def workbench_config(self, token, month, data=None):
        first, _, _ = self._monthly_period(month)

        def run(db, actor):
            if not self._can_manage_organization(actor):
                raise Problem(403, 'workbench_admin', '需要全校填报设置权限')
            org_id = actor['org_id']
            campus_managed = self._owner_manages_org(actor)
            candidates = [] if campus_managed else db.execute("""SELECT c.id AS campus_id,c.name AS campus_name,a.user_id,u.display_name,
                    (l.user_id=a.user_id) IS TRUE AS selected
                FROM campuses c LEFT JOIN effective_campus_admin_access a
                    ON a.org_id=c.org_id AND a.campus_id=c.id
                LEFT JOIN users u ON u.org_id=a.org_id AND u.id=a.user_id AND u.active
                LEFT JOIN workbench_campus_leads l ON l.org_id=c.org_id AND l.campus_id=c.id
                WHERE c.org_id=%s ORDER BY c.name,u.display_name""", (org_id,)).fetchall()
            if data is not None:
                valid = {(r['campus_id'], r['user_id']) for r in candidates if r['display_name']}
                if data['leads'].items() - valid or set(data['teacher_options']) - set(TEACHER_OPTIONS):
                    raise Problem(422, 'workbench_config', '请选择在用的本校区管理员和有效的选填项目')
                last_day = day_value(data['last_workday']) if data['last_workday'] else None
                if last_day and last_day.replace(day=1) != first:
                    raise Problem(422, 'workbench_config', '最后工作日必须属于所选月份')
                db.execute('''INSERT INTO workbench_settings VALUES(%s,%s,%s)
                    ON CONFLICT(org_id) DO UPDATE SET enrollment_bonus_cents=excluded.enrollment_bonus_cents,
                    teacher_options=excluded.teacher_options''',
                    (org_id, data['enrollment_bonus_cents'], data['teacher_options']))
                if not campus_managed:
                    db.execute('DELETE FROM workbench_campus_leads WHERE org_id=%s', (org_id,))
                    for campus, user in data['leads'].items():
                        db.execute('INSERT INTO workbench_campus_leads VALUES(%s,%s,%s)', (org_id, campus, user))
                db.execute('DELETE FROM workbench_month_deadlines WHERE org_id=%s AND month=%s', (org_id, month))
                if last_day:
                    db.execute('INSERT INTO workbench_month_deadlines VALUES(%s,%s,%s)', (org_id, month, last_day))
                self._audit(db, actor, 'workbench_configured', month,
                            {'campus_count': len(data['leads']), 'enrollment_bonus_cents': data['enrollment_bonus_cents']},
                            self.clock())
                return {'saved': True}
            row = db.execute('SELECT last_workday FROM workbench_month_deadlines WHERE org_id=%s AND month=%s',
                             (org_id, month)).fetchone()
            return dict(month=month, last_workday=row['last_workday'] if row else None, candidates=candidates,
                        campus_managed=campus_managed,
                        options=[f for f in FORMS['teacher_month']['fields'] if f['optional']],
                        **self._workbench_settings(db, org_id))
        return self.command(token, 'user', run)

    def workbench_campus_lead(self, token, data=None):
        def run(db, actor):
            campus = actor.get('campus_id')
            if not actor.get('owner_manages_operations') or 'campus_admin' not in actor['roles'] or not campus:
                raise Problem(403, 'campus_admin_required', '仅校区管理员可以设置本校区填报负责人')
            org_id = actor['org_id']
            db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('runtime-account-admin:' + org_id,))
            candidates = db.execute('''SELECT u.id,u.display_name FROM users u JOIN effective_campus_admin_access a
                ON a.org_id=u.org_id AND a.user_id=u.id
                WHERE u.org_id=%s AND a.campus_id=%s AND u.active
                ORDER BY u.display_name,u.id''', (org_id, campus)).fetchall()
            active = {row['id'] for row in candidates}
            if actor['id'] not in active:
                raise Problem(403, 'campus_admin_required', '校区权限已变更，请重新登录')
            if data is not None:
                selected = data['user_id']
                if selected and selected not in active:
                    raise Problem(422, 'workbench_config', '请选择在用的本校区管理员')
                if selected:
                    db.execute('''INSERT INTO workbench_campus_leads VALUES(%s,%s,%s)
                        ON CONFLICT(org_id,campus_id) DO UPDATE SET user_id=excluded.user_id''',
                        (org_id, campus, selected))
                else:
                    db.execute('DELETE FROM workbench_campus_leads WHERE org_id=%s AND campus_id=%s',
                               (org_id, campus))
                self._audit(db, actor, 'workbench_configured', campus, {'campus_lead_id': selected}, self.clock())
                return {'saved': True}
            selected = db.execute('SELECT user_id FROM workbench_campus_leads WHERE org_id=%s AND campus_id=%s',
                                  (org_id, campus)).fetchone()
            return {'campus_name': actor['staff_campus_name'], 'candidates': candidates,
                    'selected': selected['user_id'] if selected and selected['user_id'] in active else None}
        return self.command(token, 'user', run)

    def workbench_weekly_plan_leads(self, token, *, campus=None, data=None):
        def run(db, actor):
            if 'performance_reviewer' not in actor['roles']:
                raise Problem(403, 'workbench_weekly_plan_leads', '仅绩效审核员可以设置校区周计划负责人')
            org_id = actor['org_id']
            if data is not None:
                db.execute('SELECT pg_advisory_xact_lock(hashtextextended(%s,0))', ('runtime-account-admin:' + org_id,))
            rows = db.execute('''SELECT c.id AS campus_id,c.name AS campus_name,l.user_id AS selected,
                    u.id AS user_id,u.display_name
                FROM campuses c LEFT JOIN workbench_weekly_plan_leads l ON l.org_id=c.org_id AND l.campus_id=c.id
                LEFT JOIN effective_campus_admin_access a ON a.org_id=c.org_id AND a.campus_id=c.id
                LEFT JOIN users u ON u.org_id=a.org_id AND u.id=a.user_id AND u.active
                WHERE c.org_id=%s AND (%s::text IS NULL OR c.id=%s)
                ORDER BY c.name,u.display_name,u.id''', (org_id, campus, campus)).fetchall()
            campuses = {}
            for row in rows:
                item = campuses.setdefault(row['campus_id'], dict(id=row['campus_id'],name=row['campus_name'],
                                           lead_id=None,candidates=[]))
                if row['user_id']:
                    item['candidates'].append(dict(id=row['user_id'],name=row['display_name']))
                    if row['user_id'] == row['selected']:
                        item['lead_id'] = row['user_id']
            if data is None:
                return {'campuses': list(campuses.values())}
            if campus not in campuses:
                raise Problem(404, 'campus_missing', '未找到该校区')
            selected = data['user_id']
            if selected is not None:
                if selected not in {user['id'] for user in campuses[campus]['candidates']}:
                    raise Problem(422, 'workbench_weekly_plan_lead_invalid', '请选择在用的本校区管理员')
                db.execute('''INSERT INTO workbench_weekly_plan_leads VALUES(%s,%s,%s)
                    ON CONFLICT(org_id,campus_id) DO UPDATE SET user_id=excluded.user_id''', (org_id,campus,selected))
            else:
                db.execute('DELETE FROM workbench_weekly_plan_leads WHERE org_id=%s AND campus_id=%s', (org_id,campus))
            self._audit(db, actor, 'workbench_weekly_plan_lead_changed', campus, {'user_id': selected}, self.clock())
            return {'lead_id': selected}
        return self.command(token, 'user', run)
