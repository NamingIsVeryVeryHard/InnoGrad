"""Batch assessment confirmation and triage projection helpers."""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, Literal, cast

from pydantic import Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import access, db
from ..access import Input
from ..db import Archive, Correction, Submission, Task, Version
from ..submissions import commands, queries
from . import rules as assessment_rules
from .annual import DIMENSIONS
from .archive_verify import archive_review_reasons
from .rules import ASSESSMENT_KINDS, SCORE_FIELDS

_TargetStatus = Literal["达标", "部分达标", "未达标", "待核验", "未体现", "信息不足"]
_VALID_TARGET_STATUSES: frozenset[str] = frozenset(
    {"达标", "部分达标", "未达标", "待核验", "未体现", "信息不足"}
)

_audit = cast(Callable[[Any, Any, str, str], None], access.audit)
_assessment_job_status = cast(
    Callable[[Any], str | None], queries.assessment_job_status
)


class DimensionInput(Input):
    name: str
    information: float = Field(ge=0, le=40, allow_inf_nan=False)
    target: float = Field(ge=0, le=60, allow_inf_nan=False)
    target_status: _TargetStatus = "待核验"
    basis: str = Field(min_length=1, max_length=2000)
    suggestion: str = Field(default="", max_length=2000)


class ConfirmInput(Input):
    version_id: str
    expected_lock_version: int = Field(ge=0)
    outcome: Literal["approved", "returned"]
    scores: dict[str, float] = Field(default_factory=dict)
    dimensions: list[DimensionInput] = Field(default_factory=list, max_length=8)
    note: str = Field(min_length=1, max_length=5000)


class CorrectInput(Input):
    version_id: str = Field(min_length=1, max_length=64)
    expected_lock_version: int = Field(ge=0)


class ReviewDeadlineInput(Input):
    review_deadline: datetime = Field(
        description="核对截止时间，须包含时区，晚于当前时间且不早于提交截止时间"
    )


def validated_review_deadline(review_deadline: datetime, deadline: datetime) -> str:
    if review_deadline.tzinfo is None:
        access.error(422, "核对截止时间必须包含时区")
    if review_deadline <= datetime.now(UTC):
        access.error(422, "核对截止时间必须晚于当前时间")
    if review_deadline < deadline:
        access.error(422, "核对截止时间不能早于提交截止时间")
    return review_deadline.astimezone(UTC).isoformat()


class PublishInput(Input):
    publish_note: str = Field(default="", max_length=5000)
    publication_snapshot: str | None = Field(
        default=None, description="教师核对时 /results 返回的批次快照"
    )


class BatchConfirmItem(Input):
    submission_id: str = Field(min_length=1, max_length=64)
    version_id: str = Field(min_length=1, max_length=64)
    expected_lock_version: int = Field(ge=0)
    suggestion_id: str = Field(min_length=1, max_length=64)


class BatchConfirmInput(Input):
    items: list[BatchConfirmItem] = Field(min_length=1, max_length=200)
    note: str = Field(min_length=1, max_length=5000)


def _as_dict(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {}
    raw = cast(dict[object, Any], value)
    return {k: v for k, v in raw.items() if isinstance(k, str)}


def _is_finite_number(value: object) -> bool:
    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )


def _to_finite_float(value: object, message: str) -> float:
    if (
        not isinstance(value, (int, float))
        or isinstance(value, bool)
        or not math.isfinite(value)
    ):
        raise ValueError(message)
    return float(value)


def review_reasons_for(version: Any, suggestion: Any, job: Any) -> list[str]:
    if version is None:
        return []
    from . import triage

    reasons = list(triage.review_reasons(version, suggestion, job))
    reasons.extend(archive_review_reasons(version, suggestion))
    return list(dict.fromkeys(reasons))


def appeal_pending_for(session: Any, version_id: str | None) -> bool:
    if not version_id:
        return False
    from . import appeals

    return bool(appeals.pending(session, version_id))


def _job_mode(job: Any) -> str | None:
    result = _as_dict(getattr(job, "result", None))
    config = _as_dict(getattr(job, "config", None))
    mode = result.get("mode")
    if mode is None:
        mode = config.get("mode")
    return mode if isinstance(mode, str) else None


def is_completed_suggestion_job(
    job: Any,
    *,
    kind: str | None = None,
    suggestion: object = None,
) -> bool:
    if job is None or _assessment_job_status(job) != "succeeded" or job.error:
        return False
    result = _as_dict(getattr(job, "result", None))
    if not result:
        return False
    assessment = _as_dict(result.get("assessment"))
    if assessment:
        return True
    suggestion_map = _as_dict(suggestion)
    return (
        _job_mode(job) == "rules"
        and kind == "scholarship"
        and suggestion_map.get("source") == "rules"
    )


def build_confirm_input(
    kind: str,
    version: Version,
    suggestion: object,
    expected_lock_version: int,
    note: str,
) -> ConfirmInput:
    suggestion_map = _as_dict(suggestion)
    if not suggestion_map or suggestion_map.get("source") == "pending":
        raise ValueError("服务端建议尚未完成")
    if not _is_finite_number(suggestion_map.get("total")):
        raise ValueError("服务端建议总分无效")

    if kind == "scholarship":
        raw_scores = _as_dict(suggestion_map.get("scores"))
        if set(raw_scores) != set(SCORE_FIELDS):
            raise ValueError("服务端奖学金建议缺少完整分项")
        scores: dict[str, float] = {}
        for key, (_, maximum) in SCORE_FIELDS.items():
            numeric = _to_finite_float(
                raw_scores[key], f"{SCORE_FIELDS[key][0]}建议分数超出范围"
            )
            if not 0 <= numeric <= maximum:
                raise ValueError(f"{SCORE_FIELDS[key][0]}建议分数超出范围")
            scores[key] = numeric
        body = ConfirmInput(
            version_id=version.id,
            expected_lock_version=expected_lock_version,
            outcome="approved",
            scores=scores,
            dimensions=[],
            note=note,
        )
    elif kind == "midterm":
        raw_dims_obj = suggestion_map.get("dimensions")
        if not isinstance(raw_dims_obj, list):
            raise ValueError("服务端中期考核建议缺少完整八项指标")
        raw_dims = cast(list[object], raw_dims_obj)
        if len(raw_dims) != len(DIMENSIONS):
            raise ValueError("服务端中期考核建议缺少完整八项指标")
        raw_facts_obj = suggestion_map.get("facts")
        facts_by_name: dict[str, dict[str, Any]] = {}
        if isinstance(raw_facts_obj, list):
            for entry in cast(list[object], raw_facts_obj):
                entry_map = _as_dict(entry)
                fact_name = entry_map.get("name")
                if isinstance(fact_name, str):
                    facts_by_name[fact_name] = entry_map
        dimensions: list[DimensionInput] = []
        for entry in raw_dims:
            entry_map = _as_dict(entry)
            if not entry_map:
                raise ValueError("服务端中期考核建议指标格式无效")
            name = entry_map.get("name")
            if not isinstance(name, str) or not name:
                raise ValueError("服务端中期考核建议分项数值无效")
            info = _to_finite_float(
                entry_map.get("information"), "服务端中期考核建议分项数值无效"
            )
            target = _to_finite_float(
                entry_map.get("target"), "服务端中期考核建议分项数值无效"
            )
            raw_status = (
                entry_map.get("target_status")
                or (facts_by_name.get(name) or {}).get("target_status")
                or "待核验"
            )
            if (
                not isinstance(raw_status, str)
                or raw_status not in _VALID_TARGET_STATUSES
            ):
                raise ValueError("服务端中期考核建议分项字段不合法")
            target_status = cast(_TargetStatus, raw_status)
            basis_val = entry_map.get("basis")
            suggestion_val = entry_map.get("suggestion")
            try:
                dimensions.append(
                    DimensionInput(
                        name=name,
                        information=info,
                        target=target,
                        target_status=target_status,
                        basis=basis_val if isinstance(basis_val, str) else "",
                        suggestion=(
                            suggestion_val if isinstance(suggestion_val, str) else ""
                        ),
                    )
                )
            except ValidationError as exc:
                raise ValueError("服务端中期考核建议分项字段不合法") from exc
        if {dim.name for dim in dimensions} != set(DIMENSIONS):
            raise ValueError("服务端中期考核建议指标名称不完整")
        body = ConfirmInput(
            version_id=version.id,
            expected_lock_version=expected_lock_version,
            outcome="approved",
            scores={},
            dimensions=dimensions,
            note=note,
        )
    else:
        raise ValueError("不支持的评审类别")

    snapshot = _as_dict(getattr(version, "snapshot", None))
    rules = _as_dict(snapshot.get("requirements"))
    assessment_rules.final_result(kind, body, rules)
    return body


def is_valid_suggestion_for_confirm(
    kind: str, version: Version, suggestion: object
) -> bool:
    try:
        build_confirm_input(kind, version, suggestion, 0, "校验")
    except ValueError:
        return False
    return True


def row_triage_fields(
    session: Any,
    user: Any,
    sub: Submission | None,
    effective_version: Version | None,
    current_version: Version | None,
) -> dict[str, Any]:
    if sub is None or current_version is None:
        return {
            "batch_eligible": False,
            "review_reasons": [],
            "suggested_total": None,
            "expected_lock_version": sub.lock_version if sub is not None else None,
            "suggestion_id": None,
            "appeal_pending": False,
            "assessment_status": None,
        }
    suggestion, job = queries.latest_suggestion(session, sub, current_version)
    reasons = review_reasons_for(current_version, suggestion, job)
    completed_job = (
        job
        if is_completed_suggestion_job(job, kind=sub.kind, suggestion=suggestion)
        else None
    )
    suggestion_map = _as_dict(suggestion)
    raw_total = suggestion_map.get("total")
    suggested_total = raw_total if _is_finite_number(raw_total) else None
    appeal_version_ids = dict.fromkeys(
        vid
        for vid in (
            effective_version.id if effective_version is not None else None,
            current_version.id,
        )
        if vid
    )
    appeal_pending = any(appeal_pending_for(session, vid) for vid in appeal_version_ids)
    same_as_effective = (
        effective_version is not None and effective_version.id == current_version.id
    )
    eligible = bool(
        user.role == "teacher"
        and sub.reviewer_id == user.id
        and sub.status == "pending_review"
        and same_as_effective
        and completed_job is not None
        and not reasons
        and not appeal_pending
        and is_valid_suggestion_for_confirm(sub.kind, current_version, suggestion)
    )
    return {
        "batch_eligible": eligible,
        "review_reasons": reasons,
        "suggested_total": suggested_total,
        "expected_lock_version": sub.lock_version,
        "suggestion_id": completed_job.id if completed_job else None,
        "appeal_pending": appeal_pending,
        "assessment_status": _assessment_job_status(job) if job else None,
    }


def _require_assessment_task(session: Any, task_id: str) -> Task:
    task = session.get(Task, task_id)
    if not task or task.requirements.get("kind") not in ASSESSMENT_KINDS:
        raise commands.CommandError(404, "评审任务不存在")
    return task


def authorize_batch(
    session: Any, user: Any, task_id: str, body: BatchConfirmInput
) -> Task:
    task = _require_assessment_task(session, task_id)
    if user.role != "teacher":
        raise commands.CommandError(
            403, "只有任务指定且仍有指导权限的复核教师可批量核定评分"
        )
    seen: set[str] = set()
    task_reqs = _as_dict(getattr(task, "requirements", None))
    task_kind = task_reqs.get("kind")
    for item in body.items:
        if item.submission_id in seen:
            raise commands.CommandError(422, "批量确认包含重复提交记录")
        seen.add(item.submission_id)
        sub = commands.assessment_reviewer(session, user, item.submission_id)
        if sub.task_id != task.id:
            raise commands.CommandError(422, "提交记录不属于当前评审任务")
        if sub.kind != task_kind:
            raise commands.CommandError(422, "提交类别与评审任务不一致")
    return task


def confirm_batch(
    session: Any, user: Any, task_id: str, body: BatchConfirmInput
) -> dict[str, Any]:
    task = authorize_batch(session, user, task_id, body)
    task_reqs = _as_dict(getattr(task, "requirements", None))
    task_kind = task_reqs.get("kind")
    confirmed_items: list[dict[str, Any]] = []
    try:
        for item in body.items:
            sub = commands.assessment_reviewer(session, user, item.submission_id)
            if sub.task_id != task.id or sub.kind != task_kind:
                raise commands.CommandError(422, "提交记录不属于当前评审任务")
            if (
                sub.status != "pending_review"
                or sub.current_version_id != item.version_id
            ):
                raise commands.CommandError(409, "版本已变化或已处理，请刷新")
            if sub.lock_version != item.expected_lock_version:
                raise commands.CommandError(409, "版本已变化，请刷新后重试")

            version = session.get(Version, item.version_id)
            if not version or version.submission_id != sub.id:
                raise commands.CommandError(409, "提交版本不存在或已变化")
            if sub.effective_archive_id:
                archive = session.get(Archive, sub.effective_archive_id)
                if (
                    archive
                    and archive.version_id != version.id
                    and version.snapshot.get("correction_id")
                ):
                    raise commands.CommandError(409, "更正中的记录请逐份核定")
            if appeal_pending_for(session, version.id):
                raise commands.CommandError(409, "存在待处理申诉，请逐份核定")

            suggestion, job = queries.latest_suggestion(session, sub, version)
            if job is None or job.id != item.suggestion_id:
                raise commands.CommandError(409, "建议结果已变化，请刷新后重试")
            if not is_completed_suggestion_job(
                job, kind=sub.kind, suggestion=suggestion
            ):
                raise commands.CommandError(409, "服务端建议尚未有效完成，不能批量确认")

            reasons = review_reasons_for(version, suggestion, job)
            if reasons:
                raise commands.CommandError(
                    409, "存在需复核异常项，不能批量确认：" + "；".join(reasons)
                )

            try:
                confirm_body = build_confirm_input(
                    sub.kind,
                    version,
                    suggestion,
                    item.expected_lock_version,
                    body.note,
                )
            except ValueError as exc:
                raise commands.CommandError(422, str(exc)) from exc

            confirmed = commands.confirm_assessment(session, user, sub.id, confirm_body)
            confirmed_result = _as_dict(confirmed.get("result"))
            confirmed_items.append(
                {
                    "submission_id": sub.id,
                    "version_id": version.id,
                    "suggestion_id": job.id,
                    "review_id": confirmed["id"],
                    "conclusion": confirmed["conclusion"],
                    "total": confirmed_result.get("total"),
                    "lock_version": confirmed["lock_version"],
                }
            )
        _audit(session, user, "assessment.batch_confirmed", task.id)
    except Exception:
        session.rollback()
        raise
    return {
        "task_id": task.id,
        "confirmed_count": len(confirmed_items),
        "items": confirmed_items,
    }


def publication_items(
    session: Session, task: Task, rows: list[dict[str, Any]]
) -> list[BatchConfirmItem] | str:
    """Return the remaining confirmations or the reason publication is blocked."""
    submitted = [row for row in rows if row["version_id"]]
    unsubmitted = len(rows) - len(submitted)
    if task.published_at:
        return "成绩已发布"
    if unsubmitted and datetime.fromisoformat(db.now()) <= datetime.fromisoformat(
        task.deadline
    ):
        return f"还有 {unsubmitted} 人未提交，请等待全员提交或提交截止时间过后再发布。"
    if task.review_deadline and task.assessment_status != "ready_to_publish":
        return "请等待核对期结束后再发布。"
    if not submitted:
        return "尚无人提交，暂无成绩可发布。"
    if session.scalar(
        select(Correction.id)
        .join(Submission)
        .where(
            Submission.task_id == task.id, Correction.status.in_(("pending", "opened"))
        )
        .limit(1)
    ):
        return "请先处理更正申请。"
    items: list[BatchConfirmItem] = []
    for row in submitted:
        if row["appeal_pending"]:
            return "请先处理待决申诉。"
        if row["status"] in ("approved", "archived") and row["result"] is not None:
            continue
        if row["status"] == "returned":
            return "请等待学生更正并重新提交。"
        if not row["batch_eligible"]:
            return "请等待自动评审完成并处理需人工裁定的申报。"
        items.append(
            BatchConfirmItem(
                submission_id=row["submission_id"],
                version_id=row["version_id"],
                expected_lock_version=row["expected_lock_version"],
                suggestion_id=row["suggestion_id"],
            )
        )
    return items
