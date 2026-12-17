"""PostgreSQL runtime schema for the final tablet/web/WeChat product scope.

Base identities come from fresh_start.POSTGRES_SCHEMA. Historical business rows
stay in read-only archives and are intentionally absent from this runtime schema.
"""
import re

from psycopg.rows import tuple_row

from .fresh_start import POSTGRES_SCHEMA


POSTGRES_RUNTIME_SCHEMA = """
CREATE TABLE schema_migrations (
    version TEXT PRIMARY KEY,
    applied_at BIGINT NOT NULL
);
CREATE TABLE user_credentials (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    password_hash TEXT NOT NULL,
    changed_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, user_id),
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id)
);
CREATE TABLE auth_sessions (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    created_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    revoked_at BIGINT,
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id),
    CHECK(expires_at > created_at)
);
CREATE TABLE user_versions (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 0),
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, user_id),
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id)
);
CREATE TABLE runtime_login_limits (
    bucket TEXT PRIMARY KEY,
    failures INTEGER NOT NULL CHECK(failures >= 0),
    window_start BIGINT NOT NULL,
    blocked_until BIGINT NOT NULL
);
CREATE TABLE device_credentials (
    org_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    generation TEXT NOT NULL,
    token_hash TEXT UNIQUE NOT NULL,
    issued_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    revoked_at BIGINT,
    PRIMARY KEY(org_id, device_id),
    FOREIGN KEY(org_id, device_id) REFERENCES devices(org_id, id),
    CHECK(expires_at > issued_at)
);
CREATE TABLE device_enrollments (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    generation TEXT NOT NULL,
    code_hash TEXT UNIQUE NOT NULL,
    issued_by TEXT NOT NULL,
    issued_at BIGINT NOT NULL,
    expires_at BIGINT NOT NULL,
    consumed_at BIGINT,
    FOREIGN KEY(org_id, device_id) REFERENCES devices(org_id, id),
    FOREIGN KEY(org_id, issued_by) REFERENCES users(org_id, id),
    CHECK(expires_at > issued_at)
);
CREATE TABLE device_classes (
    org_id TEXT NOT NULL,
    device_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    PRIMARY KEY(org_id, device_id, class_id),
    FOREIGN KEY(org_id, device_id) REFERENCES devices(org_id, id),
    FOREIGN KEY(org_id, class_id) REFERENCES classes(org_id, id)
);
CREATE TABLE lessons (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    schedule_id TEXT,
    starts_at BIGINT NOT NULL,
    ends_at BIGINT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('scheduled','cancelled')),
    created_at BIGINT NOT NULL,
    UNIQUE(org_id, id),
    UNIQUE(org_id, class_id, id),
    FOREIGN KEY(org_id, class_id) REFERENCES classes(org_id, id),
    FOREIGN KEY(org_id, schedule_id) REFERENCES class_schedule_templates(org_id, id),
    CHECK(ends_at > starts_at)
);
CREATE UNIQUE INDEX lessons_scheduled_class_time
    ON lessons(org_id, class_id, starts_at) WHERE state='scheduled';
CREATE TABLE lesson_versions (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 0),
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, lesson_id),
    FOREIGN KEY(org_id, lesson_id) REFERENCES lessons(org_id, id)
);
CREATE TABLE lesson_charge_rules (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    charge_units INTEGER NOT NULL CHECK(charge_units > 0),
    revision INTEGER NOT NULL CHECK(revision >= 1),
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, lesson_id),
    FOREIGN KEY(org_id, lesson_id) REFERENCES lessons(org_id, id)
);
CREATE TABLE lesson_teachers (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    teacher_name TEXT NOT NULL,
    PRIMARY KEY(org_id, lesson_id, user_id),
    FOREIGN KEY(org_id, lesson_id) REFERENCES lessons(org_id, id),
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id)
);
CREATE TABLE class_versions (
    org_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 0),
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, class_id),
    FOREIGN KEY(org_id, class_id) REFERENCES classes(org_id, id)
);
CREATE TABLE student_versions (
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 0),
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, student_id),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id)
);
CREATE TABLE lesson_students (
    org_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    expected BOOLEAN NOT NULL,
    charge_units INTEGER NOT NULL CHECK(charge_units > 0),
    PRIMARY KEY(org_id, lesson_id, student_id),
    UNIQUE(org_id, lesson_id, student_id),
    FOREIGN KEY(org_id, class_id, lesson_id) REFERENCES lessons(org_id, class_id, id),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id)
);
CREATE TABLE attendance_records (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('missing','arrived','leave')),
    revision INTEGER NOT NULL CHECK(revision >= 0),
    last_event_id TEXT,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, lesson_id, student_id),
    FOREIGN KEY(org_id, lesson_id, student_id) REFERENCES lesson_students(org_id, lesson_id, student_id)
);
CREATE TABLE attendance_events (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('tablet_checkin','web_face_checkin','makeup','leave','cancel_leave','revoke')),
    event_ref TEXT NOT NULL,
    actor_type TEXT NOT NULL CHECK(actor_type IN ('device','user')),
    actor_id TEXT NOT NULL,
    reason TEXT,
    occurred_at BIGINT NOT NULL,
    recorded_at BIGINT NOT NULL,
    UNIQUE(org_id, actor_type, actor_id, event_ref),
    UNIQUE(org_id, lesson_id, student_id, id),
    FOREIGN KEY(org_id, lesson_id, student_id) REFERENCES lesson_students(org_id, lesson_id, student_id)
);
ALTER TABLE attendance_records
    ADD CONSTRAINT attendance_records_last_event_fk
    FOREIGN KEY(org_id, lesson_id, student_id, last_event_id)
    REFERENCES attendance_events(org_id, lesson_id, student_id, id);
CREATE TABLE student_balances (
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    units INTEGER NOT NULL CHECK(units BETWEEN -1000000 AND 10000000),
    revision INTEGER NOT NULL CHECK(revision >= 0),
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, student_id),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id)
);
CREATE TABLE balance_ledger (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('opening','checkin','makeup','adjustment','renewal','reversal')),
    source_event_id TEXT NOT NULL,
    previous_units INTEGER NOT NULL,
    units_delta INTEGER NOT NULL,
    units INTEGER NOT NULL,
    previous_revision INTEGER NOT NULL,
    revision INTEGER NOT NULL,
    actor_type TEXT NOT NULL CHECK(actor_type IN ('system','device','user')),
    actor_id TEXT,
    reason TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    UNIQUE(org_id, student_id, source_event_id),
    FOREIGN KEY(org_id, student_id) REFERENCES student_balances(org_id, student_id),
    CHECK(revision = previous_revision + 1),
    CHECK(units = previous_units + units_delta)
);
CREATE TABLE enrollment_records (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    occurred_at BIGINT NOT NULL,
    source_ref TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    UNIQUE(org_id, student_id),
    UNIQUE(org_id, source_ref),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id),
    FOREIGN KEY(org_id, class_id) REFERENCES classes(org_id, id),
    FOREIGN KEY(org_id, actor_id) REFERENCES users(org_id, id)
);
CREATE TABLE renewal_records (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    units_added INTEGER NOT NULL CHECK(units_added > 0),
    amount_cents INTEGER NOT NULL CHECK(amount_cents >= 0),
    unit_price_cents INTEGER NOT NULL CHECK(unit_price_cents >= 0),
    occurred_at BIGINT NOT NULL,
    source_ref TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    reason TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    UNIQUE(org_id, source_ref),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id),
    FOREIGN KEY(org_id, course_id) REFERENCES courses(org_id, id),
    FOREIGN KEY(org_id, actor_id) REFERENCES users(org_id, id)
);
CREATE TABLE face_profiles (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    model_version TEXT NOT NULL,
    descriptor_ciphertext BYTEA NOT NULL,
    consent_ref TEXT NOT NULL,
    active BOOLEAN NOT NULL,
    created_at BIGINT NOT NULL,
    retired_at BIGINT,
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id)
);
CREATE UNIQUE INDEX face_profiles_active_student
    ON face_profiles(org_id, student_id) WHERE active;
CREATE TABLE wechat_identities (
    org_id TEXT NOT NULL,
    openid TEXT NOT NULL,
    unionid TEXT,
    created_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, openid),
    UNIQUE(org_id, unionid)
);
CREATE TABLE parent_student_bindings (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    openid TEXT NOT NULL,
    student_id TEXT NOT NULL,
    bound_at BIGINT NOT NULL,
    unbound_at BIGINT,
    UNIQUE(org_id, id),
    FOREIGN KEY(org_id, openid) REFERENCES wechat_identities(org_id, openid),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id)
);
CREATE UNIQUE INDEX parent_student_active_binding
    ON parent_student_bindings(org_id, openid, student_id) WHERE unbound_at IS NULL;
CREATE TABLE notification_outbox (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    binding_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('attendance','renewal','low_hours')),
    source_event_id TEXT NOT NULL,
    payload JSONB NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','sending','sent','failed')),
    attempts INTEGER NOT NULL CHECK(attempts >= 0),
    next_attempt_at BIGINT NOT NULL,
    last_error TEXT,
    provider_message_id TEXT,
    created_at BIGINT NOT NULL,
    sent_at BIGINT,
    UNIQUE(org_id, kind, source_event_id, binding_id),
    FOREIGN KEY(org_id, binding_id) REFERENCES parent_student_bindings(org_id, id),
    FOREIGN KEY(org_id, student_id) REFERENCES students(org_id, id)
);
CREATE TABLE report_runs (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('weekly','monthly')),
    period_start TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version >= 1),
    status TEXT NOT NULL CHECK(status IN ('running','complete','failed')),
    payload JSONB,
    error TEXT,
    requested_by TEXT,
    created_at BIGINT NOT NULL,
    completed_at BIGINT,
    UNIQUE(org_id, kind, period_start, version),
    FOREIGN KEY(org_id, requested_by) REFERENCES users(org_id, id)
);
CREATE TABLE audit_log (
    seq BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    actor_type TEXT NOT NULL CHECK(actor_type IN ('system','device','user')),
    actor_id TEXT,
    action TEXT NOT NULL,
    entity_id TEXT NOT NULL,
    detail JSONB NOT NULL,
    created_at BIGINT NOT NULL
);
CREATE TABLE api_commands (
    org_id TEXT NOT NULL,
    actor_type TEXT NOT NULL CHECK(actor_type IN ('device','user')),
    actor_id TEXT NOT NULL,
    command_ref TEXT NOT NULL,
    request_digest TEXT NOT NULL,
    response JSONB NOT NULL,
    created_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, actor_type, actor_id, command_ref)
);
CREATE FUNCTION prevent_immutable_mutation() RETURNS TRIGGER AS $$
BEGIN
    RAISE EXCEPTION 'immutable business record';
END;
$$ LANGUAGE plpgsql;
CREATE TABLE immutable_registry(table_name TEXT PRIMARY KEY);
INSERT INTO immutable_registry(table_name) VALUES
    ('opening_balances'),('attendance_events'),('balance_ledger'),
    ('enrollment_records'),('renewal_records'),('audit_log'),
    ('migration_receipts'),('immutable_registry');
CREATE TRIGGER immutable_registry_no_change BEFORE UPDATE OR DELETE ON immutable_registry
FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
DO $$
DECLARE name TEXT;
BEGIN
    FOREACH name IN ARRAY ARRAY['opening_balances','attendance_events','balance_ledger',
        'enrollment_records','renewal_records','audit_log','migration_receipts']
    LOOP
        EXECUTE format('CREATE TRIGGER %I BEFORE UPDATE OR DELETE ON %I FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation()',
            name || '_no_change', name);
    END LOOP;
END;
$$;
INSERT INTO schema_migrations VALUES(
    'fresh-start-runtime-v2', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT
);
""".strip() + "\n"


STAFF_FEATURES_VERSION = 'runtime-staff-features-v1'
STAFF_FEATURES_SCHEMA = """
CREATE TABLE campuses (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    name TEXT NOT NULL,
    UNIQUE(org_id, id),
    UNIQUE(org_id, name)
);
CREATE TABLE teacher_campuses (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    PRIMARY KEY(org_id, user_id),
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id),
    FOREIGN KEY(org_id, campus_id) REFERENCES campuses(org_id, id)
);
CREATE TABLE lesson_substitutions (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY(org_id, lesson_id),
    FOREIGN KEY(org_id, lesson_id) REFERENCES lessons(org_id, id),
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id)
);
CREATE VIEW effective_lesson_teachers AS
    SELECT lt.org_id, lt.lesson_id, lt.user_id, FALSE AS is_substitute
    FROM lesson_teachers lt
    WHERE NOT EXISTS (SELECT 1 FROM lesson_substitutions s
                      WHERE s.org_id=lt.org_id AND s.lesson_id=lt.lesson_id)
    UNION ALL
    SELECT org_id, lesson_id, user_id, TRUE FROM lesson_substitutions;
CREATE INDEX users_runtime_login_idx ON users(login);
INSERT INTO schema_migrations VALUES(
    'runtime-staff-features-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT
);
"""


COURSE_FEE_SCHEMA = """
CREATE TABLE course_teaching_fee_rates (
    org_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    version INTEGER NOT NULL CHECK(version > 0),
    effective_at BIGINT NOT NULL,
    rate_cents INTEGER CHECK(rate_cents BETWEEN 0 AND 100000000),
    PRIMARY KEY(org_id, course_id, version),
    FOREIGN KEY(org_id, course_id) REFERENCES courses(org_id, id)
);
CREATE TABLE lesson_fee_courses (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    PRIMARY KEY(org_id, lesson_id),
    FOREIGN KEY(org_id, lesson_id) REFERENCES lessons(org_id, id),
    FOREIGN KEY(org_id, course_id) REFERENCES courses(org_id, id)
);
INSERT INTO schema_migrations VALUES(
    'runtime-course-fees-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT
);
"""


CAMPUS_ACCESS_SCHEMA = """
ALTER TABLE classes ADD COLUMN campus_id TEXT;
ALTER TABLE classes ADD FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id);
ALTER TABLE lessons ADD COLUMN campus_id TEXT;
ALTER TABLE lessons ADD FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id);
ALTER TABLE devices ADD COLUMN campus_id TEXT;
ALTER TABLE devices ADD FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id);
CREATE INDEX classes_by_campus ON classes(org_id,campus_id);
CREATE INDEX lessons_by_campus ON lessons(org_id,campus_id,starts_at);
CREATE INDEX devices_by_campus ON devices(org_id,campus_id);
CREATE TABLE organization_staff_access (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    role TEXT NOT NULL CHECK(role IN ('owner','campus_admin','performance_reviewer')),
    campus_id TEXT,
    PRIMARY KEY(org_id,user_id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    CHECK((role='campus_admin') = (campus_id IS NOT NULL))
);
CREATE TABLE teaching_fee_reviews (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    period TEXT NOT NULL CHECK(period IN ('week','month')),
    period_start TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('submitted','returned','approved','settled')),
    version INTEGER NOT NULL CHECK(version > 0),
    snapshot JSONB NOT NULL,
    updated_by TEXT NOT NULL,
    updated_at BIGINT NOT NULL,
    reason TEXT NOT NULL,
    PRIMARY KEY(org_id,id),
    UNIQUE(org_id,campus_id,period,period_start),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,updated_by) REFERENCES users(org_id,id)
);
CREATE TABLE course_fee_proposals (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    course_id TEXT NOT NULL,
    rate_cents INTEGER CHECK(rate_cents BETWEEN 0 AND 100000000),
    fee_version INTEGER NOT NULL CHECK(fee_version >= 0),
    status TEXT NOT NULL CHECK(status IN ('submitted','approved','returned')),
    reason TEXT NOT NULL,
    submitted_by TEXT NOT NULL,
    submitted_at BIGINT NOT NULL,
    decision_reason TEXT,
    PRIMARY KEY(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,course_id) REFERENCES courses(org_id,id),
    FOREIGN KEY(org_id,submitted_by) REFERENCES users(org_id,id)
);
CREATE UNIQUE INDEX pending_fee_proposal_per_campus ON course_fee_proposals(org_id,campus_id,course_id)
    WHERE status='submitted';
INSERT INTO schema_migrations VALUES(
    'runtime-campus-access-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT
);
"""


PERMISSION_ALIGNMENT_VERSION = 'runtime-permissions-v2'
PERMISSION_ALIGNMENT_SCHEMA = """
ALTER TABLE renewal_records ADD COLUMN campus_id TEXT;
ALTER TABLE renewal_records ADD FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id);
CREATE INDEX renewals_by_campus ON renewal_records(org_id,campus_id,occurred_at);
CREATE TABLE balance_adjustment_requests (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    requested_by TEXT NOT NULL,
    requested_at BIGINT NOT NULL,
    previous_units INTEGER NOT NULL,
    units INTEGER NOT NULL CHECK(units BETWEEN -1000000 AND 10000000),
    balance_revision INTEGER NOT NULL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected')),
    version INTEGER NOT NULL CHECK(version > 0),
    decided_by TEXT,
    decided_at BIGINT,
    decision_reason TEXT,
    PRIMARY KEY(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,requested_by) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id)
);
CREATE UNIQUE INDEX pending_balance_request_per_student
    ON balance_adjustment_requests(org_id,student_id) WHERE status='pending';
INSERT INTO schema_migrations VALUES('runtime-permissions-v2', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


ACCOUNT_ADMIN_VERSION = 'runtime-account-admin-v1'
ACCOUNT_ADMIN_SCHEMA = """
ALTER TABLE organization_staff_access DROP CONSTRAINT organization_staff_access_role_check;
ALTER TABLE organization_staff_access ADD CONSTRAINT organization_staff_access_role_check
    CHECK(role IN ('owner','campus_admin','performance_reviewer','account_admin'));
INSERT INTO schema_migrations VALUES('runtime-account-admin-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


STAFF_WORKFLOWS_VERSION = 'runtime-staff-workflows-v1'
STAFF_WORKFLOWS_SCHEMA = """
ALTER TABLE enrollment_records ADD COLUMN recommended_teacher_id TEXT,
    ADD COLUMN trial_teacher_id TEXT,
    ADD FOREIGN KEY(org_id,recommended_teacher_id) REFERENCES users(org_id,id),
    ADD FOREIGN KEY(org_id,trial_teacher_id) REFERENCES users(org_id,id),
    ADD CHECK ((recommended_teacher_id IS NULL) = (trial_teacher_id IS NULL));
ALTER TABLE course_fee_proposals ADD COLUMN effective_date DATE;
CREATE TABLE student_class_requests (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    source_class_id TEXT NOT NULL,
    target_class_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('promotion','transfer')),
    expected_version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    reason TEXT NOT NULL,
    decision_reason TEXT,
    created_at BIGINT NOT NULL,
    decided_at BIGINT,
    decided_by TEXT,
    PRIMARY KEY(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,source_class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY(org_id,target_class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,requester_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    CHECK(source_class_id<>target_class_id)
);
CREATE UNIQUE INDEX pending_student_class_request ON student_class_requests(org_id,student_id,source_class_id)
    WHERE status='pending';
CREATE TABLE cross_campus_lesson_requests (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    teacher_id TEXT NOT NULL,
    host_campus_id TEXT NOT NULL,
    teacher_campus_id TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    expected_version INTEGER NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    reason TEXT NOT NULL,
    decision_reason TEXT,
    created_at BIGINT NOT NULL,
    decided_at BIGINT,
    decided_by TEXT,
    PRIMARY KEY(org_id,id),
    FOREIGN KEY(org_id,lesson_id) REFERENCES lessons(org_id,id),
    FOREIGN KEY(org_id,teacher_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,host_campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,teacher_campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,requester_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    CHECK(host_campus_id<>teacher_campus_id)
);
CREATE UNIQUE INDEX pending_cross_campus_lesson_request ON cross_campus_lesson_requests(org_id,lesson_id)
    WHERE status='pending';
CREATE TABLE teacher_account_requests (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    login TEXT NOT NULL,
    display_name TEXT NOT NULL,
    requester_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    reason TEXT NOT NULL,
    decision_reason TEXT,
    created_at BIGINT NOT NULL,
    decided_at BIGINT,
    decided_by TEXT,
    user_id TEXT,
    PRIMARY KEY(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,requester_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
CREATE UNIQUE INDEX pending_teacher_account_request ON teacher_account_requests(org_id,login)
    WHERE status='pending';
CREATE TABLE payroll_runs (
    org_id TEXT NOT NULL REFERENCES organizations(id),
    month TEXT NOT NULL,
    published_by TEXT NOT NULL,
    published_at BIGINT NOT NULL,
    source_digest TEXT NOT NULL,
    PRIMARY KEY(org_id,month),
    FOREIGN KEY(org_id,published_by) REFERENCES users(org_id,id)
);
CREATE TABLE payroll_statements (
    org_id TEXT NOT NULL,
    month TEXT NOT NULL,
    teacher_id TEXT NOT NULL,
    display_name TEXT NOT NULL,
    fee_cents BIGINT NOT NULL CHECK(fee_cents>=0),
    adjustment_cents BIGINT NOT NULL,
    adjustment_reason TEXT,
    final_cents BIGINT NOT NULL CHECK(final_cents>=0),
    snapshot JSONB NOT NULL,
    PRIMARY KEY(org_id,month,teacher_id),
    FOREIGN KEY(org_id,month) REFERENCES payroll_runs(org_id,month),
    FOREIGN KEY(org_id,teacher_id) REFERENCES users(org_id,id),
    CHECK(final_cents=fee_cents+adjustment_cents)
);
INSERT INTO schema_migrations VALUES('runtime-staff-workflows-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


REGULAR_SCHEDULE_VERSION = 'runtime-regular-schedule-v1'
REGULAR_SCHEDULE_SCHEMA = """
ALTER TABLE class_schedule_templates ADD COLUMN automatic_charge_units INTEGER
    CHECK(automatic_charge_units BETWEEN 1 AND 10000000);
INSERT INTO schema_migrations VALUES('runtime-regular-schedule-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

SHARED_TEACHING_VERSION = 'runtime-shared-teaching-v1'
SHARED_TEACHING_SCHEMA = """
ALTER TABLE classes ADD COLUMN joint_teaching BOOLEAN NOT NULL DEFAULT FALSE;
ALTER TABLE class_schedule_templates ADD COLUMN co_teacher_id TEXT
    CHECK(co_teacher_id<>teacher_id);
ALTER TABLE class_schedule_templates ADD FOREIGN KEY(org_id,co_teacher_id) REFERENCES users(org_id,id);
ALTER TABLE lesson_teachers ADD COLUMN is_co_teacher BOOLEAN NOT NULL DEFAULT FALSE;
CREATE OR REPLACE VIEW effective_lesson_teachers AS
    SELECT lt.org_id, lt.lesson_id, lt.user_id, FALSE AS is_substitute
    FROM lesson_teachers lt
    WHERE lt.is_co_teacher OR NOT EXISTS (
        SELECT 1 FROM lesson_substitutions s WHERE s.org_id=lt.org_id AND s.lesson_id=lt.lesson_id
    )
    UNION ALL
    SELECT org_id, lesson_id, user_id, TRUE FROM lesson_substitutions;
INSERT INTO schema_migrations VALUES('runtime-shared-teaching-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

ANNUAL_PROGRAM_VERSION = 'runtime-annual-program-v1'
ANNUAL_PROGRAM_SCHEMA = """
CREATE TABLE annual_programs (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    campus_id TEXT NOT NULL,
    name TEXT NOT NULL,
    annual_fee_cents INTEGER NOT NULL CHECK(annual_fee_cents > 0),
    created_at BIGINT NOT NULL,
    UNIQUE(org_id,id),
    UNIQUE(org_id,campus_id,name),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id)
);
CREATE TABLE annual_program_classes (
    org_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    program_id TEXT NOT NULL,
    teacher_rate_cents INTEGER NOT NULL CHECK(teacher_rate_cents BETWEEN 0 AND 100000000),
    PRIMARY KEY(org_id,class_id),
    FOREIGN KEY(org_id,class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY(org_id,program_id) REFERENCES annual_programs(org_id,id)
);
ALTER TABLE lesson_charge_rules DROP CONSTRAINT lesson_charge_rules_charge_units_check,
    ADD CHECK(charge_units >= 0);
ALTER TABLE lesson_students DROP CONSTRAINT lesson_students_charge_units_check,
    ADD CHECK(charge_units >= 0);
CREATE OR REPLACE VIEW effective_device_classes AS
    SELECT d.org_id,d.id AS device_id,c.id AS class_id,d.campus_id AS lesson_campus_id
        FROM devices d JOIN classes c ON c.org_id=d.org_id AND c.campus_id=d.campus_id
        WHERE d.campus_wide AND NOT EXISTS (
            SELECT 1 FROM annual_program_classes a WHERE a.org_id=c.org_id AND a.class_id=c.id
        )
    UNION ALL
    SELECT d.org_id,d.id,dc.class_id,NULL::text
        FROM devices d JOIN device_classes dc ON dc.org_id=d.org_id AND dc.device_id=d.id
        WHERE NOT d.campus_wide AND NOT EXISTS (
            SELECT 1 FROM annual_program_classes a WHERE a.org_id=dc.org_id AND a.class_id=dc.class_id
        );
INSERT INTO schema_migrations VALUES('runtime-annual-program-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

FLEXIBLE_CHECKIN_VERSION = 'runtime-flexible-checkin-v1'
FLEXIBLE_CHECKIN_SCHEMA = """
CREATE TABLE lesson_flexible_checkins (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    PRIMARY KEY(org_id,lesson_id),
    FOREIGN KEY(org_id,lesson_id) REFERENCES lessons(org_id,id)
);
ALTER TABLE classes ADD COLUMN archived_at BIGINT;
ALTER TABLE students ADD COLUMN archived_at BIGINT;
CREATE OR REPLACE VIEW effective_device_classes AS
    SELECT d.org_id,d.id AS device_id,c.id AS class_id,d.campus_id AS lesson_campus_id
        FROM devices d JOIN classes c ON c.org_id=d.org_id AND c.campus_id=d.campus_id
        WHERE d.campus_wide AND c.archived_at IS NULL AND NOT EXISTS (
            SELECT 1 FROM annual_program_classes a WHERE a.org_id=c.org_id AND a.class_id=c.id
        )
    UNION ALL
    SELECT d.org_id,d.id,dc.class_id,NULL::text
        FROM devices d JOIN device_classes dc ON dc.org_id=d.org_id AND dc.device_id=d.id
        JOIN classes c ON c.org_id=dc.org_id AND c.id=dc.class_id
        WHERE NOT d.campus_wide AND c.archived_at IS NULL AND NOT EXISTS (
            SELECT 1 FROM annual_program_classes a WHERE a.org_id=dc.org_id AND a.class_id=dc.class_id
        );
INSERT INTO schema_migrations VALUES('runtime-flexible-checkin-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

TEMPORARY_TRANSFER_VERSION = 'runtime-temporary-transfer-v1'
TEMPORARY_TRANSFER_SCHEMA = """
ALTER TABLE attendance_events DROP CONSTRAINT attendance_events_kind_check,
    ADD CHECK(kind IN ('tablet_checkin','web_face_checkin','makeup','leave','cancel_leave','revoke',
                      'temporary_transfer','temporary_transfer_reverted'));
CREATE TABLE lesson_student_temporary_transfers (
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    source_lesson_id TEXT NOT NULL,
    target_lesson_id TEXT NOT NULL,
    PRIMARY KEY(org_id,source_lesson_id,student_id),
    UNIQUE(org_id,target_lesson_id,student_id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,source_lesson_id) REFERENCES lessons(org_id,id),
    FOREIGN KEY(org_id,target_lesson_id) REFERENCES lessons(org_id,id),
    CHECK(source_lesson_id <> target_lesson_id)
);
INSERT INTO schema_migrations VALUES('runtime-temporary-transfer-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

DEVICE_CAMPUS_SCOPE_VERSION = 'runtime-device-campus-scope-v1'
DEVICE_CAMPUS_SCOPE_SCHEMA = """
ALTER TABLE devices ADD COLUMN campus_wide BOOLEAN NOT NULL DEFAULT FALSE
    CHECK(NOT campus_wide OR campus_id IS NOT NULL);
CREATE VIEW effective_device_classes AS
    SELECT d.org_id,d.id AS device_id,c.id AS class_id,d.campus_id AS lesson_campus_id
        FROM devices d JOIN classes c ON c.org_id=d.org_id AND c.campus_id=d.campus_id
        WHERE d.campus_wide
    UNION ALL
    SELECT d.org_id,d.id,dc.class_id,NULL::text
        FROM devices d JOIN device_classes dc ON dc.org_id=d.org_id AND dc.device_id=d.id
        WHERE NOT d.campus_wide;
INSERT INTO schema_migrations VALUES('runtime-device-campus-scope-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


WORKBENCH_VERSION = 'runtime-workbench-v1'
WORKBENCH_SCHEMA = """
CREATE TABLE workbench_settings (
    org_id TEXT PRIMARY KEY REFERENCES organizations(id),
    enrollment_bonus_cents INTEGER CHECK(enrollment_bonus_cents BETWEEN 1 AND 100000000),
    teacher_options TEXT[] NOT NULL DEFAULT '{}'
);
CREATE TABLE workbench_month_deadlines (
    org_id TEXT NOT NULL REFERENCES organizations(id),
    month TEXT NOT NULL,
    last_workday DATE NOT NULL,
    PRIMARY KEY(org_id,month)
);
CREATE TABLE workbench_campus_leads (
    org_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY(org_id,campus_id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
CREATE TABLE workbench_submissions (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL REFERENCES organizations(id),
    kind TEXT NOT NULL,
    period_key DATE NOT NULL,
    subject_key TEXT NOT NULL,
    campus_id TEXT,
    submitted_by TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('draft','submitted','returned','approved','published')),
    payload JSONB NOT NULL,
    revision INTEGER NOT NULL CHECK(revision>0),
    note TEXT,
    updated_at BIGINT NOT NULL,
    UNIQUE(org_id,id),
    UNIQUE(org_id,kind,period_key,subject_key),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,submitted_by) REFERENCES users(org_id,id)
);
CREATE TABLE workbench_submission_history (
    org_id TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    revision INTEGER NOT NULL,
    action TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    payload JSONB NOT NULL,
    note TEXT,
    created_at BIGINT NOT NULL,
    PRIMARY KEY(org_id,submission_id,revision),
    FOREIGN KEY(org_id,submission_id) REFERENCES workbench_submissions(org_id,id),
    FOREIGN KEY(org_id,actor_id) REFERENCES users(org_id,id)
);
CREATE TABLE workbench_pictures (
    org_id TEXT NOT NULL,
    submission_id TEXT NOT NULL,
    id TEXT NOT NULL,
    media_type TEXT NOT NULL CHECK(media_type IN ('image/png','image/jpeg','image/webp')),
    content BYTEA NOT NULL,
    PRIMARY KEY(org_id,submission_id,id),
    FOREIGN KEY(org_id,submission_id) REFERENCES workbench_submissions(org_id,id)
);
CREATE TABLE workbench_picture_uploads (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    id TEXT NOT NULL,
    part_count INTEGER NOT NULL CHECK(part_count BETWEEN 1 AND 4),
    expires_at BIGINT NOT NULL,
    PRIMARY KEY(org_id,user_id,id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
CREATE INDEX workbench_picture_uploads_expiry ON workbench_picture_uploads(org_id,expires_at);
CREATE TABLE workbench_picture_upload_parts (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    upload_id TEXT NOT NULL,
    part INTEGER NOT NULL CHECK(part BETWEEN 0 AND 3),
    content BYTEA NOT NULL CHECK(octet_length(content) BETWEEN 1 AND 524288),
    PRIMARY KEY(org_id,user_id,upload_id,part),
    FOREIGN KEY(org_id,user_id,upload_id) REFERENCES workbench_picture_uploads(org_id,user_id,id) ON DELETE CASCADE
);
ALTER TABLE enrollment_records ADD COLUMN workbench_grade TEXT, ADD COLUMN workbench_contact TEXT;
CREATE TABLE workbench_renewal_details (
    renewal_id TEXT PRIMARY KEY REFERENCES renewal_records(id),
    org_id TEXT NOT NULL REFERENCES organizations(id),
    grade TEXT NOT NULL,
    contact TEXT NOT NULL,
    previous_course TEXT NOT NULL
);
CREATE TABLE enrollment_bonus_claims (
    enrollment_id TEXT PRIMARY KEY REFERENCES enrollment_records(id),
    org_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    recipient_id TEXT NOT NULL,
    month TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','excluded')),
    cents INTEGER CHECK(cents BETWEEN 1 AND 100000000),
    decided_by TEXT,
    decided_at BIGINT,
    note TEXT,
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,recipient_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    CHECK((status='confirmed') = (cents IS NOT NULL))
);
CREATE INDEX enrollment_bonus_by_month ON enrollment_bonus_claims(org_id,month,status);
ALTER TABLE payroll_statements DROP CONSTRAINT payroll_statements_check;
ALTER TABLE payroll_statements ADD COLUMN enrollment_bonus_cents BIGINT NOT NULL DEFAULT 0
    CHECK(enrollment_bonus_cents>=0);
ALTER TABLE payroll_statements ADD CHECK(final_cents=fee_cents+adjustment_cents+enrollment_bonus_cents);
INSERT INTO schema_migrations VALUES('runtime-workbench-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


OWNER_DUTIES_VERSION = 'runtime-owner-duties-v1'
OWNER_DUTIES_SCHEMA = """
ALTER TABLE organizations ADD COLUMN owner_manages_operations BOOLEAN NOT NULL DEFAULT FALSE;
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM organizations o
        WHERE EXISTS (SELECT 1 FROM organization_staff_access a WHERE a.org_id=o.id
                      AND a.role IN ('owner','account_admin'))
          AND NOT EXISTS (
            SELECT 1 FROM organization_staff_access a
            JOIN users u ON u.org_id=a.org_id AND u.id=a.user_id
            JOIN user_credentials c ON c.org_id=u.org_id AND c.user_id=u.id
            WHERE a.org_id=o.id AND a.role='owner' AND u.active AND NOT u.password_reset_required
          )
    ) THEN
        RAISE EXCEPTION 'An active owner with a usable login is required before retiring account administrators';
    END IF;
END $$;
UPDATE organizations o SET owner_manages_operations=TRUE WHERE EXISTS (
    SELECT 1 FROM organization_staff_access a WHERE a.org_id=o.id AND a.role='owner'
);
WITH retired AS (
    DELETE FROM organization_staff_access a USING organizations o
    WHERE a.org_id=o.id AND o.owner_manages_operations AND a.role='account_admin'
    RETURNING a.org_id,a.user_id
), recorded AS (
    INSERT INTO audit_log(org_id,actor_type,actor_id,action,entity_id,detail,created_at)
    SELECT org_id,'system',NULL,'account_admin_retired',user_id,
           '{"previous_role":"account_admin"}'::jsonb,EXTRACT(EPOCH FROM clock_timestamp())::BIGINT FROM retired
)
UPDATE users u SET active=FALSE FROM retired a WHERE u.org_id=a.org_id AND u.id=a.user_id
    AND NOT EXISTS (SELECT 1 FROM roles r WHERE r.org_id=u.org_id AND r.user_id=u.id AND r.role IN ('teacher','parent'));
UPDATE auth_sessions s SET revoked_at=EXTRACT(EPOCH FROM clock_timestamp())::BIGINT
    WHERE s.revoked_at IS NULL AND EXISTS (
        SELECT 1 FROM audit_log a JOIN organizations o ON o.id=a.org_id
        WHERE a.org_id=s.org_id AND a.entity_id=s.user_id AND a.action='account_admin_retired'
            AND o.owner_manages_operations);
INSERT INTO schema_migrations VALUES('runtime-owner-duties-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


KPI_REPORTS_VERSION = 'runtime-kpi-reports-v1'
KPI_REPORTS_SCHEMA = """
CREATE TABLE workbench_kpi_reports (
    org_id TEXT NOT NULL REFERENCES organizations(id),
    month DATE NOT NULL CHECK(EXTRACT(DAY FROM month)=1),
    revision INTEGER NOT NULL CHECK(revision>0),
    payload JSONB NOT NULL,
    image BYTEA NOT NULL CHECK(octet_length(image) BETWEEN 4 AND 1048576),
    published_by TEXT NOT NULL,
    publication_id TEXT NOT NULL,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id,month),
    UNIQUE(org_id,publication_id),
    FOREIGN KEY(org_id,published_by) REFERENCES users(org_id,id)
);
CREATE TABLE workbench_kpi_drafts (
    org_id TEXT NOT NULL REFERENCES organizations(id),
    user_id TEXT NOT NULL,
    id TEXT NOT NULL,
    month DATE NOT NULL CHECK(EXTRACT(DAY FROM month)=1),
    revision INTEGER NOT NULL CHECK(revision>=0),
    payload JSONB NOT NULL,
    expires_at BIGINT NOT NULL,
    PRIMARY KEY(org_id,user_id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
INSERT INTO schema_migrations VALUES('runtime-kpi-reports-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


KPI_CAMPUS_IMAGES_VERSION = 'runtime-kpi-campus-images-v1'
KPI_CAMPUS_IMAGES_SCHEMA = """
ALTER TABLE workbench_kpi_drafts ADD COLUMN campus_images JSONB NOT NULL DEFAULT '{}';
CREATE TABLE workbench_kpi_campus_images (
    org_id TEXT NOT NULL,
    month DATE NOT NULL,
    campus_id TEXT NOT NULL,
    image BYTEA NOT NULL CHECK(octet_length(image) BETWEEN 4 AND 1048576),
    PRIMARY KEY(org_id,month,campus_id),
    FOREIGN KEY(org_id,month) REFERENCES workbench_kpi_reports(org_id,month),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id)
);
INSERT INTO schema_migrations VALUES('runtime-kpi-campus-images-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


WECHAT_ATTENDANCE_VERSION = 'runtime-wechat-attendance-v1'
WECHAT_ATTENDANCE_SCHEMA = """
CREATE TABLE wechat_parent_invites (
    token_hash TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    issued_by TEXT NOT NULL,
    expires_at BIGINT NOT NULL,
    used_at BIGINT,
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,issued_by) REFERENCES users(org_id,id)
);
CREATE TABLE wechat_parent_sessions (
    token_hash TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    openid TEXT NOT NULL,
    expires_at BIGINT NOT NULL,
    FOREIGN KEY(org_id,openid) REFERENCES wechat_identities(org_id,openid)
);
CREATE INDEX wechat_parent_sessions_expiry ON wechat_parent_sessions(expires_at);
CREATE INDEX wechat_pending_attendance ON notification_outbox(org_id,next_attempt_at,id)
    WHERE kind='attendance' AND status='pending';
INSERT INTO schema_migrations VALUES('runtime-wechat-attendance-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

WECHAT_APPLICATION_VERSION = 'runtime-wechat-parent-applications-v1'
WECHAT_APPLICATION_SCHEMA = """
CREATE TABLE wechat_parent_applications (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    openid TEXT NOT NULL,
    class_id TEXT NOT NULL,
    campus_name TEXT NOT NULL,
    class_name TEXT NOT NULL,
    student_name TEXT NOT NULL,
    guardian_name TEXT NOT NULL,
    relationship TEXT NOT NULL CHECK(relationship IN ('父亲','母亲','其他监护人')),
    created_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','declined')),
    decided_at BIGINT,
    decided_by TEXT,
    student_id TEXT,
    FOREIGN KEY(org_id,openid) REFERENCES wechat_identities(org_id,openid),
    FOREIGN KEY(org_id,class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    CHECK((status='pending') = (decided_at IS NULL)),
    CHECK((status='pending') = (decided_by IS NULL)),
    CHECK((status='approved') = (student_id IS NOT NULL))
);
CREATE INDEX wechat_application_parent ON wechat_parent_applications(org_id,openid,created_at DESC);
CREATE INDEX wechat_application_teacher ON wechat_parent_applications(org_id,class_id,created_at)
    WHERE status='pending';
INSERT INTO schema_migrations VALUES('runtime-wechat-parent-applications-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

WORKBENCH_PICTURE_SIZE_VERSION = 'runtime-workbench-picture-parts-v2'
WORKBENCH_PICTURE_SIZE_SCHEMA = """
ALTER TABLE workbench_picture_uploads DROP CONSTRAINT workbench_picture_uploads_part_count_check,
    ADD CONSTRAINT workbench_picture_uploads_part_count_check CHECK (part_count BETWEEN 1 AND 2047);
ALTER TABLE workbench_picture_upload_parts DROP CONSTRAINT workbench_picture_upload_parts_part_check,
    ADD CONSTRAINT workbench_picture_upload_parts_part_check CHECK (part BETWEEN 0 AND 2046);
INSERT INTO schema_migrations VALUES('runtime-workbench-picture-parts-v2', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

PERSONAL_PROFILE_VERSION = 'runtime-personal-profile-v1'
PERSONAL_PROFILE_SCHEMA = """
CREATE TABLE user_personal_profiles (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    display_name TEXT NOT NULL CHECK (char_length(btrim(display_name)) BETWEEN 1 AND 80),
    birth_date DATE,
    revision INTEGER NOT NULL CHECK (revision > 0),
    PRIMARY KEY(org_id,user_id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
INSERT INTO schema_migrations VALUES('runtime-personal-profile-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

MULTI_CAMPUS_ADMIN_VERSION = 'runtime-multi-campus-admin-v1'
MULTI_CAMPUS_ADMIN_SCHEMA = """
CREATE TABLE campus_admin_additional_access (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    PRIMARY KEY(org_id,user_id,campus_id),
    FOREIGN KEY(org_id,user_id) REFERENCES organization_staff_access(org_id,user_id) ON DELETE CASCADE,
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id)
);
CREATE VIEW effective_campus_admin_access AS
    SELECT org_id,user_id,campus_id FROM organization_staff_access WHERE role='campus_admin'
    UNION
    SELECT x.org_id,x.user_id,x.campus_id FROM campus_admin_additional_access x
    JOIN organization_staff_access a ON a.org_id=x.org_id AND a.user_id=x.user_id AND a.role='campus_admin';
INSERT INTO schema_migrations VALUES('runtime-multi-campus-admin-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

KPI_FORMER_STAFF_VERSION = 'runtime-kpi-former-staff-v1'
KPI_FORMER_STAFF_SCHEMA = """
CREATE TABLE workbench_kpi_former_staff (
    org_id TEXT NOT NULL,
    month DATE NOT NULL CHECK(EXTRACT(DAY FROM month)=1),
    campus_id TEXT NOT NULL,
    display_name TEXT NOT NULL CHECK(char_length(btrim(display_name)) BETWEEN 1 AND 80),
    PRIMARY KEY(org_id,month,campus_id,display_name),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id)
);
INSERT INTO schema_migrations VALUES('runtime-kpi-former-staff-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

TEACHER_FILING_EXTENSIONS_VERSION = 'runtime-teacher-filing-extensions-v1'
TEACHER_FILING_EXTENSIONS_SCHEMA = """
CREATE TABLE workbench_teacher_filing_extensions (
    org_id TEXT NOT NULL REFERENCES organizations(id),
    kind TEXT NOT NULL CHECK(kind IN ('teacher_plan','teacher_month')),
    period_key DATE NOT NULL CHECK(EXTRACT(DAY FROM period_key)=1),
    closes_on DATE NOT NULL,
    PRIMARY KEY(org_id,kind,period_key)
);
INSERT INTO schema_migrations VALUES('runtime-teacher-filing-extensions-v1',
    EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

REGISTRATION_REWARDS_VERSION = 'runtime-registration-rewards-v1'
REGISTRATION_REWARDS_SCHEMA = """
ALTER TABLE enrollment_bonus_claims ADD COLUMN split_teachers BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE enrollment_bonus_claims b SET split_teachers=TRUE
    FROM enrollment_records e
    WHERE e.org_id=b.org_id AND e.id=b.enrollment_id AND b.status='pending'
      AND e.recommended_teacher_id IS NOT NULL AND e.trial_teacher_id IS NOT NULL;
ALTER TABLE renewal_records ADD COLUMN followup_teacher_id TEXT,
    ADD COLUMN renewal_bonus_cents INTEGER NOT NULL DEFAULT 0 CHECK(renewal_bonus_cents>=0),
    ADD FOREIGN KEY(org_id,followup_teacher_id) REFERENCES users(org_id,id),
    ADD CHECK((renewal_bonus_cents>0) = (followup_teacher_id IS NOT NULL) AND
              (renewal_bonus_cents=0 OR amount_cents>0));
CREATE INDEX renewal_rewards_by_date ON renewal_records(org_id,occurred_at) WHERE renewal_bonus_cents>0;
ALTER TABLE payroll_statements DROP CONSTRAINT payroll_statements_check;
ALTER TABLE payroll_statements ADD COLUMN renewal_bonus_cents BIGINT NOT NULL DEFAULT 0 CHECK(renewal_bonus_cents>=0),
    ADD CONSTRAINT payroll_statements_totals_check
        CHECK(final_cents=fee_cents+adjustment_cents+enrollment_bonus_cents+renewal_bonus_cents);
INSERT INTO schema_migrations VALUES('runtime-registration-rewards-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

HISTORICAL_REGISTRATIONS_VERSION = 'runtime-historical-registrations-v1'
HISTORICAL_REGISTRATIONS_SCHEMA = """
CREATE TABLE workbench_historical_registrations (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    student_id TEXT,
    student_name TEXT NOT NULL,
    course_name TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('enrollment','renewal')),
    occurred_on DATE NOT NULL,
    amount_cents INTEGER NOT NULL CHECK(amount_cents>=0),
    recommended_teacher TEXT,
    trial_teacher TEXT,
    followup_teacher TEXT,
    source_file TEXT NOT NULL,
    source_row INTEGER NOT NULL CHECK(source_row>0),
    source_digest TEXT NOT NULL CHECK(length(source_digest)=64),
    created_at BIGINT NOT NULL,
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    UNIQUE(org_id,campus_id,source_digest,source_row)
);
CREATE INDEX historical_registrations_by_date ON workbench_historical_registrations(org_id,occurred_on,campus_id);
INSERT INTO schema_migrations VALUES('runtime-historical-registrations-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""

HISTORICAL_REWARDS_VERSION = 'runtime-historical-rewards-v1'
HISTORICAL_REWARDS_SCHEMA = """
ALTER TABLE workbench_historical_registrations ADD COLUMN followup_teacher_id TEXT,
    ADD COLUMN renewal_bonus_cents INTEGER NOT NULL DEFAULT 0 CHECK(renewal_bonus_cents>=0),
    ADD FOREIGN KEY(org_id,followup_teacher_id) REFERENCES users(org_id,id),
    ADD CHECK((followup_teacher_id IS NOT NULL) = (renewal_bonus_cents>0)
              AND (renewal_bonus_cents=0 OR (kind='renewal' AND amount_cents>0)));
CREATE TABLE workbench_historical_enrollment_rewards (
    enrollment_id TEXT PRIMARY KEY REFERENCES workbench_historical_registrations(id),
    org_id TEXT NOT NULL,
    month TEXT NOT NULL CHECK(month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
    recommended_teacher_id TEXT NOT NULL,
    trial_teacher_id TEXT NOT NULL,
    award_cents INTEGER NOT NULL CHECK(award_cents BETWEEN 1 AND 100000000),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','confirmed','excluded')),
    cents INTEGER CHECK(cents BETWEEN 1 AND 100000000),
    decided_by TEXT,
    decided_at BIGINT,
    note TEXT,
    FOREIGN KEY(org_id,recommended_teacher_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,trial_teacher_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    CHECK((status='confirmed') = (cents IS NOT NULL))
);
CREATE INDEX historical_enrollment_rewards_by_month ON workbench_historical_enrollment_rewards(org_id,month,status);
INSERT INTO schema_migrations VALUES('runtime-historical-rewards-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


HISTORICAL_MONTH_DETAILS_VERSION = 'runtime-historical-month-details-v1'
HISTORICAL_MONTH_DETAILS_SCHEMA = """
ALTER TABLE workbench_historical_registrations
    ADD COLUMN month_only BOOLEAN NOT NULL DEFAULT FALSE,
    ADD COLUMN grade TEXT,
    ADD COLUMN previous_course TEXT,
    ADD COLUMN source_channel TEXT,
    ADD CHECK(NOT month_only OR EXTRACT(DAY FROM occurred_on)=1);
INSERT INTO schema_migrations VALUES('runtime-historical-month-details-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


LESSON_TEACHER_FEE_OVERRIDES_VERSION = 'runtime-lesson-teacher-fee-overrides-v1'
LESSON_TEACHER_FEE_OVERRIDES_SCHEMA = """
CREATE TABLE lesson_teacher_fee_overrides (
    org_id TEXT NOT NULL,
    lesson_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    rate_cents INTEGER NOT NULL CHECK(rate_cents BETWEEN 0 AND 100000000),
    reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 200),
    set_by TEXT NOT NULL,
    updated_at BIGINT NOT NULL,
    PRIMARY KEY(org_id, lesson_id, user_id),
    FOREIGN KEY(org_id, lesson_id) REFERENCES lessons(org_id, id),
    FOREIGN KEY(org_id, user_id) REFERENCES users(org_id, id),
    FOREIGN KEY(org_id, set_by) REFERENCES users(org_id, id)
);
INSERT INTO schema_migrations VALUES('runtime-lesson-teacher-fee-overrides-v1',
    EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


STUDENT_LONG_ABSENCES_VERSION = 'runtime-student-long-absences-v1'
STUDENT_LONG_ABSENCES_SCHEMA = """
CREATE TABLE student_long_absences (
    org_id TEXT NOT NULL,
    id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    source_class_id TEXT NOT NULL,
    source_enrollment_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    requester_id TEXT,
    reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 200),
    created_at BIGINT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected','restored')),
    decision_reason TEXT,
    decided_by TEXT,
    decided_at BIGINT,
    restored_class_id TEXT,
    restored_by TEXT,
    restored_at BIGINT,
    PRIMARY KEY (org_id,id),
    FOREIGN KEY (org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY (org_id,source_class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY (org_id,source_enrollment_id) REFERENCES student_class_enrollments(org_id,id),
    FOREIGN KEY (org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY (org_id,requester_id) REFERENCES users(org_id,id),
    FOREIGN KEY (org_id,decided_by) REFERENCES users(org_id,id),
    FOREIGN KEY (org_id,restored_class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY (org_id,restored_by) REFERENCES users(org_id,id)
);
CREATE UNIQUE INDEX student_long_absences_open ON student_long_absences(org_id,student_id,source_class_id)
    WHERE status IN ('pending','approved');
CREATE INDEX student_long_absences_campus_status ON student_long_absences(org_id,campus_id,status,created_at);

-- Only import explicit historic pauses tied to a closed enrollment that has not been reopened.
WITH historical AS (
    SELECT DISTINCT ON (e.org_id,e.student_id,e.class_id)
        e.org_id,e.student_id,e.class_id,e.id AS enrollment_id,c.campus_id,
        a.seq,a.created_at,u.id AS decided_by
    FROM audit_log a JOIN student_class_enrollments e
        ON e.org_id=a.org_id AND e.student_id=a.entity_id AND e.left_at IS NOT NULL
    JOIN classes c ON c.org_id=e.org_id AND c.id=e.class_id AND c.campus_id IS NOT NULL
    JOIN students s ON s.org_id=e.org_id AND s.id=e.student_id AND s.archived_at IS NULL
    LEFT JOIN users u ON u.org_id=a.org_id AND u.id=a.actor_id AND a.actor_type='user'
    WHERE a.detail->>'reason'='长期不来'
      AND ((a.action='class_student_paused' AND (a.detail->>'enrollment_id'=e.id
           OR (a.detail->>'class_id'=e.class_id AND e.left_at=a.created_at)))
        OR (a.action='admin_student_updated' AND a.detail->>'active'='false'
            AND (a.detail->'previous_class_ids') ? e.class_id AND e.left_at=a.created_at))
      AND NOT EXISTS (SELECT 1 FROM student_class_enrollments newer
          WHERE newer.org_id=e.org_id AND newer.student_id=e.student_id AND newer.class_id=e.class_id
            AND newer.id<>e.id AND (newer.left_at IS NULL OR newer.joined_at>=e.left_at))
    ORDER BY e.org_id,e.student_id,e.class_id,a.created_at DESC,a.seq DESC
)
INSERT INTO student_long_absences(org_id,id,student_id,source_class_id,source_enrollment_id,campus_id,
    reason,created_at,status,decision_reason,decided_by,decided_at)
SELECT org_id,'historical-'||seq||'-'||md5(enrollment_id),student_id,class_id,enrollment_id,campus_id,
       '长期不来',created_at,'approved','从历史操作记录补录',decided_by,created_at
FROM historical;

INSERT INTO schema_migrations VALUES('runtime-student-long-absences-v1',
    EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


WEEKLY_PLAN_LEADS_VERSION = 'runtime-weekly-plan-leads-v1'
WEEKLY_PLAN_LEADS_SCHEMA = """
CREATE TABLE workbench_weekly_plan_leads (
    org_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    PRIMARY KEY(org_id,campus_id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
INSERT INTO schema_migrations VALUES('runtime-weekly-plan-leads-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


TEACHER_PLAN_ACCOUNT_EXTENSIONS_VERSION = 'runtime-teacher-plan-account-extensions-v1'
TEACHER_PLAN_ACCOUNT_EXTENSIONS_SCHEMA = """
CREATE TABLE workbench_teacher_plan_account_extensions (
    org_id TEXT NOT NULL,
    user_id TEXT NOT NULL,
    period_key DATE NOT NULL CHECK(EXTRACT(DAY FROM period_key)=1),
    closes_on DATE NOT NULL CHECK(closes_on>period_key),
    PRIMARY KEY(org_id,user_id,period_key),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
INSERT INTO schema_migrations VALUES('runtime-teacher-plan-account-extensions-v1',
    EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


REGISTRATION_GIFT_HOURS_VERSION = 'runtime-registration-gift-hours-v1'
REGISTRATION_GIFT_HOURS_SCHEMA = """
ALTER TABLE enrollment_records ADD COLUMN gifted_units INTEGER CHECK(gifted_units BETWEEN 0 AND 10000000);
ALTER TABLE renewal_records ADD COLUMN gifted_units INTEGER CHECK(gifted_units BETWEEN 0 AND units_added);
INSERT INTO schema_migrations VALUES('runtime-registration-gift-hours-v1',
    EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


STUDENT_FACE_AVATARS_VERSION = 'runtime-student-face-avatars-v1'
STUDENT_FACE_AVATARS_SCHEMA = """
ALTER TABLE face_profiles ADD COLUMN avatar_ciphertext BYTEA;
INSERT INTO schema_migrations VALUES('runtime-student-face-avatars-v1',
    EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


PRODUCT_RULES_VERSION = 'runtime-registration-policy-v1'
PRODUCT_RULES_SCHEMA = """
CREATE TABLE attendance_fix_requests (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL,campus_id TEXT NOT NULL,lesson_id TEXT NOT NULL,student_id TEXT NOT NULL,
    requester_id TEXT NOT NULL,requested_at BIGINT NOT NULL,reason TEXT NOT NULL,
    from_status TEXT NOT NULL CHECK(from_status IN ('missing','arrived','leave')),
    original_revision INT NOT NULL, charge_units INT NOT NULL CHECK(charge_units>=0),
    status TEXT NOT NULL DEFAULT 'pending' CHECK(status IN ('pending','approved','rejected')),
    decided_by TEXT,decided_at BIGINT,decision_reason TEXT,event_id TEXT,
    payroll_difference BOOLEAN NOT NULL DEFAULT FALSE,
    FOREIGN KEY(org_id,lesson_id) REFERENCES lessons(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,requester_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,decided_by) REFERENCES users(org_id,id),
    CHECK(decided_by IS NULL OR decided_by<>requester_id)
);
CREATE UNIQUE INDEX attendance_fix_pending ON attendance_fix_requests(org_id,lesson_id,student_id) WHERE status='pending';
CREATE TABLE campus_reward_reviewers (
    org_id TEXT NOT NULL,campus_id TEXT NOT NULL,user_id TEXT NOT NULL,
    PRIMARY KEY(org_id,campus_id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,user_id) REFERENCES users(org_id,id)
);
CREATE TABLE campus_reward_rules (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, campus_id TEXT NOT NULL,
    starts_on DATE NOT NULL, enrollment_cents INT NOT NULL CHECK(enrollment_cents BETWEEN 0 AND 100000000),
    renewal_cents INT NOT NULL CHECK(renewal_cents BETWEEN 0 AND 100000000),
    referral_percent INT NOT NULL CHECK(referral_percent BETWEEN 0 AND 100),
    created_by TEXT, created_at BIGINT NOT NULL,
    UNIQUE(org_id,campus_id,starts_on),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,created_by) REFERENCES users(org_id,id)
);
INSERT INTO campus_reward_rules
SELECT 'default-'||id,org_id,id,DATE '1970-01-01',
       CASE WHEN name IN ('庆云','庆云校区') THEN 10000 ELSE 0 END,
       CASE WHEN name IN ('庆云','庆云校区') THEN 5000 ELSE 0 END,50,NULL,EXTRACT(EPOCH FROM clock_timestamp())::BIGINT
FROM campuses WHERE name IN ('庆云','庆云校区','德州','德州校区');
CREATE TABLE enrollment_payments (
    enrollment_id TEXT PRIMARY KEY REFERENCES enrollment_records(id),
    org_id TEXT NOT NULL, amount_cents INTEGER NOT NULL CHECK(amount_cents BETWEEN 0 AND 1000000000),
    note TEXT NOT NULL, recorded_by TEXT NOT NULL, recorded_at BIGINT NOT NULL,
    FOREIGN KEY(org_id,recorded_by) REFERENCES users(org_id,id),
    CHECK(amount_cents>0 OR length(trim(note))>0)
);
CREATE TRIGGER enrollment_payments_immutable BEFORE UPDATE OR DELETE ON enrollment_payments
    FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
CREATE TRIGGER campus_rules_immutable BEFORE UPDATE OR DELETE ON campus_reward_rules
    FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
ALTER TABLE enrollment_bonus_claims ADD COLUMN rule_id TEXT REFERENCES campus_reward_rules(id),
    ADD COLUMN awaiting_rule BOOLEAN NOT NULL DEFAULT FALSE;
DO $$
DECLARE old_check TEXT;
BEGIN
    SELECT conname INTO STRICT old_check FROM pg_constraint WHERE conrelid='renewal_records'::regclass
        AND contype='c' AND pg_get_constraintdef(oid) LIKE '%followup_teacher_id%'
        AND pg_get_constraintdef(oid) LIKE '%renewal_bonus_cents%';
    EXECUTE format('ALTER TABLE renewal_records DROP CONSTRAINT %I',old_check);
END $$;
ALTER TABLE renewal_records ADD CHECK (renewal_bonus_cents=0 OR (followup_teacher_id IS NOT NULL AND amount_cents>0)),
    ADD COLUMN rule_id TEXT REFERENCES campus_reward_rules(id);
CREATE TABLE pending_renewal_rules (
    renewal_id TEXT PRIMARY KEY REFERENCES renewal_records(id),
    rule_id TEXT REFERENCES campus_reward_rules(id)
);
ALTER TABLE users ADD COLUMN activation_expires_at BIGINT;
INSERT INTO schema_migrations VALUES('runtime-registration-policy-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


RECONCILIATION_VERSION = 'runtime-reconciliation-v1'
RECONCILIATION_SCHEMA = """
CREATE TABLE receipt_refunds (
    id TEXT PRIMARY KEY, org_id TEXT NOT NULL, campus_id TEXT NOT NULL, student_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('enrollment','renewal')),
    receipt_id TEXT NOT NULL, source_ref TEXT NOT NULL, original_month TEXT NOT NULL,
    status TEXT NOT NULL CHECK(status IN ('pending','approved','rejected','posted')),
    amount_cents INTEGER NOT NULL CHECK(amount_cents>0),
    purchased_units INTEGER NOT NULL CHECK(purchased_units>=0),
    gifted_units INTEGER NOT NULL CHECK(gifted_units>=0),
    balance_revision INTEGER NOT NULL, requested_by TEXT NOT NULL, requested_at BIGINT NOT NULL, reason TEXT NOT NULL,
    reviewed_by TEXT, reviewed_at BIGINT, review_note TEXT, posted_by TEXT,posted_at BIGINT,proof TEXT,
    original JSONB NOT NULL,
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,requested_by) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,reviewed_by) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,posted_by) REFERENCES users(org_id,id),
    UNIQUE(org_id,proof), CHECK(reviewed_by IS NULL OR reviewed_by<>requested_by),
    CHECK((status='posted')=(proof IS NOT NULL AND posted_at IS NOT NULL))
);
CREATE UNIQUE INDEX refund_one_open ON receipt_refunds(org_id,kind,receipt_id) WHERE status IN ('pending','approved');
CREATE INDEX refunds_month ON receipt_refunds(org_id,posted_at,campus_id);
CREATE TABLE payroll_questions (
    org_id TEXT NOT NULL, month TEXT NOT NULL, teacher_id TEXT NOT NULL,
    question TEXT NOT NULL, asked_at BIGINT NOT NULL, answer TEXT, answered_at BIGINT, answered_by TEXT,
    PRIMARY KEY(org_id,month,teacher_id),
    FOREIGN KEY(org_id,month,teacher_id) REFERENCES payroll_statements(org_id,month,teacher_id),
    FOREIGN KEY(org_id,answered_by) REFERENCES users(org_id,id),
    CHECK(answered_by IS NULL OR answered_by<>teacher_id)
);
CREATE TABLE course_account_links (
    org_id TEXT NOT NULL, campus_id TEXT NOT NULL, person_id TEXT NOT NULL,
    student_id TEXT NOT NULL, linked_at BIGINT NOT NULL, linked_by TEXT NOT NULL,
    PRIMARY KEY(org_id,student_id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,student_id) REFERENCES students(org_id,id),
    FOREIGN KEY(org_id,linked_by) REFERENCES users(org_id,id)
);
CREATE INDEX course_account_person ON course_account_links(org_id,campus_id,person_id);
INSERT INTO schema_migrations VALUES('runtime-reconciliation-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


PRIVACY_VERSION = 'runtime-privacy-v1'
PRIVACY_SCHEMA = """
ALTER TABLE parent_student_bindings ADD COLUMN attendance_enabled BOOLEAN NOT NULL DEFAULT TRUE;
ALTER TABLE face_profiles ADD COLUMN avatar_consent_ref TEXT;
ALTER TABLE face_profiles ADD COLUMN avatar_revision INTEGER NOT NULL DEFAULT 0;
INSERT INTO schema_migrations VALUES('runtime-privacy-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


FOLLOWUPS_VERSION = 'runtime-low-hours-followups-v1'
FOLLOWUPS_SCHEMA = """
CREATE TABLE low_hours_followups (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    student_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    teacher_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('contacted','considering','callback','declined')),
    next_date DATE,
    note TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    closed_at BIGINT,
    renewal_id TEXT,
    position BIGINT GENERATED ALWAYS AS IDENTITY,
    FOREIGN KEY(org_id,student_id) REFERENCES student_balances(org_id,student_id),
    FOREIGN KEY(org_id,class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY(org_id,teacher_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,actor_id) REFERENCES users(org_id,id)
);
CREATE INDEX low_hours_recent ON low_hours_followups(org_id,student_id,position DESC);
INSERT INTO schema_migrations VALUES('runtime-low-hours-followups-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


RECEIPT_DATES_VERSION = 'runtime-receipt-dates-v1'
RECEIPT_DATES_SCHEMA = """
ALTER TABLE enrollment_payments ADD COLUMN paid_on DATE;
ALTER TABLE renewal_records ADD COLUMN paid_on DATE;
INSERT INTO schema_migrations VALUES('runtime-receipt-dates-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


ROSTER_START_VERSION = 'runtime-roster-start-v1'
ROSTER_START_SCHEMA = """
ALTER TABLE student_class_enrollments ADD COLUMN roster_from BIGINT;
INSERT INTO schema_migrations VALUES('runtime-roster-start-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


SELECT_SUBSTITUTE_VERSION = 'runtime-select-substitute-v1'
SELECT_SUBSTITUTE_SCHEMA = """
ALTER TABLE lesson_substitutions ADD COLUMN replaced_teacher_id TEXT,
    ADD FOREIGN KEY(org_id,replaced_teacher_id) REFERENCES users(org_id,id);
ALTER TABLE cross_campus_lesson_requests ADD COLUMN replaced_teacher_id TEXT,
    ADD FOREIGN KEY(org_id,replaced_teacher_id) REFERENCES users(org_id,id);
CREATE OR REPLACE VIEW effective_lesson_teachers AS
    SELECT lt.org_id, lt.lesson_id, lt.user_id, FALSE AS is_substitute
    FROM lesson_teachers lt
    WHERE NOT EXISTS (
        SELECT 1 FROM lesson_substitutions s WHERE s.org_id=lt.org_id AND s.lesson_id=lt.lesson_id
          AND (s.replaced_teacher_id=lt.user_id OR (s.replaced_teacher_id IS NULL AND NOT lt.is_co_teacher))
    )
    UNION ALL
    SELECT org_id, lesson_id, user_id, TRUE FROM lesson_substitutions;
INSERT INTO schema_migrations VALUES('runtime-select-substitute-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


BONUS_REVIEW_VERSION = 'runtime-bonus-review-v1'
BONUS_REVIEW_SCHEMA = """
CREATE TABLE enrollment_bonus_exchanges (
    enrollment_id TEXT NOT NULL REFERENCES enrollment_bonus_claims(enrollment_id),
    revision INTEGER NOT NULL CHECK(revision > 0),
    org_id TEXT NOT NULL,
    actor_id TEXT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('returned','supplemented')),
    note TEXT NOT NULL CHECK(length(trim(note)) BETWEEN 1 AND 400),
    created_at BIGINT NOT NULL,
    PRIMARY KEY(enrollment_id,revision),
    FOREIGN KEY(org_id,actor_id) REFERENCES users(org_id,id),
    CHECK((revision % 2 = 1) = (action = 'returned'))
);
CREATE TRIGGER bonus_exchanges_immutable BEFORE UPDATE OR DELETE ON enrollment_bonus_exchanges
    FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
INSERT INTO schema_migrations VALUES('runtime-bonus-review-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


REWARD_ADJUSTMENTS_VERSION = 'runtime-reward-adjustments-v1'
REWARD_ADJUSTMENTS_SCHEMA = """
CREATE TABLE reward_adjustment_events (
    org_id TEXT NOT NULL, campus_id TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('enrollment','renewal')),
    receipt_id TEXT NOT NULL, revision INTEGER NOT NULL CHECK(revision > 0),
    month TEXT NOT NULL, actor_id TEXT NOT NULL, created_at BIGINT NOT NULL,
    action TEXT NOT NULL CHECK(action IN ('requested','approved','rejected','withdrawn')),
    previous_cents INTEGER NOT NULL CHECK(previous_cents BETWEEN 0 AND 100000000),
    proposed_cents INTEGER NOT NULL CHECK(proposed_cents BETWEEN 0 AND 100000000),
    reason TEXT NOT NULL CHECK(length(trim(reason)) BETWEEN 1 AND 400),
    PRIMARY KEY(org_id,kind,receipt_id,revision),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,actor_id) REFERENCES users(org_id,id),
    CHECK(previous_cents<>proposed_cents),
    CHECK((revision % 2 = 1) = (action='requested'))
);
CREATE INDEX reward_adjustment_month ON reward_adjustment_events(org_id,month,kind,receipt_id);
CREATE TRIGGER reward_adjustments_immutable BEFORE UPDATE OR DELETE ON reward_adjustment_events
    FOR EACH ROW EXECUTE FUNCTION prevent_immutable_mutation();
CREATE VIEW approved_reward_amounts AS
    SELECT DISTINCT ON (org_id,kind,receipt_id) org_id,kind,receipt_id,proposed_cents AS cents
    FROM reward_adjustment_events WHERE action='approved'
    ORDER BY org_id,kind,receipt_id,revision DESC;
INSERT INTO schema_migrations VALUES('runtime-reward-adjustments-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


LOGIN_UPGRADE_VERSION = 'runtime-login-upgrade-v1'
LOGIN_UPGRADE_SCHEMA = """
ALTER TABLE users ADD COLUMN legacy_password BOOLEAN NOT NULL DEFAULT FALSE;
UPDATE users u SET legacy_password=TRUE WHERE NOT u.password_reset_required
    AND EXISTS (SELECT 1 FROM user_credentials c WHERE c.org_id=u.org_id AND c.user_id=u.id);
INSERT INTO schema_migrations VALUES('runtime-login-upgrade-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


TRANSFER_CAPACITY_VERSION = 'runtime-transfer-capacity-v1'
TRANSFER_CAPACITY_SCHEMA = """
ALTER TABLE classes ADD COLUMN transfer_capacity INTEGER CHECK (transfer_capacity > 0);
INSERT INTO schema_migrations VALUES('runtime-transfer-capacity-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


CLASS_HANDOVER_VERSION = 'runtime-class-handover-v1'
CLASS_HANDOVER_SCHEMA = """
ALTER TABLE lesson_teachers ADD COLUMN handover_retained BOOLEAN NOT NULL DEFAULT FALSE;
CREATE TABLE class_handovers (
    id TEXT PRIMARY KEY,
    org_id TEXT NOT NULL,
    campus_id TEXT NOT NULL,
    class_id TEXT NOT NULL,
    outgoing_id TEXT NOT NULL,
    incoming_id TEXT NOT NULL CHECK (incoming_id <> outgoing_id),
    effective_at BIGINT NOT NULL,
    created_by TEXT NOT NULL,
    created_at BIGINT NOT NULL,
    reason TEXT NOT NULL CHECK (length(trim(reason)) BETWEEN 1 AND 200),
    status TEXT NOT NULL CHECK (status IN ('pending','applied','cancelled','blocked')),
    blocked_reason TEXT,
    FOREIGN KEY(org_id,class_id) REFERENCES classes(org_id,id),
    FOREIGN KEY(org_id,campus_id) REFERENCES campuses(org_id,id),
    FOREIGN KEY(org_id,outgoing_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,incoming_id) REFERENCES users(org_id,id),
    FOREIGN KEY(org_id,created_by) REFERENCES users(org_id,id)
);
CREATE UNIQUE INDEX class_handovers_open ON class_handovers(org_id,class_id) WHERE status IN ('pending','blocked');
CREATE INDEX class_handovers_due ON class_handovers(org_id,effective_at) WHERE status='pending';
INSERT INTO schema_migrations VALUES('runtime-class-handover-v1', EXTRACT(EPOCH FROM clock_timestamp())::BIGINT);
"""


def upgrade_staff_schema(connection):
    """Apply runtime migrations in a transaction on an initialized database."""
    with connection.transaction():
        connection.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (STAFF_FEATURES_VERSION,))
        if not connection.execute("SELECT 1 FROM schema_migrations WHERE version='fresh-start-runtime-v2'").fetchone():
            raise ValueError('The runtime schema must already be initialized')
        for version, schema in ((STAFF_FEATURES_VERSION, STAFF_FEATURES_SCHEMA),
                                ('runtime-course-fees-v1', COURSE_FEE_SCHEMA),
                                ('runtime-campus-access-v1', CAMPUS_ACCESS_SCHEMA),
                                (PERMISSION_ALIGNMENT_VERSION, PERMISSION_ALIGNMENT_SCHEMA),
                                (ACCOUNT_ADMIN_VERSION, ACCOUNT_ADMIN_SCHEMA),
                                (STAFF_WORKFLOWS_VERSION, STAFF_WORKFLOWS_SCHEMA),
                                (REGULAR_SCHEDULE_VERSION, REGULAR_SCHEDULE_SCHEMA),
                                (DEVICE_CAMPUS_SCOPE_VERSION, DEVICE_CAMPUS_SCOPE_SCHEMA),
                                (WORKBENCH_VERSION, WORKBENCH_SCHEMA),
                                (OWNER_DUTIES_VERSION, OWNER_DUTIES_SCHEMA),
                                (KPI_REPORTS_VERSION, KPI_REPORTS_SCHEMA),
                                (KPI_CAMPUS_IMAGES_VERSION, KPI_CAMPUS_IMAGES_SCHEMA),
                                (SHARED_TEACHING_VERSION, SHARED_TEACHING_SCHEMA),
                                (ANNUAL_PROGRAM_VERSION, ANNUAL_PROGRAM_SCHEMA),
                                (FLEXIBLE_CHECKIN_VERSION, FLEXIBLE_CHECKIN_SCHEMA),
                                (TEMPORARY_TRANSFER_VERSION, TEMPORARY_TRANSFER_SCHEMA),
                                (WECHAT_ATTENDANCE_VERSION, WECHAT_ATTENDANCE_SCHEMA),
                                (WECHAT_APPLICATION_VERSION, WECHAT_APPLICATION_SCHEMA),
                                (WORKBENCH_PICTURE_SIZE_VERSION, WORKBENCH_PICTURE_SIZE_SCHEMA),
                                (PERSONAL_PROFILE_VERSION, PERSONAL_PROFILE_SCHEMA),
                                (MULTI_CAMPUS_ADMIN_VERSION, MULTI_CAMPUS_ADMIN_SCHEMA),
                                (KPI_FORMER_STAFF_VERSION, KPI_FORMER_STAFF_SCHEMA),
                                (TEACHER_FILING_EXTENSIONS_VERSION, TEACHER_FILING_EXTENSIONS_SCHEMA),
                                (REGISTRATION_REWARDS_VERSION, REGISTRATION_REWARDS_SCHEMA),
                                (HISTORICAL_REGISTRATIONS_VERSION, HISTORICAL_REGISTRATIONS_SCHEMA),
                                (HISTORICAL_REWARDS_VERSION, HISTORICAL_REWARDS_SCHEMA),
                                (HISTORICAL_MONTH_DETAILS_VERSION, HISTORICAL_MONTH_DETAILS_SCHEMA),
                                (LESSON_TEACHER_FEE_OVERRIDES_VERSION, LESSON_TEACHER_FEE_OVERRIDES_SCHEMA),
                                (STUDENT_LONG_ABSENCES_VERSION, STUDENT_LONG_ABSENCES_SCHEMA),
                                (WEEKLY_PLAN_LEADS_VERSION, WEEKLY_PLAN_LEADS_SCHEMA),
                                (TEACHER_PLAN_ACCOUNT_EXTENSIONS_VERSION, TEACHER_PLAN_ACCOUNT_EXTENSIONS_SCHEMA),
                                (REGISTRATION_GIFT_HOURS_VERSION, REGISTRATION_GIFT_HOURS_SCHEMA),
                                (STUDENT_FACE_AVATARS_VERSION, STUDENT_FACE_AVATARS_SCHEMA),
                                (PRODUCT_RULES_VERSION, PRODUCT_RULES_SCHEMA),
                                (RECONCILIATION_VERSION, RECONCILIATION_SCHEMA),
                                (PRIVACY_VERSION, PRIVACY_SCHEMA),
                                (FOLLOWUPS_VERSION, FOLLOWUPS_SCHEMA),
                                (RECEIPT_DATES_VERSION, RECEIPT_DATES_SCHEMA),
                                (ROSTER_START_VERSION, ROSTER_START_SCHEMA),
                                (SELECT_SUBSTITUTE_VERSION, SELECT_SUBSTITUTE_SCHEMA),
                                (BONUS_REVIEW_VERSION, BONUS_REVIEW_SCHEMA),
                                (REWARD_ADJUSTMENTS_VERSION, REWARD_ADJUSTMENTS_SCHEMA),
                                (LOGIN_UPGRADE_VERSION, LOGIN_UPGRADE_SCHEMA),
                                (TRANSFER_CAPACITY_VERSION, TRANSFER_CAPACITY_SCHEMA),
                                (CLASS_HANDOVER_VERSION, CLASS_HANDOVER_SCHEMA)):
            if not connection.execute('SELECT 1 FROM schema_migrations WHERE version=%s', (version,)).fetchone():
                connection.execute(schema)


def full_schema():
    """One transaction-ready DDL script; callers control the transaction."""
    lines = POSTGRES_SCHEMA.strip().splitlines()
    if lines[0] != "BEGIN;" or lines[-1] != "COMMIT;":
        raise ValueError("Unexpected base schema wrapper")
    return ("\n".join(lines[1:-1]) + "\n" + POSTGRES_RUNTIME_SCHEMA + STAFF_FEATURES_SCHEMA
            + COURSE_FEE_SCHEMA + CAMPUS_ACCESS_SCHEMA + PERMISSION_ALIGNMENT_SCHEMA
            + ACCOUNT_ADMIN_SCHEMA + STAFF_WORKFLOWS_SCHEMA + REGULAR_SCHEDULE_SCHEMA
            + DEVICE_CAMPUS_SCOPE_SCHEMA + WORKBENCH_SCHEMA + OWNER_DUTIES_SCHEMA + KPI_REPORTS_SCHEMA
            + KPI_CAMPUS_IMAGES_SCHEMA + SHARED_TEACHING_SCHEMA + ANNUAL_PROGRAM_SCHEMA + FLEXIBLE_CHECKIN_SCHEMA
            + TEMPORARY_TRANSFER_SCHEMA + WECHAT_ATTENDANCE_SCHEMA + WECHAT_APPLICATION_SCHEMA
            + WORKBENCH_PICTURE_SIZE_SCHEMA + PERSONAL_PROFILE_SCHEMA + MULTI_CAMPUS_ADMIN_SCHEMA
            + KPI_FORMER_STAFF_SCHEMA + TEACHER_FILING_EXTENSIONS_SCHEMA + REGISTRATION_REWARDS_SCHEMA
            + HISTORICAL_REGISTRATIONS_SCHEMA + HISTORICAL_REWARDS_SCHEMA + HISTORICAL_MONTH_DETAILS_SCHEMA
            + LESSON_TEACHER_FEE_OVERRIDES_SCHEMA + STUDENT_LONG_ABSENCES_SCHEMA + WEEKLY_PLAN_LEADS_SCHEMA
            + TEACHER_PLAN_ACCOUNT_EXTENSIONS_SCHEMA + REGISTRATION_GIFT_HOURS_SCHEMA + STUDENT_FACE_AVATARS_SCHEMA + PRODUCT_RULES_SCHEMA + RECONCILIATION_SCHEMA + PRIVACY_SCHEMA + FOLLOWUPS_SCHEMA + RECEIPT_DATES_SCHEMA + ROSTER_START_SCHEMA + SELECT_SUBSTITUTE_SCHEMA + BONUS_REVIEW_SCHEMA + REWARD_ADJUSTMENTS_SCHEMA + LOGIN_UPGRADE_SCHEMA + TRANSFER_CAPACITY_SCHEMA + CLASS_HANDOVER_SCHEMA)


REQUIRED_MIGRATIONS = ('fresh-start-runtime-v2', STAFF_FEATURES_VERSION,
                       'runtime-course-fees-v1', 'runtime-campus-access-v1', PERMISSION_ALIGNMENT_VERSION,
                       ACCOUNT_ADMIN_VERSION, STAFF_WORKFLOWS_VERSION, REGULAR_SCHEDULE_VERSION,
                       DEVICE_CAMPUS_SCOPE_VERSION, WORKBENCH_VERSION, OWNER_DUTIES_VERSION, KPI_REPORTS_VERSION,
                       KPI_CAMPUS_IMAGES_VERSION, SHARED_TEACHING_VERSION, ANNUAL_PROGRAM_VERSION,
                       FLEXIBLE_CHECKIN_VERSION, TEMPORARY_TRANSFER_VERSION, WECHAT_ATTENDANCE_VERSION,
                       WECHAT_APPLICATION_VERSION, WORKBENCH_PICTURE_SIZE_VERSION, PERSONAL_PROFILE_VERSION,
                       MULTI_CAMPUS_ADMIN_VERSION, KPI_FORMER_STAFF_VERSION, TEACHER_FILING_EXTENSIONS_VERSION,
                       REGISTRATION_REWARDS_VERSION, HISTORICAL_REGISTRATIONS_VERSION, HISTORICAL_REWARDS_VERSION,
                       HISTORICAL_MONTH_DETAILS_VERSION, LESSON_TEACHER_FEE_OVERRIDES_VERSION,
                       STUDENT_LONG_ABSENCES_VERSION, WEEKLY_PLAN_LEADS_VERSION, TEACHER_PLAN_ACCOUNT_EXTENSIONS_VERSION,
                       REGISTRATION_GIFT_HOURS_VERSION, STUDENT_FACE_AVATARS_VERSION, PRODUCT_RULES_VERSION, RECONCILIATION_VERSION, PRIVACY_VERSION, FOLLOWUPS_VERSION, RECEIPT_DATES_VERSION, ROSTER_START_VERSION, SELECT_SUBSTITUTE_VERSION, BONUS_REVIEW_VERSION, REWARD_ADJUSTMENTS_VERSION, LOGIN_UPGRADE_VERSION, TRANSFER_CAPACITY_VERSION, CLASS_HANDOVER_VERSION)
REQUIRED_TABLES = (*re.findall(r'CREATE TABLE ([a-z_]+)\s*\(', full_schema()), 'effective_device_classes',
                   'effective_campus_admin_access', 'approved_reward_amounts')


def runtime_readiness(connection):
    """Check the current search_path without modifying or upgrading the database."""
    with connection.cursor(row_factory=tuple_row) as cursor:
        cursor.execute("SELECT to_regclass('schema_migrations')")
        if cursor.fetchone()[0] is None:
            return {'status': 'not_initialized', 'initialized': False}
        cursor.execute('SELECT version FROM schema_migrations WHERE version=ANY(%s)',
                       (list(REQUIRED_MIGRATIONS),))
        versions = {row[0] for row in cursor.fetchall()}
        cursor.execute('SELECT name FROM unnest(%s::text[]) AS t(name) WHERE to_regclass(name) IS NULL',
                       (list(REQUIRED_TABLES),))
        missing_tables = [row[0] for row in cursor.fetchall()]
    ready = versions == set(REQUIRED_MIGRATIONS) and not missing_tables
    return {'status': 'ready' if ready else 'schema_incomplete',
            'initialized': REQUIRED_MIGRATIONS[0] in versions}
