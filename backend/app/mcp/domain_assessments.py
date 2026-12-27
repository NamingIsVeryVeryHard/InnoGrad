"""Annual review, assessment results, scholarships and appeals."""

from collections.abc import Callable
from typing import cast
from urllib.parse import quote

from pydantic import Field
from sqlalchemy.orm import Session

from ..assessments import api, appeals, batch
from ..db import User
from ..submissions import api as submissions
from ..submissions import commands
from .contracts import STAFF, STUDENT, Context, Empty, Tool, tool
from .domain_common import (
    PARTICIPANTS,
    TEACHER,
    LockVersion,
    Page,
    SubmissionId,
    TaskId,
    body_without,
    paged_report,
    submission_request,
)
from .requests import command_request

_supplement = cast(
    Callable[[Session, User, str, submissions.Supplement], object],
    commands.supplement_annual,
)
_appeal = cast(
    Callable[[Session, User, str, submissions.Appeal], object], commands.appeal_annual
)
_decide = cast(
    Callable[[Session, User, str, submissions.AnnualDecision], object],
    commands.decide_annual,
)
_schema = cast(Callable[[User], object], api.schema)
_assessment = cast(Callable[[str, User, Session], object], api.assessment)


class AnnualSupplement(submissions.Supplement, SubmissionId):
    expected_lock_version: LockVersion


class AnnualAppeal(submissions.Appeal, SubmissionId):
    expected_lock_version: LockVersion


class AnnualDecision(submissions.AnnualDecision, SubmissionId):
    expected_lock_version: LockVersion


class AssessmentCorrection(batch.CorrectInput, SubmissionId):
    expected_lock_version: LockVersion


class AssessmentConfirmation(batch.ConfirmInput, SubmissionId):
    expected_lock_version: LockVersion


class BatchItem(batch.BatchConfirmItem):
    expected_lock_version: LockVersion


class BatchConfirmation(TaskId):
    items: list[BatchItem] = Field(min_length=1, max_length=200)
    note: str = Field(min_length=1, max_length=5000)


class ReviewDeadline(batch.ReviewDeadlineInput, TaskId):
    pass


class TaskResults(TaskId, Page):
    pass


class Publication(TaskId):
    publication_snapshot: str = Field(
        min_length=1, description="list_assessment_results 返回的待发布批次快照。"
    )
    publish_note: str = Field(default="", max_length=5000)


class AppealList(SubmissionId, Page):
    pass


class Appeal(appeals.AppealInput, SubmissionId):
    expected_lock_version: LockVersion


class AppealResolution(appeals.ResolveAppealInput, SubmissionId):
    expected_lock_version: LockVersion


def supplement_annual_review(ctx: Context, args: AnnualSupplement) -> object:
    body = body_without(submissions.Supplement, args, "submission_id")
    return _supplement(ctx.session, ctx.user, args.submission_id, body)


def appeal_annual_review(ctx: Context, args: AnnualAppeal) -> object:
    body = body_without(submissions.Appeal, args, "submission_id")
    return _appeal(ctx.session, ctx.user, args.submission_id, body)


def decide_annual_review(ctx: Context, args: AnnualDecision) -> object:
    body = body_without(submissions.AnnualDecision, args, "submission_id")
    return _decide(ctx.session, ctx.user, args.submission_id, body)


def get_assessment_schema(ctx: Context, _: Empty) -> object:
    return _schema(ctx.user)


def get_assessment(ctx: Context, args: SubmissionId) -> object:
    return _assessment(args.submission_id, ctx.user, ctx.session)


def correct_assessment(ctx: Context, args: AssessmentCorrection) -> object:
    request = submission_request(ctx, args.submission_id, "assessment/correct")
    body = body_without(batch.CorrectInput, args, "submission_id")
    return api.correct(args.submission_id, body, request, ctx.user, ctx.session)


def confirm_assessment(ctx: Context, args: AssessmentConfirmation) -> object:
    body = body_without(batch.ConfirmInput, args, "submission_id")
    return commands.confirm_assessment(ctx.session, ctx.user, args.submission_id, body)


def confirm_assessment_batch(ctx: Context, args: BatchConfirmation) -> object:
    path = f"/api/v1/assessment-tasks/{quote(args.task_id, safe='')}/confirm-batch"
    request = command_request(ctx, "POST", path)
    body = body_without(batch.BatchConfirmInput, args, "task_id")
    return api.confirm_task_batch(args.task_id, body, request, ctx.user, ctx.session)


def set_review_deadline(ctx: Context, args: ReviewDeadline) -> object:
    path = f"/api/v1/assessment-tasks/{quote(args.task_id, safe='')}"
    request = command_request(ctx, "PATCH", path)
    body = body_without(batch.ReviewDeadlineInput, args, "task_id")
    return api.update_review_deadline(
        args.task_id, body, request, ctx.user, ctx.session
    )


def list_assessment_results(ctx: Context, args: TaskResults) -> object:
    report, _ = api.task_rows(args.task_id, ctx.user, ctx.session)
    return paged_report(report, "rows", args)


def publish_assessment_results(ctx: Context, args: Publication) -> object:
    path = f"/api/v1/assessment-tasks/{quote(args.task_id, safe='')}/publish"
    request = command_request(ctx, "POST", path)
    body = body_without(batch.PublishInput, args, "task_id")
    return api.publish(args.task_id, body, request, ctx.user, ctx.session)


def list_appeals(ctx: Context, args: AppealList) -> object:
    view = appeals.get_appeals(args.submission_id, ctx.user, ctx.session)
    return paged_report(dict(view), "appeals", args)


def create_appeal(ctx: Context, args: Appeal) -> object:
    request = submission_request(ctx, args.submission_id, "assessment/appeal")
    body = body_without(appeals.AppealInput, args, "submission_id")
    return appeals.create_appeal(
        args.submission_id, body, request, ctx.user, ctx.session
    )


def resolve_appeal(ctx: Context, args: AppealResolution) -> object:
    request = submission_request(ctx, args.submission_id, "assessment/appeal/resolve")
    body = body_without(appeals.ResolveAppealInput, args, "submission_id")
    return appeals.resolve_appeal(
        args.submission_id, body, request, ctx.user, ctx.session
    )


TOOLS: tuple[Tool, ...] = (
    tool(
        "supplement_annual_review",
        "提交本人年度报告指定疑点的补证说明和已有附件定位，触发复审。",
        STUDENT,
        AnnualSupplement,
        supplement_annual_review,
        confirm=True,
    ),
    tool(
        "appeal_annual_review",
        "对本人年度报告当前版本的疑点提出争议。",
        STUDENT,
        AnnualAppeal,
        appeal_annual_review,
        confirm=True,
    ),
    tool(
        "decide_annual_review",
        "对本人有权裁定的年度报告争议项作出通过或退回决定。",
        STAFF,
        AnnualDecision,
        decide_annual_review,
        confirm=True,
    ),
    tool(
        "get_assessment_schema",
        "查看奖学金评分项、中期考核维度和评价模板权重。",
        PARTICIPANTS,
        Empty,
        get_assessment_schema,
    ),
    tool(
        "get_assessment",
        "查看单份奖学金或中期考核的规则、评分建议、复核历史和可执行操作。",
        PARTICIPANTS,
        SubmissionId,
        get_assessment,
    ),
    tool(
        "correct_assessment",
        "在核对期内将本人指定版本的考核申报转回工作稿。",
        STUDENT,
        AssessmentCorrection,
        correct_assessment,
        confirm=True,
    ),
    tool(
        "confirm_assessment",
        "指定复核教师分项评分，核定或退回当前版本。",
        TEACHER,
        AssessmentConfirmation,
        confirm_assessment,
        confirm=True,
    ),
    tool(
        "confirm_assessment_batch",
        "指定复核教师按版本和评分建议 ID 批量核定本任务。",
        TEACHER,
        BatchConfirmation,
        confirm_assessment_batch,
        confirm=True,
    ),
    tool(
        "set_review_deadline",
        "由全批次授权的任务创建人或复核教师调整核对截止时间。",
        STAFF,
        ReviewDeadline,
        set_review_deadline,
        confirm=True,
    ),
    tool(
        "list_assessment_results",
        "按任务分页查看权限范围内的成绩 rows、发布条件和整个批次的 publication_snapshot。",
        PARTICIPANTS,
        TaskResults,
        list_assessment_results,
    ),
    tool(
        "publish_assessment_results",
        "指定复核教师确认发布已核对的整个批次，快照变化时须重新核对。",
        TEACHER,
        Publication,
        publish_assessment_results,
        confirm=True,
    ),
    tool(
        "list_appeals",
        "查看指定申报的成绩申诉记录和处理权限。",
        PARTICIPANTS,
        AppealList,
        list_appeals,
    ),
    tool(
        "create_appeal",
        "本人就已核定的奖学金或中期考核成绩发起申诉。",
        STUDENT,
        Appeal,
        create_appeal,
        confirm=True,
    ),
    tool(
        "resolve_appeal",
        "指定复核教师处理成绩申诉，可提交复核后的分项评分。",
        TEACHER,
        AppealResolution,
        resolve_appeal,
        confirm=True,
    ),
)
