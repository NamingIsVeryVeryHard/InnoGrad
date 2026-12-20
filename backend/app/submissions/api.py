import hashlib
import io
import json
import os
import sqlite3
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Request, UploadFile
from fastapi import File as Upload
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from ..access import (
    Input,
    audit,
    authenticated,
    error,
    find_login,
    finish,
    get_session,
    get_sub,
    login_user,
    relation,
    replay,
)
from ..assessments.rules import ASSESSMENT_KINDS
from ..db import (
    AIJob,
    AnnualReview,
    Assignment,
    AttachmentAnalysis,
    ExportJob,
    File,
    Outbox,
    Submission,
    Task,
    User,
    Version,
    now,
    uid,
)
from ..model_client.requests import SEMANTIC_REVIEW_MODES, job_config
from ..ocr.client import ocr_available
from . import annual, commands
from .attachment_analysis import normalize_candidates, suggest_kind
from .commands import cas
from .doi_lookup import crossref_title, parse_doi
from .forms import (
    ACHIEVEMENT_KINDS,
    AttachmentRole,
    SubmissionKind,
    normalize_file_roles,
)
from .notifications import (
    ReviewNotificationItem,
    list_review_notifications,
    mark_review_notification_read,
)
from .queries import (
    assessment_job_status,
    latest_review_job,
    material_outcome,
    operations_jobs,
    ordinary_review_fields,
    review_queue,
    serialize,
    submissions_page,
)
from .references import (
    ReferenceOptions,
    draft_reference_ids,
    list_reference_options,
    updated_excluded_reference_ids,
)

router = APIRouter()


@router.get("/api/v1/doi-lookup")
async def doi_lookup(
    doi: str, user: Annotated[User, Depends(authenticated)]
) -> dict[str, str | None]:
    if user.role != "student":
        error(403, "仅学生可查询论文 DOI")
    normalized = parse_doi(doi)
    if normalized is None:
        error(422, "请输入有效的 DOI")
    return {"title": await crossref_title(normalized)}


@router.get("/api/v1/review-queue")
def queue(user=Depends(authenticated), session=Depends(get_session)):
    return review_queue(session, user)


class EmptyInput(Input):
    pass


@router.get("/api/v1/review-notifications")
def review_notifications(
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> list[ReviewNotificationItem]:
    return list_review_notifications(session, user)


@router.post("/api/v1/review-notifications/{ident}/read")
def read_review_notification(
    ident: str,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
    _body: EmptyInput | None = None,
) -> dict[str, bool]:
    if not mark_review_notification_read(session, user, ident):
        error(404, "通知不存在或无权访问")
    return {"read": True}


def _begin_submission_snapshot(session: Session) -> None:
    connection = session.connection()
    driver = connection.connection.driver_connection
    # In legacy transaction mode sqlite3 skips BEGIN for SELECT statements.
    if isinstance(driver, sqlite3.Connection) and not driver.in_transaction:
        connection.exec_driver_sql("BEGIN")


@router.get("/api/v1/submissions")
def listing(
    offset: int = 0,
    limit: int = 100,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if offset < 0 or limit < 1 or limit > 100:
        error(422, "分页参数无效")
    _begin_submission_snapshot(session)
    return submissions_page(session, user, offset, limit)


@router.get("/api/v1/submissions/{ident}")
def detail(ident: str, user=Depends(authenticated), session=Depends(get_session)):
    _begin_submission_snapshot(session)
    return serialize(session, user, get_sub(session, user, ident))


@router.get("/api/v1/submissions/{ident}/reference-options")
def reference_options(
    ident: str,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> ReferenceOptions:
    sub = get_sub(session, user, ident, owner=True)
    if sub.kind in ACHIEVEMENT_KINDS:
        error(422, "当前材料类型不支持引用成果")
    return list_reference_options(session, sub)


class CreateSubmission(Input):
    kind: SubmissionKind
    task_id: str | None = None
    reviewer_id: str | None = None


class Draft(Input):
    expected_lock_version: int = Field(ge=0)
    form: dict
    file_ids: list[str] = Field(default_factory=list, max_length=30)
    file_roles: dict[str, AttachmentRole] = Field(default_factory=dict)
    reference_ids: list[str] = Field(default_factory=list, max_length=100)


class Submit(Input):
    expected_lock_version: int = Field(ge=0)


class SupplementNote(Input):
    issue_id: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=2000)
    file_id: str | None = Field(default=None, max_length=36)
    page_number: int | None = Field(default=None, ge=1)
    paragraph_id: str | None = Field(default=None, max_length=100)


class SubmitVersion(Submit):
    supplement: SupplementNote | None = None


class Supplement(Submit, SupplementNote):
    version_id: str


class Appeal(Submit):
    version_id: str
    issue_id: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=1, max_length=2000)


class Review(Submit):
    version_id: str
    outcome: Literal["approved", "returned"]
    opinion: str = Field(min_length=1, max_length=5000)


class AnnualDecision(Review):
    issue_id: str = Field(min_length=1, max_length=100)


@router.post("/api/v1/submissions", status_code=201)
def create(
    body: CreateSubmission,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if user.role != "student":
        error(403, "仅学生可创建本人材料")
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    if body.kind == "annual" or body.kind in ASSESSMENT_KINDS:
        task = session.get(Task, body.task_id) if body.task_id else None
        if not task or not session.scalar(
            select(Assignment).where(
                Assignment.task_id == task.id, Assignment.student_id == user.id
            )
        ):
            error(404, "没有该任务的提交资格")
        if body.kind != task.requirements.get("kind", "annual"):
            error(422, "材料类别与任务规则不一致")
        reviewer = task.reviewer_id
    else:
        if body.task_id:
            error(
                422,
                "论文申报不绑定年度任务"
                if body.kind == "paper"
                else "成果申报不绑定年度任务",
            )
        reviewer = body.reviewer_id
        teacher = session.get(User, reviewer) if reviewer else None
        if (
            not teacher
            or teacher.role != "teacher"
            or not relation(session, reviewer, user.id)
        ):
            error(422, "请选择有效指导范围内的复核教师")
    sub = Submission(
        id=uid(),
        student_id=user.id,
        kind=body.kind,
        task_id=body.task_id,
        reviewer_id=reviewer,
        draft={"form": {}, "file_ids": [], "file_roles": {}, "reference_ids": []},
    )
    if body.kind in ASSESSMENT_KINDS:
        commands.editable_assessment_task(session, sub)
    session.add(sub)
    session.flush()
    audit(session, user, "submission.created", sub.id)
    return finish(session, idem, {"id": sub.id, "lock_version": 0})


@router.patch("/api/v1/submissions/{ident}/draft")
def draft(
    ident: str, body: Draft, user=Depends(authenticated), session=Depends(get_session)
):
    sub = get_sub(session, user, ident, owner=True)
    if not annual.can_edit(session, sub):
        error(409, "当前状态不可修改工作稿")
    if sub.kind in ASSESSMENT_KINDS:
        commands.editable_assessment_task(session, sub)
    if len(json.dumps(body.form, ensure_ascii=False)) > 100000:
        error(422, "表单内容过大")
    try:
        file_roles = normalize_file_roles(body.file_ids, body.file_roles, kind=sub.kind)
    except ValueError as exc:
        error(422, str(exc))
    draft_payload = body.model_dump(exclude={"expected_lock_version"})
    draft_payload["file_roles"] = file_roles
    explicit_reference_ids = "reference_ids" in body.model_fields_set
    if explicit_reference_ids or sub.kind in ACHIEVEMENT_KINDS:
        reference_ids = list(dict.fromkeys(body.reference_ids))
    else:
        reference_ids = draft_reference_ids(sub)
    draft_payload["reference_ids"] = reference_ids
    excluded = updated_excluded_reference_ids(
        session,
        sub,
        reference_ids,
        explicit_reference_ids=explicit_reference_ids,
    )
    if excluded:
        draft_payload["excluded_reference_ids"] = excluded
    cas(
        session,
        sub,
        body.expected_lock_version,
        draft=draft_payload,
    )
    audit(session, user, "draft.saved", sub.id)
    session.commit()
    return {"lock_version": sub.lock_version}


@router.post("/api/v1/submissions/{ident}/files", status_code=201)
async def upload(
    ident: str,
    request: Request,
    file: UploadFile = Upload(...),
    use_agent: bool = False,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    sub = get_sub(session, user, ident, owner=True)
    if not annual.can_edit(session, sub):
        error(409, "当前版本不可增加附件")
    data = await file.read(50 * 1024 * 1024 + 1)
    if not data or len(data) > 50 * 1024 * 1024:
        error(422, "文件为空或超过 50 MB")
    name = Path((file.filename or "file").replace("\\", "/")).name[:255]
    suffix = Path(name).suffix.lower()
    media = None
    if suffix == ".pdf" and data.startswith(b"%PDF-"):
        media = "application/pdf"
    elif suffix == ".png" and data.startswith(b"\x89PNG\r\n\x1a\n"):
        media = "image/png"
    elif suffix in (".jpg", ".jpeg") and data.startswith(b"\xff\xd8\xff"):
        media = "image/jpeg"
    elif suffix == ".docx":
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as doc:
                entries = doc.infolist()
                if (
                    len(entries) <= 2000
                    and sum(i.file_size for i in entries) <= 200 * 1024 * 1024
                    and "word/document.xml" in doc.namelist()
                    and "[Content_Types].xml" in doc.namelist()
                ):
                    media = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        except (zipfile.BadZipFile, OSError):
            pass
    if not media:
        error(422, "文件内容与允许格式不符")
    if sub.kind in ASSESSMENT_KINDS:
        commands.editable_assessment_task(session, sub)
    key = uid()
    path = request.app.state.file_root / key
    path.write_bytes(data)
    row = File(
        id=uid(),
        owner_id=user.id,
        submission_id=sub.id,
        name=name,
        media_type=media,
        storage_key=key,
        sha256=hashlib.sha256(data).hexdigest(),
        size=len(data),
    )
    session.add(row)
    audit(session, user, "file.uploaded", row.id)
    try:
        if sub.kind in ACHIEVEMENT_KINDS:
            session.flush()
            session.add(AttachmentAnalysis(file_id=row.id, use_agent=use_agent))
        session.commit()
    except Exception:
        path.unlink(missing_ok=True)
        raise
    return {"id": row.id, "name": row.name, "status": row.status, "size": row.size}


@router.get("/api/v1/files/{ident}/analysis")
def attachment_analysis(
    ident: str,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, object]:
    result = session.scalar(
        select(AttachmentAnalysis)
        .join(File, AttachmentAnalysis.file_id == File.id)
        .join(Submission, Submission.id == File.submission_id)
        .where(
            File.id == ident, File.owner_id == user.id, Submission.student_id == user.id
        )
    )
    if result is None:
        error(404, "没有可用的附件解析结果")
    return {
        "file_id": result.file_id,
        "status": result.status,
        "error": result.error,
        "suggested_kind": (
            suggest_kind(result.blocks) if result.status == "ready" else None
        ),
        "candidates": normalize_candidates(result.candidates),
    }


@router.get("/api/v1/files/{ident}/download")
def download(ident: str, request: Request, session=Depends(get_session)):
    authorization = request.headers.get("Authorization")
    if authorization is None:
        user = authenticated(request, session)
    else:
        scheme, _, token = authorization.partition(" ")
        user = login_user(
            session, find_login(session, token if scheme.lower() == "bearer" else None)
        )
    row = session.get(File, ident)
    if not row:
        error(404, "文件不存在")
    sub = get_sub(session, user, row.submission_id)
    if user.id != sub.student_id:
        versions = session.scalars(
            select(Version).where(Version.submission_id == sub.id)
        ).all()
        if not any(ident in v.snapshot["file_ids"] for v in versions):
            error(404, "文件未进入可见提交版本")
    path = request.app.state.file_root / row.storage_key
    if not path.exists():
        error(404, "文件暂不可用，请联系维护人员")
    audit(session, user, "file.downloaded", row.id)
    session.commit()
    return FileResponse(
        path,
        filename=row.name,
        media_type=row.media_type,
        headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
    )


@router.post("/api/v1/submissions/{ident}/submit", status_code=202)
def submit(
    ident: str,
    body: SubmitVersion,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    get_sub(session, user, ident, owner=True)
    old, idem = replay(session, request, user, body.model_dump(exclude_none=True))
    if old is not None:
        return old
    result = commands.submit(
        session,
        user,
        ident,
        body.expected_lock_version,
        request.app.state.file_root,
        body.supplement.model_dump() if body.supplement else None,
    )
    return finish(session, idem, result)


@router.post("/api/v1/submissions/{ident}/annual-review/supplement", status_code=202)
def annual_supplement(
    ident: str,
    body: Supplement,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    get_sub(session, user, ident, owner=True)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    return finish(session, idem, commands.supplement_annual(session, user, ident, body))


@router.post("/api/v1/submissions/{ident}/annual-review/appeal")
def annual_appeal(
    ident: str,
    body: Appeal,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    get_sub(session, user, ident, owner=True)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    return finish(session, idem, commands.appeal_annual(session, user, ident, body))


@router.post("/api/v1/submissions/{ident}/annual-review/decision")
def annual_decision(
    ident: str,
    body: AnnualDecision,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    sub = get_sub(session, user, ident)
    if not annual.adjudicator(user, sub.reviewer_id):
        error(403, "没有争议项裁定权限")
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    return finish(session, idem, commands.decide_annual(session, user, ident, body))


@router.post("/api/v1/submissions/{ident}/decision")
def decide(
    ident: str,
    body: Review,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    commands.reviewer_submission(session, user, ident)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    result = commands.decide(
        session,
        user,
        ident,
        body.expected_lock_version,
        body.version_id,
        body.outcome,
        body.opinion,
    )
    return finish(session, idem, result)


@router.get("/api/v1/events/{ident}")
def event_status(ident: str, user=Depends(authenticated), session=Depends(get_session)):
    event = session.get(Outbox, ident)
    if not event:
        error(404, "事件不存在")
    get_sub(session, user, event.aggregate_id)
    return {"id": event.id, "kind": event.kind, "status": event.status}


class Reassign(Submit):
    reviewer_id: str
    reason: str = Field(min_length=1, max_length=2000)


class CorrectionInput(Submit):
    reason: str = Field(min_length=1, max_length=2000)


class CorrectionHandle(Submit):
    outcome: Literal["approve", "reject"]
    opinion: str = Field(min_length=1, max_length=2000)


class ExportInput(Input):
    submission_ids: list[str] = Field(min_length=1, max_length=100)


class RunInput(Input):
    version_id: str


@router.post("/api/v1/submissions/{ident}/reviewer")
def reassign(
    ident: str,
    body: Reassign,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    sub = get_sub(session, user, ident)
    if user.role != "manager" or not relation(session, user.id, sub.student_id):
        error(403, "仅范围内管理教师可调整审核责任")
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    if sub.status not in ("pending_review", "returned"):
        error(409, "仅待复核或待补正材料可调整复核人")
    teacher = session.get(User, body.reviewer_id)
    if (
        not teacher
        or not teacher.enabled
        or teacher.role != "teacher"
        or not relation(session, teacher.id, sub.student_id)
    ):
        error(422, "复核人不在有效授权范围内")
    cas(session, sub, body.expected_lock_version, reviewer_id=teacher.id)
    # Immutable audit detail, independent of mutable reviewer pointer.
    from ..db import ReviewChange

    session.add(
        ReviewChange(
            submission_id=sub.id,
            reviewer_id=teacher.id,
            actor_id=user.id,
            reason=body.reason,
        )
    )
    audit(session, user, "reviewer.reassigned", sub.id)
    return finish(
        session,
        idem,
        {"reviewer_id": sub.reviewer_id, "lock_version": sub.lock_version},
    )


@router.post("/api/v1/submissions/{ident}/corrections", status_code=201)
def request_correction(
    ident: str,
    body: CorrectionInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    commands.correction_request_submission(session, user, ident)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    result = commands.request_correction(
        session, user, ident, body.expected_lock_version, body.reason
    )
    return finish(session, idem, result)


@router.post("/api/v1/corrections/{ident}/handle")
def handle_correction(
    ident: str,
    body: CorrectionHandle,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    commands.managed_correction(session, user, ident)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    result = commands.handle_correction(
        session,
        user,
        ident,
        body.expected_lock_version,
        body.outcome,
        body.opinion,
    )
    return finish(session, idem, result)


@router.post("/api/v1/submissions/{ident}/updates")
def paper_update(
    ident: str,
    body: CorrectionInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    get_sub(session, user, ident, owner=True)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    result = commands.open_progress_update(
        session, user, ident, body.expected_lock_version, body.reason
    )
    return finish(session, idem, result)


@router.post("/api/v1/exports", status_code=202)
def export(
    body: ExportInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    submissions = [
        get_sub(session, user, ident) for ident in dict.fromkeys(body.submission_ids)
    ]
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    manifest = []
    for sub in submissions:
        if not sub.effective_archive_id:
            error(422, "仅允许导出有效归档记录")
        manifest.append(
            {"submission_id": sub.id, "archive_id": sub.effective_archive_id}
        )
    row = ExportJob(
        id=uid(),
        requested_by=user.id,
        manifest=manifest,
        expires_at=(datetime.now(UTC) + timedelta(hours=1)).isoformat(),
    )
    session.add(row)
    audit(session, user, "export.requested", row.id)
    return finish(session, idem, {"id": row.id, "status": "queued"})


def export_owned(ident, user, session):
    row = session.get(ExportJob, ident)
    if not row or row.requested_by != user.id:
        error(404, "导出任务不存在")
    if row.expires_at <= now():
        error(410, "导出已过期，请重新生成")
    # Check frozen manifest, not the current newest version.
    for item in row.manifest:
        get_sub(session, user, item["submission_id"])
    return row


@router.get("/api/v1/exports/{ident}")
def export_status(
    ident: str, user=Depends(authenticated), session=Depends(get_session)
):
    row = export_owned(ident, user, session)
    return {
        "id": row.id,
        "status": row.status,
        "error": row.error,
        "expires_at": row.expires_at,
    }


@router.get("/api/v1/exports/{ident}/download")
def export_download(
    ident: str, user=Depends(authenticated), session=Depends(get_session)
):
    row = export_owned(ident, user, session)
    if row.status != "succeeded":
        error(409, "导出尚未就绪或已被取消")
    audit(session, user, "export.downloaded", row.id)
    session.commit()
    return JSONResponse(
        row.result,
        headers={
            "Content-Disposition": f'attachment; filename="archive-{row.id}.json"',
            "Cache-Control": "no-store",
        },
    )


@router.get("/api/v1/annual-review/operations")
def annual_operations(user=Depends(authenticated), session=Depends(get_session)):
    if user.role != "operator":
        error(403, "仅技术运维可查看审核故障队列")
    return [
        dict(
            job_id=job.id,
            submission_id=job.submission_id,
            version_id=job.version_id,
            attempts=job.attempts,
            error=job.error or "历史审核未完成版本处理，需重新审核",
            finished_at=job.finished_at,
        )
        for job in session.scalars(operations_jobs().order_by(AIJob.created_at))
        if annual.needs_operations(session.get(AnnualReview, job.version_id), job)
    ]


@router.post("/api/v1/annual-review/operations/{job_id}/retry", status_code=202)
def annual_operations_retry(
    job_id: str,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    if user.role != "operator":
        error(403, "仅技术运维可重新启动故障审核")
    old, idem = replay(session, request, user, {})
    if old is not None:
        return old
    return finish(
        session, idem, commands.retry_annual_operations(session, user, job_id)
    )


@router.get("/api/v1/ai/capabilities")
def ai_capabilities(user=Depends(authenticated)):
    try:
        config = job_config()
    except ValueError:
        return {
            "workflow": os.getenv("REVIEW_WORKFLOW", "agent"),
            "mode": "configuration_error",
            "model_configured": False,
            "automatic_approval": os.getenv("REVIEW_WORKFLOW", "agent") == "agent",
            "ocr_configured": ocr_available(),
        }
    return {
        "workflow": os.getenv("REVIEW_WORKFLOW", "agent"),
        "mode": config["mode"],
        "model_configured": config["mode"] in SEMANTIC_REVIEW_MODES
        and bool(config.get("base_url")),
        "automatic_approval": os.getenv("REVIEW_WORKFLOW", "agent") == "agent",
        "ocr_configured": ocr_available(),
    }


@router.post("/api/v1/submissions/{ident}/ai-jobs", status_code=202)
def ai_run(
    ident: str,
    body: RunInput,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    get_sub(session, user, ident)
    old, idem = replay(session, request, user, body.model_dump())
    if old is not None:
        return old
    result = commands.rerun_review(session, user, ident, body.version_id)
    return finish(session, idem, result)


@router.get("/api/v1/ai-jobs/{ident}")
def ai_status(
    ident: str, user: Any = Depends(authenticated), session: Any = Depends(get_session)
) -> dict[str, Any]:
    row = session.get(AIJob, ident)
    if not row:
        error(404, "初审任务不存在")
    sub = get_sub(session, user, row.submission_id)
    from ..db import Decision

    used_for_decision = (
        session.scalar(select(Decision.id).where(Decision.ai_job_id == row.id))
        is not None
    )
    is_current_version = sub.current_version_id == row.version_id
    version = session.get(Version, row.version_id)
    is_annual = annual.enabled(sub, version.snapshot, row)
    review = None
    historical_issues = None
    if is_annual:
        active_review, active_job = annual.review_job(session, sub, version)
        current = (
            is_current_version and active_job is not None and active_job.id == row.id
        )
        if current:
            review = annual.projection(user, sub, version, active_review, active_job)
        if (
            active_job is not None
            and active_job.id == row.id
            and active_review is not None
            and (user.id == sub.student_id or annual.adjudicator(user, sub.reviewer_id))
        ):
            historical_issues = (
                active_review.issues
                if user.id == sub.student_id
                else [
                    item
                    for item in active_review.issues
                    if item["state"] != "needs_evidence"
                ]
            )
        fields = annual.queue_fields(review) if review else None
        institution_required = fields["institution_required"] if fields else False
        student_action_required = fields["student_action_required"] if fields else False
        student_action = None
        material_review = (
            fields["outcome"]
            if fields
            else material_outcome(row, status=sub.status, kind=sub.kind)
        )
    else:
        latest_id = session.scalar(
            latest_review_job(sub.id, row.version_id).with_only_columns(AIJob.id)
        )
        is_latest = latest_id == row.id
        current = is_current_version and (
            (sub.status == "pending_review" and is_latest) or used_for_decision
        )
        ordinary = ordinary_review_fields(
            row,
            status=sub.status,
            kind=sub.kind,
            active=is_current_version and (is_latest or used_for_decision),
        )
        institution_required = ordinary["institution_required"]
        student_action_required = ordinary["student_action_required"]
        student_action = ordinary["student_action"]
        material_review = ordinary["outcome"]
    return {
        "institution_required": institution_required,
        "student_action_required": student_action_required,
        "student_action": student_action,
        "material_review": material_review,
        "id": row.id,
        "version_id": row.version_id,
        "status": assessment_job_status(row),
        "attempts": row.attempts,
        "mode": row.config["mode"],
        "result": row.result,
        "error": row.error,
        "historical_only": not current,
        "input_hash": row.input_hash,
        **(
            {"annual_issues": historical_issues}
            if historical_issues is not None
            else {}
        ),
    }


@router.post("/api/v1/ai-jobs/{ident}/cancel")
def cancel_ai(
    ident: str,
    request: Request,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    row = session.get(AIJob, ident)
    if not row:
        error(404, "初审任务不存在")
    sub = get_sub(session, user, row.submission_id)
    version = session.get(Version, row.version_id)
    if annual.enabled(sub, version.snapshot, row):
        error(409, "年度报告由系统持续审核，可通过提交新版替换当前版本")
    if user.id not in (row.requested_by, sub.reviewer_id) and user.role != "manager":
        error(403, "无取消权限")
    old, idem = replay(session, request, user, {})
    if old is not None:
        return old
    changed = session.execute(
        update(AIJob)
        .where(AIJob.id == ident, AIJob.status.in_(["queued", "running"]))
        .values(
            status="cancelled", result=None, execution_token=None, finished_at=now()
        )
    )
    if not changed.rowcount:
        error(409, "任务已经结束")
    cancelled_job = session.get(AIJob, ident, populate_existing=True)
    if cancelled_job is not None:
        commands.apply_auto_decision(session, cancelled_job)
    audit(session, user, "ai.cancelled", ident)
    return finish(session, idem, {"status": "cancelled"})
