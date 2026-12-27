import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path

from fastapi import (
    Depends,
    FastAPI,
)
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from .model_client.settings import load_model_settings

load_model_settings()

from fastapi import APIRouter

from .access import authenticated, get_session, scope_ids, validate_auth_settings
from .access import router as access_router
from .assessments.api import router as assessment_router
from .assessments.appeals import router as assessment_appeals_router
from .cultivation import router as cultivation_router
from .db import (
    AIJob,
    Archive,
    AssessmentAppeal,
    Assignment,
    Audit,
    Correction,
    Decision,
    ExportJob,
    File,
    FollowUp,
    PortraitSnapshot,
    QueryConversation,
    RuleTemplate,
    StudentImport,
    Submission,
    User,
    Version,
    WorkerHeartbeat,
    connect,
)
from .growth.api import router as growth_router
from .materials.api import router as materials_router
from .mcp.gateway import register as register_mcp
from .submissions import commands
from .submissions.api import router as submissions_router
from .teacher_agent.api import (
    register as register_teacher_agent,
)
from .teacher_agent.api import (
    router as teacher_agent_router,
)
from .workbench import router as workbench_router


class _SecurityHeaders:
    def __init__(self, app: ASGIApp):
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        is_api = scope["path"].startswith(("/api/v1/", "/mcp"))

        async def send_with_headers(message: Message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                if is_api:
                    headers.setdefault("Cache-Control", "no-store")
            await send(message)

        await self.app(scope, receive, send_with_headers)


router = APIRouter()


@router.get("/api/v1/audit-logs")
def audit_logs(user=Depends(authenticated), session=Depends(get_session)):
    # Scope by business object, not by actor: a teacher may act in several scopes.
    students = scope_ids(session, user)
    ids = set(students) | {user.id}
    sub_ids = list(
        session.scalars(
            select(Submission.id).where(
                Submission.student_id.in_(students),
                Submission.current_version_id.is_not(None),
            )
        )
    )
    if user.role == "student":
        sub_ids = list(
            session.scalars(
                select(Submission.id).where(Submission.student_id == user.id)
            )
        )
    ids.update(sub_ids)
    versions = list(
        session.scalars(select(Version.id).where(Version.submission_id.in_(sub_ids)))
    )
    ids.update(versions)
    for model in (Correction, AIJob, AssessmentAppeal):
        ids.update(
            session.scalars(select(model.id).where(model.submission_id.in_(sub_ids)))
        )
    ids.update(
        session.scalars(select(Decision.id).where(Decision.version_id.in_(versions)))
    )
    ids.update(
        session.scalars(select(FollowUp.id).where(FollowUp.student_id.in_(students)))
    )
    from .db import GrowthEntry, WarningAction

    for model in (GrowthEntry, WarningAction):
        ids.update(
            session.scalars(select(model.id).where(model.student_id.in_(students)))
        )
    # Files are only exposed after submission; draft upload auditing is owner-only.
    files = session.scalars(select(File).where(File.submission_id.in_(sub_ids))).all()
    visible_files = set()
    for v in session.scalars(select(Version).where(Version.id.in_(versions))):
        visible_files.update(v.snapshot.get("file_ids", []))
    ids.update(f.id for f in files if f.owner_id == user.id or f.id in visible_files)
    ids.update(session.scalars(
        select(PortraitSnapshot.id).join(Archive).where(Archive.version_id.in_(versions))
    ))
    ids.update(session.scalars(
        select(QueryConversation.id).where(QueryConversation.teacher_id == user.id)
    ))
    visible_submissions = set(sub_ids)
    for export in session.scalars(select(ExportJob).where(ExportJob.requested_by == user.id)):
        if all(item["submission_id"] in visible_submissions for item in export.manifest):
            ids.add(export.id)
    if user.role == "manager":
        for model in (RuleTemplate, StudentImport):
            ids.update(session.scalars(select(model.id).where(model.created_by == user.id)))
    # Task events name the task, not an individual assignment. Keep the actor's
    # task events while at least one assignment is in their current scope.
    own_task_events = (Audit.actor_id == user.id) & Audit.action.in_(
        ("task.published", "assessment.export", "assessment.batch_confirmed")
    ) & Audit.object_id.in_(
        select(Assignment.task_id).where(Assignment.student_id.in_(students))
    )
    own_agent_events = (Audit.actor_id == user.id) & (
        Audit.action.startswith("mcp.") | Audit.action.startswith("intake.")
        | Audit.action.in_(("mcp_token_issue", "mcp_token_revoke"))
    )
    logs = session.execute(
        select(Audit, User.name)
        .join(User, User.id == Audit.actor_id)
        .where(Audit.object_id.in_(ids) | own_task_events | own_agent_events)
        .order_by(Audit.created_at.desc())
        .limit(1000)
    ).all()
    return [
        dict(time=r.created_at, actor=name, action=r.action, object_id=r.object_id, result=r.result)
        for r, name in logs
    ]


@router.get("/api/v1/workspace/status")
def status(user=Depends(authenticated), session=Depends(get_session)):
    pulse = session.get(WorkerHeartbeat, "main")
    active = bool(
        pulse
        and (
            datetime.now(timezone.utc) - datetime.fromisoformat(pulse.last_seen)
        ).total_seconds()
        < 30
    )
    return {
        "worker_online": active,
        "worker_last_seen": pulse.last_seen if pulse else None,
        "storage": "server",
        "max_upload_mb": 50,
        "automatic_approval": os.getenv("REVIEW_WORKFLOW", "agent") == "agent",
        "version": "0.3.0",
    }


@router.get("/health")
def health(session=Depends(get_session)):
    session.execute(select(1))
    return {
        "status": "ok",
        "ai_mode": os.getenv("AI_MODE", "pi"),
        "automatic_approval": os.getenv("REVIEW_WORKFLOW", "agent") == "agent",
        "environment": "development",
    }


def create_app(database_url: str | None = None, storage: str | Path | None = None) -> FastAPI:
    validate_auth_settings()
    engine, factory = connect(database_url)

    @asynccontextmanager
    async def lifespan(app):
        try:
            yield
        finally:
            engine.dispose()

    app = FastAPI(
        title="InnoGrad · 上海智能教育研究院", version="0.3.0", lifespan=lifespan
    )
    app.state.engine, app.state.sessions = engine, factory
    root = Path(storage or os.getenv("FILE_ROOT", "runtime/files"))
    app.state.file_root = root
    root.mkdir(parents=True, exist_ok=True)
    app.add_middleware(_SecurityHeaders)
    app.include_router(router)

    @app.exception_handler(commands.CommandError)
    async def command_error(request, exc):
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})

    @app.exception_handler(IntegrityError)
    async def integrity_error(request, exc):
        return JSONResponse(
            status_code=409,
            content={"detail": "记录已被处理或违反唯一约束，请刷新重试"},
        )

    app.include_router(access_router)
    app.include_router(cultivation_router)
    app.include_router(growth_router)
    app.include_router(submissions_router)
    app.include_router(assessment_router)
    app.include_router(assessment_appeals_router)
    app.include_router(workbench_router)
    app.include_router(materials_router)
    register_mcp(app, engine, root)
    if os.getenv("MCP_ONLY") != "1":
        register_teacher_agent(app)
        app.include_router(teacher_agent_router)

    static = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if static.exists():
        app.mount("/", StaticFiles(directory=static, html=True), name="frontend")
    return app


app = create_app()
