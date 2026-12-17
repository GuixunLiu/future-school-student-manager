"""HTTP entry point for the implemented PostgreSQL runtime transactions."""
import asyncio
from contextlib import asynccontextmanager, suppress
from html import escape
import logging
import os
import re
import secrets
from typing import Annotated, Literal
from urllib.parse import parse_qs, unquote

import psycopg
from fastapi import Body, Depends, FastAPI, Header, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import Field

from business.api import LocalGuard
from business.models import Input, Login
from business.store import Problem
from .runtime_service import RuntimeStore, WorkbenchToken
from .runtime_faces import AVATAR_BASE64_LIMIT
from .runtime_schema import runtime_readiness
from .runtime_reports import run_due_reports
from .runtime_kpi import KPI_UPLOAD_LIMIT
from .runtime_workbench import IMAGE_PARTS_MAX
from .runtime_wechat import (APPLICATION_FIELDS, GUARDIAN_RELATIONSHIPS, PARENT_PATH, SESSION_LIFETIME,
                             WechatFailure, WechatGateway)


XLSX_TYPE = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


class TabletCheckinInput(Input):
    event_ref: str = Field(min_length=1, max_length=80)
    lesson_id: str = Field(min_length=1, max_length=200)
    student_id: str = Field(min_length=1, max_length=80)
    occurred_at: int = Field(ge=0, le=253402185599)
    attendance_revision: int = Field(ge=0)
    balance_revision: int = Field(ge=0)
    previous_balance_units: int = Field(ge=-1_000_000, le=10_000_000)
    consumed_units: int = Field(gt=0, le=11_000_000)


class AttendanceCorrectionInput(Input):
    student_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=200)
    event_ref: str = Field(min_length=1, max_length=80)
    expected_revision: int = Field(ge=0)


class BalanceAdjustmentInput(Input):
    units: int = Field(ge=-1_000_000, le=10_000_000)
    reason: str = Field(min_length=1, max_length=200)
    expected_revision: int = Field(ge=0)
    command_ref: str = Field(min_length=1, max_length=80)


class TeacherStudentBalanceInput(BalanceAdjustmentInput):
    class_id: str = Field(min_length=1, max_length=80)


class TeacherStudentCreateInput(Input):
    class_id: str = Field(min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    external_ref: str = Field(min_length=1, max_length=80)
    opening_units: int = Field(ge=-1_000_000, le=10_000_000)
    command_ref: str = Field(min_length=1, max_length=80)


class BalanceDecisionInput(Input):
    action: Literal['approved', 'rejected']
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=200)


class RewardBackupInput(Input):
    user_id: str | None = Field(min_length=1,max_length=80)


class CampusRewardRule(Input):
    campus_id: str = Field(min_length=1,max_length=80)
    starts_on: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    enrollment_cents: int = Field(ge=0,le=100000000)
    renewal_cents: int = Field(ge=0,le=100000000)
    referral_percent: int = Field(ge=0,le=100)


class ReceiptDateInput(Input):
    paid_on: str | None = Field(default=None, pattern=r'^[0-9]{4}-[0-9]{2}-[0-9]{2}$')


class RegistrationInput(ReceiptDateInput):
    shared_source_confirmed: bool | None = None


class EnrollmentPayment(ReceiptDateInput):
    amount_cents: int = Field(ge=0,le=1000000000)
    note: str = Field(min_length=1,max_length=200)
    command_ref: str | None = Field(default=None, min_length=1, max_length=80)


class MonthlyDetailInput(Input):
    month: str = Field(pattern=r'^[0-9]{4}-[0-9]{2}$')
    kind: Literal['enrollment','renewal']
    page: int = Field(default=1, ge=1, le=100000000)
    order: Literal['','date','name','amount'] = ''
    query: str = Field(default='', max_length=120)
    missing: bool = False


class ReceiptRefundInput(Input):
    source_ref: str = Field(min_length=1,max_length=100)
    amount_cents: int = Field(gt=0,le=1000000000)
    purchased_units: int = Field(ge=0,le=10000000)
    gifted_units: int = Field(ge=0,le=10000000)
    reason: str = Field(min_length=1,max_length=200)
    balance_revision: int = Field(ge=0)


class RefundDecision(Input):
    action: Literal['approved','posted','rejected']
    note: str = Field(min_length=1,max_length=200)


class CourseAccountChange(Input):
    action: Literal['link','unlink']
    target_id: str = Field(min_length=1,max_length=80)
    reason: str = Field(min_length=1,max_length=200)
    version: str = Field(pattern=r'^[0-9a-f]{64}$')


class StudentEnrollmentInput(RegistrationInput):
    linked_student_id: str | None = Field(default=None,min_length=1,max_length=80)
    account_version: str | None = Field(default=None,pattern=r'^[0-9a-f]{64}$')
    amount_cents: int = Field(ge=0,le=1000000000)
    payment_note: str | None = Field(default=None,max_length=200)
    class_id: str = Field(min_length=1, max_length=80)
    campus_id: str | None = Field(default=None, min_length=1, max_length=80)
    name: str = Field(min_length=1, max_length=80)
    external_ref: str = Field(min_length=1, max_length=80)
    opening_units: int = Field(ge=-1_000_000, le=10_000_000)
    gifted_units: int = Field(default=0, ge=0, le=10_000_000)
    occurred_at: int = Field(ge=0, le=253402185599)
    source_ref: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)
    recommended_teacher_id: str | None = Field(default=None, min_length=1, max_length=80)
    trial_teacher_id: str | None = Field(default=None, min_length=1, max_length=80)
    grade: str | None = Field(default=None, min_length=1, max_length=40)
    contact: str | None = Field(default=None, min_length=1, max_length=40)


class WechatApplicationDecision(Input):
    decision: Literal['approved', 'declined']
    student_id: str | None = Field(default=None, min_length=1, max_length=80)
    identity_confirmed: bool = False


class WorkbenchFormInput(Input):
    kind: str = Field(max_length=40)
    period: str = Field(max_length=10)
    revision: int = Field(ge=0)
    action: Literal['draft', 'submitted']
    rows: list[dict[str, str]] = Field(min_length=1, max_length=200)
    picture_ids: list[Annotated[str, Field(max_length=80)]] = Field(default_factory=list)
    upload_ids: list[Annotated[str, Field(pattern=r'^[0-9a-f]{32}$')]] = Field(default_factory=list)


class WorkbenchPictureUploadInput(Input):
    upload_id: str = Field(pattern=r'^[0-9a-f]{32}$')
    part: int = Field(ge=0, lt=IMAGE_PARTS_MAX)
    part_count: int = Field(ge=1, le=IMAGE_PARTS_MAX)
    content: str = Field(max_length=699052)


class WorkbenchDecisionInput(Input):
    revision: int = Field(ge=1)
    action: Literal['returned', 'approved', 'published']
    note: str = Field(default='', max_length=400)


class WorkbenchConfigInput(Input):
    enrollment_bonus_cents: int | None = Field(default=None, ge=1, le=100000000)
    teacher_options: list[str] = Field(max_length=4)
    leads: dict[str, str] = Field(max_length=100)
    last_workday: str | None = Field(default=None, max_length=10)


class WorkbenchCampusLeadInput(Input):
    user_id: str | None = Field(default=None, min_length=1, max_length=80)


class WorkbenchBonusInput(Input):
    action: Literal['confirmed', 'excluded', 'returned', 'supplemented']
    expected_revision: int = Field(default=0, ge=0, le=2147483647)
    note: str = Field(default='', max_length=400)
    expected_cents: int | None = Field(default=None, ge=1, le=100000000)


class RewardAdjustmentInput(Input):
    action: Literal['requested', 'approved', 'rejected', 'withdrawn']
    month: str = Field(pattern=r'^\d{4}-(0[1-9]|1[0-2])$')
    expected_revision: int = Field(ge=0, le=2147483646, strict=True)
    expected_cents: int = Field(ge=0, le=100000000, strict=True)
    proposed_cents: int = Field(ge=0, le=100000000, strict=True)
    reason: str = Field(min_length=1, max_length=400)


class WorkbenchRenewalInput(Input):
    grade: str = Field(min_length=1, max_length=40)
    contact: str = Field(min_length=1, max_length=40)
    previous_course: str = Field(min_length=1, max_length=100)


class StudentUpdateInput(Input):
    class_ids: list[str] = Field(min_length=1, max_length=20)
    name: str = Field(min_length=1, max_length=80)
    external_ref: str = Field(min_length=1, max_length=80)
    active: bool
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class CourseCreateInput(Input):
    name: str = Field(min_length=1, max_length=80)
    content: str = Field(min_length=1, max_length=2000)
    unit_price_cents: int = Field(ge=0, le=100_000_000)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class CourseUpdateInput(CourseCreateInput):
    active: bool


class CourseTeachingFeeInput(Input):
    rate_cents: int | None = Field(ge=0, le=100000000)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)
    effective_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')


class ClassCreateInput(Input):
    transfer_capacity: int | None = Field(default=None, ge=1, le=2147483647, strict=True)
    name: str = Field(min_length=1, max_length=80)
    course_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class RegularClassScheduleInput(Input):
    teacher_id: str = Field(min_length=1, max_length=80)
    mode: Literal['single', 'joint', 'alternating'] | None = None
    second_teacher_id: str | None = Field(default=None, min_length=1, max_length=80)
    first_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    start_time: str = Field(pattern=r'^\d{2}:\d{2}$')
    end_time: str = Field(pattern=r'^\d{2}:\d{2}$')
    interval_weeks: int = Field(default=1, ge=1, le=2)


class CampusClassCreateInput(ClassCreateInput):
    campus_id: str | None = Field(default=None, min_length=1, max_length=80)
    schedule: RegularClassScheduleInput | None = None


class ClassUpdateInput(ClassCreateInput):
    expected_version: int = Field(ge=0)


class HandoverPreview(Input):
    outgoing_id: str = Field(min_length=1, max_length=80)
    incoming_id: str = Field(min_length=1, max_length=80)
    effective_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    expected_version: int = Field(ge=0)


class HandoverSubmit(HandoverPreview):
    preview_key: str = Field(min_length=64, max_length=64)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class HandoverCancel(Input):
    handover_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class SubstituteFeeInput(Input):
    teacher_id: str = Field(min_length=1, max_length=80)
    expected_version: int = Field(ge=0)
    rate_cents: int | None = Field(..., strict=True, ge=0, le=100000000)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class ClassTeacherInput(Input):
    teacher_ids: list[str] = Field(default_factory=list, max_length=20)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class ScheduleTemplateInput(Input):
    weekday: int = Field(ge=1, le=7)
    interval_weeks: int = Field(ge=1, le=2)
    anchor_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    start_time: str = Field(pattern=r'^\d{2}:\d{2}$')
    end_time: str = Field(pattern=r'^\d{2}:\d{2}$')
    duration_minutes: int = Field(ge=1, le=720)
    end_day_offset: int = Field(ge=0, le=1)
    effective_date: str = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    teacher_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class ScheduleTemplateCreateInput(ScheduleTemplateInput):
    class_id: str = Field(min_length=1, max_length=80)


class ScheduleTemplateUpdateInput(ScheduleTemplateInput):
    pass


class ScheduleTemplateDeleteInput(Input):
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class AccountCreateInput(Input):
    login: str = Field(min_length=3, max_length=64, pattern=r'^[a-z0-9][a-z0-9_.-]{2,63}$')
    display_name: str = Field(min_length=1, max_length=80)
    password: None = Field(default=None, repr=False)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)
    campus_id: str | None = Field(default=None, min_length=1, max_length=80)


class RuntimeLogin(Login):
    organization: str = Field(default='', min_length=3, max_length=64)
    password: str = Field(min_length=1, repr=False, json_schema_extra={'writeOnly': True})


class ActivateAccount(RuntimeLogin):
    new_password: str = Field(min_length=1,max_length=1024,repr=False,json_schema_extra={'writeOnly':True})


class PersonalProfileInput(Input):
    display_name: str = Field(min_length=1, max_length=80)
    birth_date: str | None = Field(pattern=r'^\d{4}-\d{2}-\d{2}$')
    revision: int = Field(ge=0)


class PersonalPasswordInput(Input):
    current_password: str = Field(min_length=1, repr=False, json_schema_extra={'writeOnly': True})
    new_password: str = Field(min_length=1, max_length=1024, repr=False, json_schema_extra={'writeOnly': True})


class CampusInput(Input):
    name: str = Field(min_length=1, max_length=80)


class TeacherCampusInput(Input):
    campus_id: str = Field(min_length=1, max_length=80)


class AccountProfileInput(Input):
    login: str = Field(min_length=3, max_length=64, pattern=r'^[a-z0-9][a-z0-9_.-]{2,63}$')
    display_name: str = Field(min_length=1, max_length=80)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class StaffAccessInput(Input):
    login: str = Field(min_length=3, max_length=64, pattern=r'^[a-z0-9][a-z0-9_.-]{2,63}$')
    additional_campus_ids: list[Annotated[str, Field(min_length=1,max_length=80)]] | None = None
    user_id: str | None = Field(default=None, min_length=1, max_length=80)
    role: Literal['account_admin', 'campus_admin', 'performance_reviewer'] | None
    campus_id: str | None = Field(default=None, min_length=1, max_length=80)
    display_name: str | None = Field(default=None, min_length=1, max_length=80)
    password: None = Field(default=None, repr=False)
    reason: str = Field(min_length=1, max_length=200)


class ClassCampusInput(Input):
    campus_id: str = Field(min_length=1, max_length=80)
    include_history: bool = False
    reason: str = Field(min_length=1, max_length=200)


class FeeReviewSubmitInput(Input):
    campus_id: str = Field(min_length=1, max_length=80)
    period: Literal['week', 'month']
    date: str = Field(min_length=10, max_length=10)
    reason: str = Field(min_length=1, max_length=200)


class FeeReviewDecisionInput(Input):
    action: Literal['approved', 'returned', 'settled']
    expected_version: int = Field(ge=1)
    reason: str = Field(min_length=1, max_length=200)


class FeeProposalDecisionInput(Input):
    action: Literal['approved', 'returned']
    reason: str = Field(min_length=1, max_length=200)


class LessonSubstituteInput(Input):
    replaced_teacher_id: str | None = Field(default=None,min_length=1,max_length=80)
    teacher_id: str | None = Field(min_length=1, max_length=80)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class StudentClassRequestInput(Input):
    student_id: str = Field(min_length=1, max_length=80)
    source_class_id: str = Field(min_length=1, max_length=80)
    target_class_id: str = Field(min_length=1, max_length=80)
    kind: Literal['promotion', 'transfer']
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class StudentLongAbsenceInput(Input):
    student_id: str = Field(min_length=1, max_length=80)
    class_id: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=200, pattern=r'\S')
    command_ref: str = Field(min_length=1, max_length=80)

class StudentLongAbsenceRestoreInput(Input):
    first_day: str = Field(min_length=10, max_length=10)
    impact_key: str = Field(min_length=1, max_length=100)
    class_id: str = Field(min_length=1, max_length=80)
    command_ref: str = Field(min_length=1, max_length=80)

class TemporaryTransferInput(Input):
    selection_key: str | None = Field(default=None,min_length=1,max_length=100)
    replace_target_id: str | None = Field(default=None,min_length=1,max_length=200)
    target_lesson_id: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)

class TemporaryTransferUndoInput(Input):
    expected_target_id: str | None = Field(default=None, min_length=1, max_length=200)
    expected_revision: int | None = Field(default=None, ge=0)
    command_ref: str = Field(min_length=1, max_length=80)


class CrossCampusLessonInput(LessonSubstituteInput):
    teacher_id: str = Field(min_length=1, max_length=80)


class AttendanceFixInput(Input):
    lesson_id: str = Field(min_length=1,max_length=200)
    student_id: str = Field(min_length=1,max_length=200)
    expected_revision: int = Field(ge=0)
    from_status: Literal['missing','arrived','leave']
    reason: str = Field(min_length=1,max_length=200)
    command_ref: str = Field(min_length=1,max_length=80)


class StaffRequestDecision(Input):
    action: Literal['approved', 'rejected']
    reason: str = Field(min_length=1, max_length=200)


class AbsenceDecision(StaffRequestDecision):
    impact_key: str | None = Field(default=None,max_length=100)


class TeacherAccountRequestInput(Input):
    login: str = Field(min_length=3, max_length=64, pattern=r'^[a-z0-9][a-z0-9_.-]{2,63}$')
    display_name: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class TeacherAccountRequestDecision(StaffRequestDecision):
    password: None = Field(default=None, repr=False)


class PayrollAdjustmentInput(Input):
    teacher_id: str = Field(min_length=1, max_length=80)
    cents: int = Field(ge=-100000000, le=100000000)
    reason: str = Field(min_length=1, max_length=200)


class PayrollQuestion(Input):
    text: str = Field(min_length=1,max_length=500)
    teacher_id: str | None = Field(default=None,min_length=1,max_length=80)


class PayrollPublishInput(Input):
    review_note: str = Field(default='', max_length=500)
    month: str = Field(pattern=r'^\d{4}-\d{2}$')
    source_digest: str = Field(pattern=r'^[0-9a-f]{64}$')
    adjustments: list[PayrollAdjustmentInput] = Field(default_factory=list, max_length=500)
    command_ref: str = Field(min_length=1, max_length=80)


class AccountStatusInput(Input):
    active: bool
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class AccountPasswordInput(Input):
    operator_password: str = Field(min_length=1,max_length=1024,repr=False,json_schema_extra={'writeOnly':True})
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class RenewalInput(RegistrationInput):
    student_id: str = Field(min_length=1, max_length=80)
    course_id: str = Field(min_length=1, max_length=80)
    campus_id: str | None = Field(default=None, min_length=1, max_length=80)
    followup_teacher_id: str | None = Field(default=None, min_length=1, max_length=80)
    units_added: int = Field(gt=0, le=11_000_000)
    gifted_units: int = Field(default=0, ge=0, le=11_000_000)
    amount_cents: int = Field(ge=0, le=100_000_000)
    unit_price_cents: int = Field(ge=0, le=100_000_000)
    occurred_at: int = Field(ge=0, le=253402185599)
    source_ref: str = Field(min_length=1, max_length=100)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class RosterSyncInput(Input):
    command_ref: str = Field(min_length=1, max_length=80)


class LessonChargeRuleInput(Input):
    charge_units: int = Field(gt=0, le=10_000_000)
    expected_revision: int = Field(ge=0)
    command_ref: str = Field(min_length=1, max_length=80)


class LessonCreateInput(Input):
    class_id: str = Field(min_length=1, max_length=80)
    teacher_id: str = Field(min_length=1, max_length=80)
    schedule_id: str | None = Field(default=None, min_length=1, max_length=80)
    starts_at: int = Field(ge=0, le=253402185599)
    ends_at: int = Field(ge=0, le=253402185599)
    charge_units: int = Field(ge=0, le=10_000_000)
    command_ref: str = Field(min_length=1, max_length=80)


class LessonRescheduleInput(Input):
    starts_at: int = Field(ge=0, le=253402185599)
    ends_at: int = Field(ge=0, le=253402185599)
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class LessonCancelInput(Input):
    expected_version: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class ReportGenerateInput(Input):
    kind: str = Field(pattern=r'^(weekly|monthly)$')
    period_start: str = Field(min_length=7, max_length=10)
    command_ref: str = Field(min_length=1, max_length=80)


class ReportRetryInput(Input):
    command_ref: str = Field(min_length=1, max_length=80)


class LowHoursFollowupInput(Input):
    student_id: str = Field(min_length=1, max_length=80)
    class_id: str = Field(min_length=1, max_length=80)
    teacher_id: str = Field(min_length=1, max_length=80)
    state: Literal['contacted', 'considering', 'callback', 'declined']
    next_date: str | None = Field(default=None, pattern=r'^\d{4}-\d{2}-\d{2}$')
    note: str = Field(default='', max_length=200)
    previous_id: str | None = Field(default=None, max_length=80)
    balance_revision: int = Field(ge=0)
    command_ref: str = Field(min_length=1, max_length=80)


class AvatarConsentInput(Input):
    profile_id: str = Field(min_length=1, max_length=80)
    revision: int = Field(ge=0)
    action: Literal['grant', 'revoke']
    reference: str = Field(default='', max_length=120)


class FaceProfileInput(Input):
    model_version: str = Field(min_length=1, max_length=40)
    descriptors: list[list[float]] = Field(min_length=3, max_length=3)
    consent_ref: str = Field(min_length=1, max_length=100)
    command_ref: str = Field(min_length=1, max_length=80)


class TeacherFaceProfileInput(FaceProfileInput):
    student_id: str = Field(min_length=1, max_length=80)
    identity_confirmed: Literal[True]


class TeacherRosterFaceProfileInput(FaceProfileInput):
    class_id: str = Field(min_length=1, max_length=80)
    identity_confirmed: Literal[True]


class FaceCheckinInput(Input):
    event_ref: str = Field(min_length=1, max_length=80)
    student_id: str = Field(min_length=1, max_length=80)
    model_version: str = Field(min_length=1, max_length=40)
    descriptors: list[list[float]] = Field(min_length=3, max_length=3)
    avatar_png: str | None = Field(default=None, max_length=AVATAR_BASE64_LIMIT)


class DeviceEnrollmentInput(Input):
    name: str | None = Field(default=None, min_length=1, max_length=80)
    campus_id: str | None = Field(default=None, min_length=1, max_length=80)
    class_ids: list[str] | None = Field(default=None, min_length=1, max_length=200)
    command_ref: str = Field(min_length=1, max_length=80)


class DeviceCommandInput(Input):
    command_ref: str = Field(min_length=1, max_length=80)


class TabletActivationInput(Input):
    activation_code: str = Field(min_length=47, max_length=47, pattern=r'^wxa_[A-Za-z0-9_-]{43}$')
    expected_org_id: str | None = Field(default=None, min_length=1, max_length=80)
    expected_device_id: str | None = Field(default=None, min_length=1, max_length=80)


def create_app(conninfo, clock=None, *, allow_test_client=False, face_key=None,
               web_face_enabled=False, web_hour_unit_scale=1, teacher_roster_editing=False, public_origin=None,
               trusted_proxies=(), wechat=None):
    roster_face_classes = [value.strip() for value in os.environ.get('RUNTIME_ROSTER_FACE_CLASS_IDS', '').split(',')
                           if value.strip()]
    store = RuntimeStore(conninfo, clock, face_key=face_key, regular_charge_units=web_hour_unit_scale,
                         teacher_roster_editing=teacher_roster_editing,
                         teacher_roster_face_classes=roster_face_classes if web_face_enabled else (), wechat=wechat)
    if wechat is None and clock is None and not allow_test_client:
        store.wechat = WechatGateway.from_environment(os.environ, store.clock)

    async def maintain_regular_schedule():
        while True:
            try:
                await asyncio.to_thread(store.extend_regular_schedule)
            except Exception:
                logging.getLogger(__name__).exception('Could not extend the regular schedule')
            await asyncio.sleep(600)

    async def maintain_report_snapshots():
        while True:
            try:
                await asyncio.to_thread(run_due_reports, store, owner_managed_only=True)
            except Exception:
                logging.getLogger(__name__).exception('Could not generate closed report snapshots')
            await asyncio.sleep(3600)

    async def maintain_wechat_attendance():
        while True:
            try:
                processed = await asyncio.to_thread(store.send_next_wechat_attendance)
            except psycopg.Error:
                logging.getLogger(__name__).warning('WeChat attendance queue temporarily unavailable')
                processed = False
            await asyncio.sleep(0.15 if processed else 3)

    @asynccontextmanager
    async def lifespan(_app):
        tasks = []
        if clock is None and not allow_test_client:
            tasks = [asyncio.create_task(maintain_regular_schedule()),
                     asyncio.create_task(maintain_report_snapshots())]
            if store.wechat:
                tasks.append(asyncio.create_task(maintain_wechat_attendance()))
        try:
            yield
        finally:
            for task in tasks:
                task.cancel()
            for task in tasks:
                with suppress(asyncio.CancelledError):
                    await task

    app = FastAPI(title='未来学校统一运行 API', docs_url=None, redoc_url=None,
                  openapi_url=None, redirect_slashes=False, lifespan=lifespan)
    app.state.runtime_store = store
    app.add_middleware(LocalGuard, allow_test_client=allow_test_client,
                       public_origin=public_origin, trusted_proxies=trusted_proxies,
                       body_limits={('PUT', '/v1/workbench/forms'): 896 * 1024,
                                    ('PUT', '/v1/workbench/feedback-upload'): 768 * 1024,
                                    ('PUT', '/v1/workbench/kpi-import'): KPI_UPLOAD_LIMIT,
                                    ('PUT', '/v1/workbench/kpi-campus-image'): KPI_UPLOAD_LIMIT,
                                    ('PUT', '/v1/workbench/kpi-publish'): KPI_UPLOAD_LIMIT},
                       runtime_pictures=True)

    @app.exception_handler(Problem)
    async def problem(request, error):
        headers = {'WWW-Authenticate': 'Bearer'} if error.status == 401 else {}
        detail = {'code':error.code,'message':error.message}
        if hasattr(error,'kpi_issues'):
            detail['issues'] = error.kpi_issues
        return JSONResponse({'error': detail},
                            status_code=error.status, headers=headers)

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return JSONResponse({'error': {'code': 'invalid_request',
                                       'message': '字段格式不正确或包含未支持的字段'}}, status_code=422)

    @app.exception_handler(psycopg.IntegrityError)
    async def integrity(request, error):
        return JSONResponse({'error': {'code': 'conflict', 'message': '记录冲突，未保存任何更改'}}, status_code=409)

    @app.exception_handler(psycopg.OperationalError)
    async def unavailable(request, error):
        return JSONResponse({'error': {'code': 'storage_unavailable',
                                       'message': '暂时无法保存，请稍后重试'}}, status_code=503)

    def authorization(value: Annotated[str | None, Header(alias='Authorization')] = None,
                      role: Annotated[str | None, Header(alias='X-Workbench-Role')] = None,
                      campus: Annotated[str | None, Header(alias='X-Workbench-Campus',max_length=80)] = None):
        if not value or not value.startswith('Bearer ') or len(value) > 128:
            raise Problem(401, 'unauthorized', '请先登录')
        return value[7:] if role is None and campus is None else WorkbenchToken(value[7:], role, campus)

    Token = Annotated[str, Depends(authorization)]

    parent_cookie, oauth_cookie, csrf_cookie = 'wxparent', 'wxparent_state', 'wxparent_csrf'
    parent_path = PARENT_PATH

    verification = os.environ.get('RUNTIME_WECHAT_DOMAIN_VERIFICATION', '')
    if re.fullmatch(r'[A-Za-z0-9]{16}', verification):
        def wechat_domain_verification():
            return Response(verification, media_type='text/plain')

        app.add_api_route(f'/MP_verify_{verification}.txt', wechat_domain_verification, include_in_schema=False)

    def parent_student_card(student, hidden):
        classes = student['classes']
        has_regular = any(not item['annual'] for item in classes)
        has_annual = any(item['annual'] for item in classes)
        hours = student['remaining_hours']
        if has_regular:
            label = '普通课时余额' if has_annual else '剩余课时'
            balance = f'{escape(hours)} <span>课时</span>' if hours is not None else '待学校核对'
        else:
            label, balance = '课时方式', '按年度计费'
        classrooms = []
        for item in classes:
            details = [name for name in (item['course'] if item['course'] != item['name'] else None,
                                         item['campus'], '年费班' if item['annual'] else None) if name]
            context = f'<small>{escape(" · ".join(details))}</small>' if details else ''
            classrooms.append(f'<li><strong>{escape(item["name"])}</strong>{context}</li>')
        binding_id = escape(student['id'], quote=True)
        enabled = student['attendance_enabled']
        setting, label_action = ('off', '关闭签到提醒') if enabled else ('on', '开启签到提醒')
        binding_field = f'<input type="hidden" name="binding" value="{binding_id}">'
        return (f'<section class="parent-child"><h2>{escape(student["name"])}</h2>'
                f'<dl class="parent-balance"><dt>{label}</dt><dd>{balance}</dd></dl>'
                '<h3>当前班级</h3><ul class="parent-classrooms">' + ''.join(classrooms) + '</ul>'
                f'<form method="post" action="{parent_path}">{hidden}{binding_field}'
                f'<input type="hidden" name="attendance" value="{setting}">'
                f'<button type="submit" class="secondary">{label_action}</button></form>'
                '<p>此设置只影响你接收该学生的签到通知，仍可查看班级和课时。</p>'
                '<details><summary>解除绑定</summary>'
                f'<p>确认解除与{escape(student["name"])}的绑定？解绑后你将无法查看该学生的班级和课时，也不会再收到签到通知。其他监护人不受影响。</p>'
                f'<form method="post" action="{parent_path}">{hidden}{binding_field}'
                '<button type="submit" class="secondary">关闭通知并解绑</button></form></details></section>')

    def parent_page(request, message='', status=200, values=None, *, auto_sign_in=False):
        store._pilot()
        session = request.cookies.get(parent_cookie)
        try:
            students = store.wechat_parent_students(session)
        except Problem as problem:
            if problem.status != 401:
                raise
            students = None
        if students is None and auto_sign_in:
            return wechat_authorize()
        csrf = secrets.token_urlsafe(24)
        error = f'<p class="error" role="alert">{escape(message)}</p>' if message else ''
        content = (f'<p>请从学校服务号进入，或在微信里打开本页。</p>'
                   f'<a class="parent-login-link" href="{parent_path}/authorize">微信登录</a>')
        if students is not None:
            hidden = f'<input type="hidden" name="csrf" value="{csrf}">'
            bindings = ''.join(parent_student_card(student, hidden) for student in students)
            statuses = {'pending':'待任课老师确认','approved':'已通过','declined':'未通过，请联系任课老师','expired':'已过期，请重新申请'}
            applications = store.wechat_parent_applications(session)
            pending = any(item['status'] == 'pending' for item in applications)
            progress = ''.join(f'<li><strong>{escape(item["student_name"])}</strong> · '
                               f'{escape(item["class_name"])} · {statuses[item["status"]]}</li>'
                               for item in applications)
            info = ('<ul class="parent-progress">' + progress + '</ul>') if progress else ''
            if info:
                if students:
                    info = '<details><summary>申请进度</summary>' + info + '</details>'
                else:
                    info = '<section><h2>申请进度</h2>' + info + '</section>'
            show_form = not (students or pending) or values is not None
            values = values or {}
            classroom = store.wechat_open_classroom(session)
            labels = {'student_name':'学生姓名','guardian_name':'监护人姓名'}
            fields = ''.join(f'<label for="{key}">{labels[key]}</label><input id="{key}" name="{key}" type="text" '
                             f'maxlength="80" autocomplete="off" value="{escape(values.get(key, ""), quote=True)}" required>'
                             for key in labels)
            options = ['<option value="">请选择</option>']
            for item in GUARDIAN_RELATIONSHIPS:
                selected = ' selected' if item == values.get('relationship') else ''
                options.append(f'<option{selected}>{item}</option>')
            if classroom:
                fields = ''.join(f'<label for="{key}">{title}</label><select id="{key}" name="{key}" required>'
                                 f'<option>{escape(classroom[key])}</option></select>'
                                 for key, title in [('campus_name','校区'),('class_name','班级')]) + fields
            form = ('<p>目前仅开放下列班级。请核对校区和班级后提交，由任课老师核实。其他班级请联系任课老师。</p>'
                    f'<form method="post" action="{parent_path}">' + hidden + fields
                    + '<label for="relationship">与学生的关系</label><select id="relationship" name="relationship" required>'
                    + ''.join(options) + '</select><button type="submit">提交绑定申请</button></form>')
            if not classroom:
                form = '<p>暂未开放绑定，请联系任课老师。</p>'
            if students or pending:
                title = '绑定另一位学生' if students else '提交另一份申请'
                form = f'<details{" open" if show_form else ""}><summary>{title}</summary>' + form + '</details>'
            else:
                form = '<section><h2>绑定学生</h2>' + form + '</section>'
            content = bindings + info + form
        response = HTMLResponse('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
                                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                                '<title>我的孩子 · 未来学校</title><link rel="stylesheet" href="/workspace.css">'
                                f'<link rel="stylesheet" href="{parent_path}/style.css?v=1"></head>'
                                '<body><main><section class="panel login wechat-parent"><h1>我的孩子</h1>' + error + content
                                + '</section></main></body></html>', status_code=status)
        response.set_cookie(csrf_cookie, csrf, path=parent_path, secure=True, httponly=True, samesite='lax')
        return response

    @app.get('/v1/teacher/wechat-parent-applications')
    def wechat_teacher_applications(token: Token):
        return store.wechat_teacher_applications(token)

    @app.post('/v1/teacher/wechat-parent-applications/{request_id}')
    def wechat_decide_application(request_id: str, data: WechatApplicationDecision, token: Token):
        return store.decide_wechat_application(token, request_id, data.decision, data.student_id, data.identity_confirmed)

    @app.get(parent_path)
    def wechat_parents(request: Request):
        came_from_wechat = request.query_params.get('after_wechat') == '1'
        embedded = 'micromessenger' in request.headers.get('user-agent', '').lower()
        return parent_page(request, auto_sign_in=embedded and not came_from_wechat)

    @app.get(parent_path + '/style.css')
    def wechat_parent_style():
        return FileResponse(assets / 'wechat-parents.css', media_type='text/css')

    @app.get(parent_path + '/authorize')
    def wechat_authorize():
        pilot = store._pilot()
        state = secrets.token_urlsafe(24)
        response = RedirectResponse(pilot.authorize_url(state), status_code=303)
        response.set_cookie(oauth_cookie, state, max_age=600, path=parent_path + '/callback',
                            secure=True, httponly=True, samesite='lax')
        return response

    @app.get(parent_path + '/callback')
    def wechat_callback(request: Request, code: str = '', state: str = ''):
        pilot = store._pilot()
        cookie_state = request.cookies.get(oauth_cookie, '')
        if (not re.fullmatch(r'[A-Za-z0-9_-]{32}', state) or not re.fullmatch(r'[A-Za-z0-9_-]{32}', cookie_state)
                or not secrets.compare_digest(cookie_state, state)):
            return parent_page(request, '微信登录已过期，请重新进入。', 400)
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,128}', code):
            return parent_page(request, '请重新完成微信登录。', 400)
        try:
            session = store.create_wechat_parent_session(pilot.get_openid(code))
        except WechatFailure:
            return parent_page(request, '微信登录暂时不可用，请稍后重试。', 502)
        response = RedirectResponse(parent_path + '?after_wechat=1', status_code=303)
        response.delete_cookie(oauth_cookie, path=parent_path + '/callback')
        response.set_cookie(parent_cookie, session, max_age=SESSION_LIFETIME, path=parent_path,
                            secure=True, httponly=True, samesite='lax')
        return response

    @app.post(parent_path)
    async def wechat_update_parent(request: Request):
        store._pilot()
        if request.headers.get('content-type') != 'application/x-www-form-urlencoded':
            return await asyncio.to_thread(parent_page, request, '请从家长页面提交操作。', 400)
        try:
            fields = parse_qs((await request.body()).decode('utf-8'), max_num_fields=6, keep_blank_values=True)
            csrf, = fields.pop('csrf', [''])
        except (UnicodeError, ValueError):
            return await asyncio.to_thread(parent_page, request, '请重新填写。', 400)
        csrf_from_cookie = request.cookies.get(csrf_cookie, '')
        if (not re.fullmatch(r'[A-Za-z0-9_-]{32}', csrf) or not re.fullmatch(r'[A-Za-z0-9_-]{32}', csrf_from_cookie)
                or not secrets.compare_digest(csrf_from_cookie, csrf)):
            return await asyncio.to_thread(parent_page, request, '页面已更新，请重试。', 403)
        session = request.cookies.get(parent_cookie)
        submitted = None
        try:
            if fields.keys() == set(APPLICATION_FIELDS) and all(len(item) == 1 for item in fields.values()):
                submitted = {key: fields[key][0][:80] for key in APPLICATION_FIELDS}
                if any(len(item[0]) > 80 for item in fields.values()):
                    raise Problem(422, 'wechat_application_invalid', '每项内容最多填写 80 字')
                await asyncio.to_thread(store.apply_wechat_parent, session, submitted)
            elif fields.keys() == {'invite'} and len(fields['invite']) == 1 and re.fullmatch(r'[A-Za-z0-9_-]{24}', fields['invite'][0]):
                await asyncio.to_thread(store.bind_wechat_parent, session, fields['invite'][0])
            elif (fields.keys() == {'binding', 'attendance'} and len(fields['binding']) == 1
                  and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', fields['binding'][0])
                  and fields['attendance'] in (['on'], ['off'])):
                await asyncio.to_thread(store.set_parent_alerts, session, fields['binding'][0], fields['attendance'] == ['on'])
            elif fields.keys() == {'binding'} and len(fields['binding']) == 1 and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', fields['binding'][0]):
                await asyncio.to_thread(store.unbind_wechat_parent, session, fields['binding'][0])
            else:
                return await asyncio.to_thread(parent_page, request, '请核对提交的资料。', 400)
        except Problem as problem:
            return await asyncio.to_thread(parent_page, request, problem.message, problem.status, submitted)
        except WechatFailure:
            return await asyncio.to_thread(parent_page, request, '微信服务暂时不可用，请稍后重试。', 502, submitted)
        return RedirectResponse(parent_path, status_code=303)

    def require_web_face():
        if not web_face_enabled:
            raise Problem(403, 'web_face_paused', '等待开放')

    from pathlib import Path
    from fastapi.responses import FileResponse
    assets = Path(__file__).parent / 'web'

    @app.get('/runtime')
    def runtime_page():
        return FileResponse(assets / 'runtime.html', media_type='text/html')

    @app.get('/runtime.js')
    def runtime_script():
        return FileResponse(assets / 'runtime.js', media_type='application/javascript')

    @app.get('/runtime.css')
    def runtime_styles():
        return FileResponse(assets / 'runtime.css', media_type='text/css')

    @app.get('/campus-workspace.js')
    def campus_workspace_script():
        return FileResponse(assets / 'campus-workspace.js', media_type='application/javascript')

    @app.get('/teacher-runtime.js')
    def teacher_runtime_script():
        return FileResponse(assets / 'teacher-runtime.js', media_type='application/javascript')

    @app.get('/teacher-report.js')
    def teacher_report_script():
        return FileResponse(assets / 'teacher-report.js', media_type='application/javascript')

    @app.get('/report-history.js')
    def report_history_script():
        return FileResponse(assets / 'report-history.js', media_type='application/javascript')

    @app.get('/admin-report.js')
    def admin_report_script():
        return FileResponse(assets / 'admin-report.js', media_type='application/javascript')

    @app.get('/admin-monthly.js')
    def admin_monthly_script():
        return FileResponse(assets / 'admin-monthly.js', media_type='application/javascript')

    @app.get('/admin-balances.js')
    def admin_balances_script():
        return FileResponse(assets / 'admin-balances.js', media_type='application/javascript')

    @app.get('/admin-renewal.js')
    def admin_renewal_script():
        return FileResponse(assets / 'admin-renewal.js', media_type='application/javascript')

    @app.get('/admin-enrollment.js')
    def admin_enrollment_script():
        return FileResponse(assets / 'admin-enrollment.js', media_type='application/javascript')

    @app.get('/staff-workflows.js')
    def staff_workflows_script():
        return FileResponse(assets / 'staff-workflows.js', media_type='application/javascript')

    @app.get('/workbench-submissions.js')
    def workbench_submissions_script():
        return FileResponse(assets / 'workbench-submissions.js', media_type='application/javascript')

    @app.get('/workbench-kpi.js')
    def workbench_kpi_script():
        return FileResponse(assets / 'workbench-kpi.js', media_type='application/javascript')

    @app.get('/admin-roster-sync.js')
    def admin_roster_sync_script():
        return FileResponse(assets / 'admin-roster-sync.js', media_type='application/javascript')

    @app.get('/admin-accounts.js')
    def admin_accounts_script():
        return FileResponse(assets / 'admin-accounts.js', media_type='application/javascript')

    @app.get('/admin-schedule.js')
    def admin_schedule_script():
        return FileResponse(assets / 'admin-schedule.js', media_type='application/javascript')

    @app.get('/admin-directory.js')
    def admin_directory_script():
        return FileResponse(assets / 'admin-directory.js', media_type='application/javascript')

    @app.get('/face-engine.js')
    def face_engine_script():
        return FileResponse(assets / 'face-engine.js', media_type='application/javascript')

    @app.get('/teacher-face.js')
    def teacher_face_script():
        return FileResponse(assets / 'teacher-face.js', media_type='application/javascript')

    @app.get('/admin-face.js')
    def admin_face_script():
        return FileResponse(assets / 'admin-face.js', media_type='application/javascript')

    face_runtime_assets = {
        'face-api.min.js': 'application/javascript',
        'ort.wasm.min.js': 'application/javascript',
        'ort-wasm-simd-threaded.mjs': 'application/javascript',
        'ort-wasm-simd-threaded.wasm': 'application/wasm'}
    face_model_assets = {
        'tiny_face_detector_model-weights_manifest.json', 'tiny_face_detector_model-shard1',
        'face_landmark_68_tiny_model-weights_manifest.json', 'face_landmark_68_tiny_model-shard1',
        'sface_int8bq.onnx'}

    @app.get('/face-runtime/{filename}')
    def face_runtime_asset(filename: str):
        if filename not in face_runtime_assets:
            raise Problem(404, 'asset_not_found', '人脸组件不存在')
        return FileResponse(assets / filename, media_type=face_runtime_assets[filename])

    @app.get('/face-models/{filename}')
    def face_model_asset(filename: str):
        if filename not in face_model_assets:
            raise Problem(404, 'asset_not_found', '人脸模型不存在')
        media_type = 'application/json' if filename.endswith('.json') else 'application/octet-stream'
        return FileResponse(assets / 'face-models' / filename, media_type=media_type)

    @app.get('/workspace.css')
    def workspace_styles():
        return FileResponse(assets / 'workspace.css', media_type='text/css')

    @app.get('/future-school-logo.png')
    def runtime_logo():
        return FileResponse(assets / 'future-school-logo.png', media_type='image/png')

    @app.get('/health/ready')
    def health():
        try:
            with store.connect() as db:
                state = runtime_readiness(db)
        except psycopg.Error:
            state = {'status': 'database_unavailable', 'initialized': False}
        return JSONResponse({**state, 'schema': 'fresh-start-runtime-v2',
                             'production_ready': False, 'wechat_sending_enabled': bool(store.wechat)},
                            status_code=200 if state['status'] == 'ready' else 503)

    @app.get('/v1/me')
    def me(token: Token):
        identity = store.me(token)
        if identity['kind'] == 'user':
            identity['web_face_enabled'] = web_face_enabled
            identity['web_hour_unit_scale'] = web_hour_unit_scale
            if store.wechat_teacher_can_review(identity):
                identity['wechat_teacher_review_enabled'] = True
        return identity

    @app.post('/v1/auth/activate')
    def activate_account(data: ActivateAccount, request: Request):
        return store.login(data.organization,data.login,data.password,request.client.host if request.client else 'unknown',
                           activation_password=data.new_password)

    @app.post('/v1/auth/login')
    def login(data: RuntimeLogin, request: Request):
        return store.login(data.organization, data.login, data.password, request.client.host if request.client else 'unknown')

    @app.post('/v1/auth/logout')
    def logout(token: Token):
        return store.logout(token)

    @app.get('/v1/me/profile')
    def personal_profile(token: Token):
        return store.personal_profile(token)

    @app.put('/v1/me/profile')
    def save_personal_profile(data: PersonalProfileInput, token: Token):
        return store.save_personal_profile(token, data.model_dump())

    @app.put('/v1/me/password')
    def change_personal_password(data: PersonalPasswordInput, token: Token):
        return store.change_personal_password(token, data.current_password, data.new_password)

    @app.get('/v1/admin/students')
    def admin_students(token: Token):
        return store.admin_students(token)

    @app.get('/v1/admin/enrollment-preview')
    def admin_enrollment_preview(class_id: str, token: Token, campus_id: str | None = None):
        return store.enrollment_preview(token, class_id, campus_id=campus_id)

    @app.get('/v1/teacher/enrollment-preview')
    def teacher_enrollment_preview(class_id: str, token: Token):
        return store.enrollment_preview(token, class_id, teacher=True)

    @app.post('/v1/admin/students/check')
    def check_student_receipt(data: StudentEnrollmentInput, token: Token):
        return store.admin_create_student(token, data.model_dump(exclude_none=True), check_only=True)

    @app.post('/v1/admin/students', status_code=201)
    def admin_create_student(data: StudentEnrollmentInput, response: Response, token: Token):
        result = store.admin_create_student(token, data.model_dump(exclude_none=True))
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/admin/students/{student_id}')
    def admin_update_student(student_id: str, data: StudentUpdateInput, token: Token):
        return store.admin_update_student(token, student_id, data.model_dump())

    @app.get('/v1/owner/campus-overview')
    def owner_campus_overview(token: Token):
        return store.owner_campus_overview(token)

    @app.get('/v1/low-hours/{scope}')
    def low_hours_followups(scope: Literal['teacher', 'campus'], token: Token):
        return store.low_hours_followups(token, scope)

    @app.post('/v1/low-hours/{scope}')
    def save_low_hours_followup(scope: Literal['teacher', 'campus'], data: LowHoursFollowupInput, token: Token):
        return store.low_hours_followups(token, scope, data.model_dump())

    @app.get('/v1/admin/students/{student_id}/avatar-consent')
    def avatar_consent(student_id: str, token: Token):
        return store.admin_avatar_consent(token, student_id)

    @app.put('/v1/admin/students/{student_id}/avatar-consent')
    def change_avatar_consent(student_id: str, data: AvatarConsentInput, token: Token):
        return store.admin_avatar_consent(token, student_id, data.model_dump())

    @app.put('/v1/admin/students/{student_id}/face-profile', status_code=201)
    def admin_face_profile(student_id: str, data: FaceProfileInput, response: Response, token: Token):
        require_web_face()
        result = store.admin_face_profile(token, student_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.post('/v1/admin/lessons/{lesson_id}/charge-rule', status_code=201)
    def admin_set_lesson_charge_rule(lesson_id: str, data: LessonChargeRuleInput, response: Response, token: Token):
        result = store.admin_set_lesson_charge_rule(token, lesson_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/admin/students/{student_id}/future-lessons')
    def admin_future_lessons(student_id: str, token: Token):
        return store.admin_future_lessons(token, student_id)

    @app.post('/v1/admin/students/{student_id}/future-lessons', status_code=201)
    def admin_sync_future_lessons(student_id: str, data: RosterSyncInput, response: Response, token: Token):
        result = store.admin_sync_future_lessons(token, student_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/refunds/{kind}/{key}')
    def receipt_for_refund(token: Token, kind: Literal['renewal','enrollment'], key: str):
        return store.request_refund(token, kind, key)

    @app.post('/v1/refunds/{kind}/{key}')
    def request_refund(token: Token, kind: Literal['renewal','enrollment'], key: str, data: ReceiptRefundInput):
        return store.request_refund(token, kind, key, data.model_dump())

    @app.put('/v1/refunds/{rid}')
    def process_refund(token: Token, rid: str, data: RefundDecision):
        return store.process_refund(token,rid,data.action,data.note)

    @app.get('/v1/admin/course-accounts/{student_id}')
    def course_accounts(token: Token, student_id: str):
        return store.course_accounts(token, student_id)

    @app.put('/v1/admin/course-accounts/{student_id}')
    def update_course_accounts(token: Token, student_id: str, data: CourseAccountChange):
        return store.course_accounts(token, student_id, data.model_dump())

    def renewal_payload(data: RenewalInput):
        # Preserve the legacy digest, including the default null campus_id.
        exclude = {key for key in ('followup_teacher_id','paid_on','shared_source_confirmed') if getattr(data,key) is None}
        return data.model_dump(exclude=exclude)

    @app.post('/v1/admin/renewals/check')
    def check_renewal_receipt(data: RenewalInput, token: Token):
        return store.admin_renewal(token, renewal_payload(data), check_only=True)

    @app.post('/v1/admin/renewals', status_code=201)
    def admin_renewal(data: RenewalInput, response: Response, token: Token):
        result = store.admin_renewal(token, renewal_payload(data))
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/admin/courses')
    def admin_courses(token: Token):
        return store.admin_courses(token)

    @app.post('/v1/admin/courses', status_code=201)
    def admin_create_course(data: CourseCreateInput, response: Response, token: Token):
        result = store.admin_create_course(token, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/admin/courses/{course_id}')
    def admin_update_course(course_id: str, data: CourseUpdateInput, token: Token):
        return store.admin_update_course(token, course_id, data.model_dump())

    @app.put('/v1/admin/courses/{course_id}/teaching-fee')
    def admin_course_teaching_fee(course_id: str, data: CourseTeachingFeeInput, token: Token):
        return store.admin_set_course_teaching_fee(token, course_id, data.model_dump(exclude_unset=True))

    @app.get('/v1/course-fee-proposals')
    def course_fee_proposals(token: Token):
        return store.course_fee_proposals(token)

    @app.post('/v1/admin/courses/{course_id}/teaching-fee-proposal', status_code=201)
    def submit_course_fee_proposal(course_id: str, data: CourseTeachingFeeInput, token: Token):
        return store.submit_course_fee_proposal(token, course_id, data.model_dump(exclude_unset=True))

    @app.put('/v1/course-fee-proposals/{proposal_id}')
    def decide_course_fee_proposal(proposal_id: str, data: FeeProposalDecisionInput, token: Token):
        return store.decide_course_fee_proposal(token, proposal_id, data.model_dump())

    @app.get('/v1/admin/classes')
    def admin_classes(token: Token):
        return store.admin_classes(token)

    @app.post('/v1/admin/classes/preview')
    def preview_class_schedule(data: CampusClassCreateInput, token: Token):
        return store.preview_class_schedule(token, data.model_dump(exclude_none=True))

    @app.post('/v1/admin/classes', status_code=201)
    def admin_create_class(data: CampusClassCreateInput, response: Response, token: Token):
        result = store.admin_create_class(token, data.model_dump(exclude_none=True))
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/admin/classes/{class_id}')
    def admin_update_class(class_id: str, data: ClassUpdateInput, token: Token):
        return store.admin_update_class(token, class_id, data.model_dump(exclude_unset=True))

    @app.post('/v1/admin/classes/{class_id}/handover/preview')
    def preview_class_handover(class_id: str, data: HandoverPreview, token: Token):
        return store.class_handover(token, class_id, data.model_dump(), 'preview')

    @app.put('/v1/admin/classes/{class_id}/handover')
    def submit_class_handover(class_id: str, data: HandoverSubmit, token: Token):
        return store.class_handover(token, class_id, data.model_dump(), 'submit')

    @app.post('/v1/admin/classes/{class_id}/handover/cancel')
    def cancel_class_handover(class_id: str, data: HandoverCancel, token: Token):
        return store.class_handover(token, class_id, data.model_dump(), 'cancel')

    @app.put('/v1/admin/lessons/{lesson_id}/substitute-fee')
    def set_substitute_fee(lesson_id: str, data: SubstituteFeeInput, token: Token):
        return store.set_substitute_fee(token, lesson_id, data.model_dump())

    @app.put('/v1/admin/classes/{class_id}/teacher')
    def admin_set_class_teacher(class_id: str, data: ClassTeacherInput, token: Token):
        return store.admin_set_class_teacher(token, class_id, data.model_dump())

    @app.get('/v1/admin/teachers')
    def admin_teachers(token: Token, campus_id: str | None = None):
        return store.admin_teachers(token, campus_id)

    @app.get('/v1/admin/accounts')
    def admin_accounts(token: Token):
        return store.admin_accounts(token)

    @app.get('/v1/admin/campuses')
    def admin_campuses(token: Token):
        return store.admin_campuses(token)

    @app.post('/v1/admin/campuses', status_code=201)
    def admin_create_campus(data: CampusInput, token: Token):
        return store.admin_create_campus(token, data.name)

    @app.put('/v1/admin/accounts/{user_id}/campus')
    def admin_set_teacher_campus(user_id: str, data: TeacherCampusInput, token: Token):
        return store.admin_set_teacher_campus(token, user_id, data.campus_id)

    @app.post('/v1/admin/accounts', status_code=201)
    def admin_create_account(data: AccountCreateInput, response: Response, token: Token):
        result = store.admin_create_account(token, data.model_dump(exclude_none=True))
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/admin/accounts/{user_id}/handoff')
    def account_handoff(user_id: str, token: Token):
        return store.account_handoff(token, user_id)

    @app.put('/v1/admin/accounts/{user_id}/status')
    def admin_set_account_status(user_id: str, data: AccountStatusInput, token: Token):
        return store.admin_set_account_status(token, user_id, data.model_dump())

    @app.put('/v1/admin/accounts/{user_id}/profile')
    def admin_update_account_profile(user_id: str, data: AccountProfileInput, token: Token):
        return store.admin_update_account_profile(token, user_id, data.model_dump())

    @app.put('/v1/admin/accounts/{user_id}/password')
    def admin_reset_account_password(user_id: str, data: AccountPasswordInput, token: Token):
        return store.admin_reset_account_password(token, user_id, data.model_dump())

    @app.get('/v1/admin/schedule-templates')
    def admin_schedule_templates(token: Token):
        return store.admin_schedule_templates(token)

    @app.post('/v1/admin/schedule-templates', status_code=201)
    def admin_create_schedule_template(data: ScheduleTemplateCreateInput, response: Response, token: Token):
        result = store.admin_create_schedule_template(token, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/admin/schedule-templates/{schedule_id}')
    def admin_update_schedule_template(schedule_id: str, data: ScheduleTemplateUpdateInput, token: Token):
        return store.admin_update_schedule_template(token, schedule_id, data.model_dump())

    @app.post('/v1/admin/schedule-templates/{schedule_id}/delete')
    def admin_delete_schedule_template(schedule_id: str, data: ScheduleTemplateDeleteInput, token: Token):
        return store.admin_delete_schedule_template(token, schedule_id, data.model_dump())

    @app.get('/v1/admin/lessons')
    def admin_lessons(token: Token, date: str | None = None):
        return store.admin_lessons(token, date)

    @app.post('/v1/admin/lessons', status_code=201)
    def admin_create_lesson(data: LessonCreateInput, response: Response, token: Token):
        result = store.admin_create_lesson(token, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/admin/lessons/{lesson_id}')
    def admin_lesson(lesson_id: str, token: Token):
        return store.admin_lesson(token, lesson_id)

    @app.put('/v1/admin/lessons/{lesson_id}/substitute')
    def admin_substitute_lesson(lesson_id: str, data: LessonSubstituteInput, token: Token):
        return store.admin_substitute_lesson(token, lesson_id, data.model_dump())

    @app.get('/v1/teacher/students')
    def teacher_students(token: Token):
        return store.teacher_students(token)

    @app.post('/v1/teacher/students', status_code=201)
    def teacher_create_student(data: TeacherStudentCreateInput, response: Response, token: Token):
        result = store.teacher_create_student(token, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/teacher/students/{student_id}/balance')
    def teacher_adjust_student_balance(student_id: str, data: TeacherStudentBalanceInput, token: Token):
        return store.teacher_adjust_student_balance(token, student_id, data.model_dump())

    @app.put('/v1/teacher/students/{student_id}/face-profile', status_code=201)
    def teacher_roster_face_profile(student_id: str, data: TeacherRosterFaceProfileInput, response: Response,
                                    token: Token):
        require_web_face()
        result = store.teacher_roster_face_profile(token, student_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/teacher/students/{student_id}/class-options')
    def teacher_student_options(student_id: str, class_id: str, token: Token):
        return store.teacher_student_options(token, student_id, class_id)

    @app.get('/v1/teacher/class-requests')
    def teacher_class_requests(token: Token):
        return store.student_class_requests(token, staff=False)

    @app.post('/v1/teacher/attendance-fixes')
    def create_attendance_fix(token: Token,data: AttendanceFixInput):
        return store.request_attendance_fix(token,data.model_dump())

    @app.get('/v1/teacher/attendance-fixes')
    def my_attendance_fixes(token: Token):
        return store.attendance_fixes(token,staff=False)

    @app.get('/v1/performance/attendance-fixes')
    def settled_attendance_fixes(token: Token):
        return store.attendance_fixes(token,staff=True,differences=True)

    @app.get('/v1/admin/attendance-fixes')
    def campus_attendance_fixes(token: Token):
        return store.attendance_fixes(token,staff=True)

    @app.put('/v1/admin/attendance-fixes/{request_id}')
    def decide_attendance_fix(request_id: str,token: Token,data: StaffRequestDecision):
        return store.decide_attendance_fix(token,request_id,data.model_dump())

    @app.post('/v1/teacher/class-requests', status_code=201)
    def request_student_class_change(data: StudentClassRequestInput, token: Token):
        return store.request_student_class_change(token, data.model_dump())

    @app.get('/v1/admin/class-requests')
    def admin_class_requests(token: Token):
        return store.student_class_requests(token, staff=True)

    @app.put('/v1/admin/class-requests/{request_id}')
    def decide_student_class_request(request_id: str, data: StaffRequestDecision, token: Token):
        return store.decide_student_class_request(token, request_id, data.model_dump())

    @app.get('/v1/teacher/long-absence-requests')
    def teacher_long_absence_requests(token: Token):
        return store.student_long_absences(token, staff=False)

    @app.post('/v1/teacher/long-absence-requests', status_code=201)
    def request_student_long_absence(data: StudentLongAbsenceInput, token: Token):
        return store.request_student_long_absence(token, data.model_dump())

    @app.get('/v1/admin/long-absences')
    def admin_long_absences(token: Token):
        return store.student_long_absences(token, staff=True)

    @app.get('/v1/teacher/long-absence-impact')
    def teacher_absence_impact(token: Token, student_id: str, class_id: str):
        return store.long_absence_impact(token,student_id=student_id,class_id=class_id)

    @app.get('/v1/admin/long-absences/{request_id}/impact')
    def admin_absence_impact(token: Token, request_id: str):
        return store.long_absence_impact(token,request_id=request_id)

    @app.put('/v1/admin/long-absences/{request_id}')
    def decide_student_long_absence(request_id: str, data: AbsenceDecision, token: Token):
        return store.decide_student_long_absence(token, request_id, data.model_dump())

    @app.get('/v1/admin/long-absences/{request_id}/restore-options')
    def long_absence_restore_options(request_id: str, token: Token):
        return store.student_long_absence_restore_options(token, request_id)

    @app.get('/v1/admin/long-absences/{request_id}/restore-preview')
    def restore_preview(request_id: str, class_id: str, first_day: str, token: Token):
        return store.restore_preview(token, request_id, class_id, first_day)

    @app.post('/v1/admin/long-absences/{request_id}/restore')
    def restore_student_long_absence(request_id: str, data: StudentLongAbsenceRestoreInput, token: Token):
        return store.restore_student_long_absence(token, request_id, data.model_dump())

    @app.get('/v1/admin/lessons/{lesson_id}/cross-campus-teachers')
    def cross_campus_teacher_options(lesson_id: str, token: Token):
        return store.cross_campus_teacher_options(token, lesson_id)

    @app.post('/v1/admin/lessons/{lesson_id}/cross-campus-requests', status_code=201)
    def request_cross_campus_lesson(lesson_id: str, data: CrossCampusLessonInput, token: Token):
        return store.request_cross_campus_lesson(token, lesson_id, data.model_dump())

    @app.get('/v1/admin/cross-campus-requests')
    def cross_campus_lesson_requests(token: Token):
        return store.cross_campus_lesson_requests(token)

    @app.put('/v1/admin/cross-campus-requests/{request_id}')
    def decide_cross_campus_lesson(request_id: str, data: StaffRequestDecision, token: Token):
        return store.decide_cross_campus_lesson(token, request_id, data.model_dump())

    @app.get('/v1/staff/performance')
    def staff_performance(token: Token, period: Literal['week', 'month'], date: str | None = None):
        return store.staff_performance(token, period, date)

    @app.get('/v1/admin/teacher-account-requests')
    def teacher_account_requests(token: Token):
        return store.teacher_account_requests(token)

    @app.post('/v1/admin/teacher-account-requests', status_code=201)
    def request_teacher_account(data: TeacherAccountRequestInput, token: Token):
        return store.request_teacher_account(token, data.model_dump())

    @app.put('/v1/admin/teacher-account-requests/{request_id}')
    def decide_teacher_account_request(request_id: str, data: TeacherAccountRequestDecision, token: Token):
        return store.decide_teacher_account_request(token, request_id, data.model_dump())

    @app.post('/v1/payroll/{month}/question')
    def payroll_question(token: Token, month: str, data: PayrollQuestion):
        return store.payroll_question(token, month, data.text, data.teacher_id)

    @app.get('/v1/payroll/preview')
    def payroll_preview(token: Token, month: str):
        return store.payroll_preview(token, month)

    @app.post('/v1/payroll', status_code=201)
    def publish_payroll(data: PayrollPublishInput, token: Token):
        return store.publish_payroll(token, data.model_dump())

    @app.get('/v1/payroll')
    def payroll_statements(token: Token, month: str | None = None):
        return store.payroll_statements(token, month)

    @app.get('/v1/workbench')
    def workbench_overview(token: Token, date: str):
        return store.workbench_overview(token, date)

    @app.get('/v1/workbench/forms')
    def workbench_form(token: Token, date: str, kind: str = '', id: str | None = None):
        return store.workbench_form(token, kind, date, id)

    @app.get('/v1/workbench/kpi')
    def workbench_kpi(token: Token, month: str | None = None):
        return store.workbench_kpi(token, month)

    @app.get('/v1/workbench/kpi-template')
    def workbench_kpi_template(token: Token):
        store.workbench_kpi_template(token)
        return FileResponse(assets / 'kpi-template.xlsx', media_type=XLSX_TYPE, filename='KPI-导入模板.xlsx')

    @app.put('/v1/workbench/kpi-import')
    def import_workbench_kpi(token: Token, month: str, content: Annotated[bytes, Body(media_type=XLSX_TYPE)]):
        return store.import_workbench_kpi(token, month, content)

    @app.put('/v1/workbench/kpi-campus-image')
    def stage_workbench_kpi_campus_image(token: Token, draft: str,
                                        campus: Annotated[str, Query(min_length=1, max_length=80)],
                                        image: Annotated[bytes, Body(media_type='image/jpeg')]):
        return store.stage_workbench_kpi_campus_image(token, draft, campus, image)

    @app.put('/v1/workbench/kpi-publish')
    def publish_workbench_kpi(token: Token, draft: str, image: Annotated[bytes, Body(media_type='image/jpeg')],
                              x_kpi_reason: Annotated[str,Header(max_length=2400)]=''):
        return store.publish_workbench_kpi(token,draft,image,unquote(x_kpi_reason))

    @app.get('/v1/workbench/kpi-image')
    def workbench_kpi_image(token: Token, month: str, revision: int):
        return Response(content=store.workbench_kpi_image(token, month, revision), media_type='image/jpeg')

    @app.put('/v1/workbench/forms')
    def save_workbench_form(data: WorkbenchFormInput, token: Token):
        return store.save_workbench_form(token, data.model_dump())

    @app.put('/v1/workbench/feedback-upload')
    def stage_workbench_picture(data: WorkbenchPictureUploadInput, token: Token):
        return store.stage_workbench_picture(token, data.model_dump())

    @app.put('/v1/workbench/forms/{submission_id}/decision')
    def decide_workbench_form(submission_id: str, data: WorkbenchDecisionInput, token: Token):
        return store.decide_workbench_form(token, submission_id, data.model_dump())

    @app.get('/v1/workbench/forms/{submission_id}/pictures/{picture_id}')
    def workbench_picture(submission_id: str, picture_id: str, token: Token):
        picture = store.workbench_picture(token, submission_id, picture_id)
        return Response(content=picture['content'], media_type=picture['media_type'])

    @app.get('/v1/workbench/config')
    def workbench_config(token: Token, month: str):
        return store.workbench_config(token, month)

    @app.put('/v1/workbench/config')
    def save_workbench_config(data: WorkbenchConfigInput, token: Token, month: str):
        return store.workbench_config(token, month, data.model_dump())

    @app.get('/v1/workbench/campus-lead')
    def workbench_campus_lead(token: Token):
        return store.workbench_campus_lead(token)

    @app.put('/v1/workbench/campus-lead')
    def save_workbench_campus_lead(data: WorkbenchCampusLeadInput, token: Token):
        return store.workbench_campus_lead(token, data.model_dump())

    @app.get('/v1/workbench/weekly-plan-leads')
    def workbench_weekly_plan_leads(token: Token):
        return store.workbench_weekly_plan_leads(token)

    @app.put('/v1/workbench/weekly-plan-leads/{campus_id}')
    def save_workbench_weekly_plan_lead(campus_id: str, data: WorkbenchCampusLeadInput, token: Token):
        return store.workbench_weekly_plan_leads(token, campus=campus_id, data=data.model_dump())

    @app.put('/v1/owner/reward-rules/{campus_id}/backup')
    def set_reward_backup(campus_id: str, data: RewardBackupInput, token: Token):
        return store.set_reward_backup(token,campus_id,data.user_id)

    @app.get('/v1/owner/reward-rules')
    def reward_rules(token: Token):
        return store.reward_rules(token)

    @app.post('/v1/owner/reward-rules')
    def add_reward_rule(data: CampusRewardRule, token: Token):
        return store.reward_rules(token, data.model_dump())

    @app.put('/v1/workbench/enrollment/{enrollment_id}/payment')
    def enrollment_payment(enrollment_id: str, data: EnrollmentPayment, token: Token):
        return store.fill_enrollment_payment(token, enrollment_id, data.model_dump())

    @app.post('/v1/workbench/enrollment/{enrollment_id}/payment/check')
    def enrollment_payment_check(enrollment_id: str, data: EnrollmentPayment, token: Token):
        return store.fill_enrollment_payment(token, enrollment_id, data.model_dump(), check_only=True)

    @app.get('/v1/workbench/enrollment')
    def workbench_enrollment(token: Token, date: str, monthly: bool = False, summary_only: bool = False):
        return store.workbench_enrollment(token, date, monthly, summary_only)

    @app.get('/v1/workbench/registration-rates')
    def registration_rates(token: Token, campus_id: str | None = None):
        return store.registration_rates(token, campus_id)

    @app.get('/v1/workbench/registration-options')
    def reviewer_registration_options(token: Token, kind: Literal['enrollment', 'renewal'], campus_id: str | None = None):
        return store.reviewer_registration_options(token, kind, campus_id)

    @app.put('/v1/workbench/enrollment/{enrollment_id}/bonus')
    def decide_enrollment_bonus(enrollment_id: str, data: WorkbenchBonusInput, token: Token):
        return store.decide_enrollment_bonus(token, enrollment_id, data.model_dump())

    @app.put('/v1/workbench/rewards/{kind}/{receipt_id}/adjustment')
    def adjust_reward(kind: Literal['enrollment','renewal'], receipt_id: str, data: RewardAdjustmentInput, token: Token):
        return store.adjust_reward(token, kind, receipt_id, data.model_dump())

    @app.put('/v1/workbench/renewals/{renewal_id}')
    def supplement_workbench_renewal(renewal_id: str, data: WorkbenchRenewalInput, token: Token):
        return store.supplement_workbench_renewal(token, renewal_id, data.model_dump())

    @app.get('/v1/admin/teaching-fees')
    def admin_teaching_fees(token: Token, period: Literal['week', 'month'], date: str | None = None):
        return store.teaching_fees(token, period, date, administrator=True)

    @app.get('/v1/owner/staff-access')
    def owner_staff_access(token: Token):
        return store.staff_access(token)

    @app.get('/v1/admin/staff-access')
    def admin_staff_access(token: Token):
        return store.staff_access(token)

    @app.put('/v1/admin/staff-access')
    def admin_set_staff_access(data: StaffAccessInput, token: Token):
        return store.set_staff_access(token, data.model_dump())

    @app.get('/v1/owner/access-audit')
    def owner_access_audit(token: Token):
        return store.owner_access_audit(token)

    @app.put('/v1/owner/staff-access')
    def owner_set_staff_access(data: StaffAccessInput, token: Token):
        return store.set_staff_access(token, data.model_dump())

    @app.put('/v1/owner/classes/{class_id}/campus')
    def owner_assign_class_campus(class_id: str, data: ClassCampusInput, token: Token):
        return store.assign_class_campus(token, class_id, data.model_dump())

    @app.get('/v1/fee-reviews')
    def fee_reviews(token: Token, include_snapshots: bool = True):
        return store.fee_reviews(token, include_snapshots=include_snapshots)

    @app.get('/v1/fee-reviews/preview')
    def preview_fee_review(token: Token, campus_id: str, period: Literal['week', 'month'], date: str):
        return store.preview_fee_review(token, campus_id, period, date)

    @app.get('/v1/fee-reviews/{review_id}')
    def fee_review_detail(review_id: str, token: Token):
        return store.fee_review_detail(token, review_id)

    @app.post('/v1/fee-reviews', status_code=201)
    def submit_fee_review(data: FeeReviewSubmitInput, token: Token):
        return store.submit_fee_review(token, data.model_dump())

    @app.put('/v1/fee-reviews/{review_id}')
    def decide_fee_review(review_id: str, data: FeeReviewDecisionInput, token: Token):
        return store.decide_fee_review(token, review_id, data.model_dump())

    @app.get('/v1/teacher/teaching-fees')
    def teacher_teaching_fees(token: Token, period: Literal['week', 'month'], date: str | None = None):
        return store.teaching_fees(token, period, date)

    @app.post('/v1/admin/lessons/{lesson_id}/leave', status_code=201)
    def admin_cancelled_leave(lesson_id: str, data: AttendanceCorrectionInput, response: Response, token: Token):
        result = store.admin_cancelled_correction(token, lesson_id, 'leave', data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/admin/lessons/{lesson_id}')
    def admin_reschedule_lesson(lesson_id: str, data: LessonRescheduleInput, token: Token):
        return store.admin_reschedule_lesson(token, lesson_id, data.model_dump())

    @app.post('/v1/admin/lessons/{lesson_id}/cancel')
    def admin_cancel_lesson(lesson_id: str, data: LessonCancelInput, token: Token):
        return store.admin_cancel_lesson(token, lesson_id, data.model_dump())

    @app.get('/v1/admin/reports/weekly')
    def admin_weekly_report(token: Token, week_start: str | None = None):
        return store.admin_weekly_report(token, week_start)

    @app.get('/v1/admin/reports/monthly')
    def admin_monthly_report(token: Token, month: str | None = None, compact: bool = False):
        return store.admin_monthly_report(token, month, compact=compact)

    @app.post('/v1/admin/reports/monthly/details')
    def admin_monthly_details(token: Token, data: MonthlyDetailInput):
        return store.admin_monthly_details(token, **data.model_dump())

    @app.get('/v1/admin/report-runs')
    def admin_report_runs(token: Token, kind: str, period_start: str):
        return store.admin_report_runs(token, kind, period_start)

    @app.post('/v1/admin/report-runs', status_code=201)
    def admin_generate_report(data: ReportGenerateInput, response: Response, token: Token):
        result = store.admin_generate_report(token, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/admin/report-runs/{run_id}')
    def admin_report_run(run_id: str, token: Token):
        return store.admin_report_run(token, run_id)

    @app.post('/v1/admin/report-runs/{run_id}/retry', status_code=201)
    def admin_retry_report(run_id: str, data: ReportRetryInput, response: Response, token: Token):
        result = store.admin_retry_report(token, run_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/admin/devices')
    def admin_devices(token: Token):
        return store.admin_devices(token)

    @app.post('/v1/admin/devices', status_code=201)
    def admin_create_device(data: DeviceEnrollmentInput, response: Response, token: Token):
        result = store.admin_create_device(token, data.model_dump(exclude_none=True))
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.post('/v1/admin/devices/{device_id}/activation')
    def admin_reissue_device(device_id: str, data: DeviceCommandInput, token: Token):
        return store.admin_reissue_device(token, device_id, data.model_dump())

    @app.post('/v1/admin/devices/{device_id}/disable')
    def admin_disable_device(device_id: str, data: DeviceCommandInput, token: Token):
        return store.admin_disable_device(token, device_id, data.model_dump())

    @app.post('/v1/tablet/activate')
    def tablet_activate(data: TabletActivationInput):
        return store.activate_tablet(data.activation_code, expected_org_id=data.expected_org_id,
                                     expected_device_id=data.expected_device_id)

    @app.get('/v1/tablet/bootstrap')
    def tablet_bootstrap(token: Token):
        return store.tablet_bootstrap(token)

    @app.get('/v1/tablet/face-profiles')
    def tablet_face_profiles(token: Token):
        return store.tablet_face_profiles(token)

    @app.post('/v1/tablet/checkins', status_code=201)
    def tablet_checkin(data: TabletCheckinInput, response: Response, token: Token):
        result = store.tablet_checkin(token, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.post('/v1/tablet/checkins/resolve')
    def tablet_resolve_checkin(data: TabletCheckinInput, token: Token):
        return store.tablet_resolve_checkin(token, data.model_dump())

    @app.get('/v1/teacher/lessons')
    def teacher_lessons(token: Token, date: str | None = None):
        return store.teacher_lessons(token, date)

    @app.get('/v1/teacher/lessons/{lesson_id}')
    def teacher_lesson(lesson_id: str, token: Token):
        return store.teacher_lesson(token, lesson_id)

    @app.get('/v1/teacher/lessons/{lesson_id}/students/{student_id}/temporary-transfer-options')
    def teacher_temporary_transfer_options(lesson_id: str, student_id: str, date: str, token: Token):
        return store.teacher_temporary_transfer_options(token, lesson_id, student_id, date)

    @app.post('/v1/teacher/lessons/{lesson_id}/students/{student_id}/temporary-transfer', status_code=201)
    def teacher_temporary_transfer(lesson_id: str, student_id: str, data: TemporaryTransferInput,
                                   response: Response, token: Token):
        result = store.teacher_temporary_transfer(token, lesson_id, student_id, data.model_dump(exclude_none=True))
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.post('/v1/teacher/lessons/{lesson_id}/students/{student_id}/temporary-transfer/undo')
    def teacher_undo_temporary_transfer(lesson_id: str, student_id: str, data: TemporaryTransferUndoInput,
                                        token: Token):
        return store.teacher_undo_temporary_transfer(token, lesson_id, student_id, data.model_dump(exclude_none=True))

    @app.put('/v1/teacher/lessons/{lesson_id}/face-profile', status_code=201)
    def teacher_face_profile(lesson_id: str, data: TeacherFaceProfileInput, response: Response, token: Token):
        require_web_face()
        result = store.teacher_face_profile(token, lesson_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/students/{student_id}/avatar')
    def student_face_avatar(student_id: str, token: Token, lesson_id: str | None = None, class_id: str | None = None):
        portrait = store.student_face_avatar(token, student_id, lesson_id=lesson_id, class_id=class_id)
        return Response(portrait, media_type='image/png')

    @app.post('/v1/teacher/lessons/{lesson_id}/face-checkin', status_code=201)
    def teacher_face_checkin(lesson_id: str, data: FaceCheckinInput, response: Response, token: Token):
        require_web_face()
        result = store.teacher_face_checkin(token, lesson_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.post('/v1/teacher/lessons/{lesson_id}/leave', status_code=201)
    def teacher_leave(lesson_id: str, data: AttendanceCorrectionInput, response: Response, token: Token):
        result = store.teacher_correction(token, lesson_id, 'leave', data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.get('/v1/teacher/reports/weekly')
    def teacher_weekly_report(token: Token, week_start: str | None = None):
        return store.teacher_weekly_report(token, week_start)

    @app.put('/v1/owner/students/{student_id}/balance')
    def owner_balance(student_id: str, data: BalanceAdjustmentInput, token: Token):
        return store.owner_adjust_balance(token, student_id, data.model_dump())

    @app.get('/v1/balance-adjustment-requests')
    def balance_requests(token: Token):
        return store.balance_requests(token)

    @app.post('/v1/admin/students/{student_id}/balance-request', status_code=201)
    def balance_request(student_id: str, data: BalanceAdjustmentInput, response: Response, token: Token):
        result = store.submit_balance_request(token, student_id, data.model_dump())
        if result['duplicate']:
            response.status_code = 200
        return result

    @app.put('/v1/owner/balance-adjustment-requests/{request_id}')
    def balance_decision(request_id: str, data: BalanceDecisionInput, token: Token):
        return store.decide_balance_request(token, request_id, data.model_dump())

    return app
