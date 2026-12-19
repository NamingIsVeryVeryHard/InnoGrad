"""Request authentication, active supervision and object access."""

import hashlib
import hmac
import json
import os
import secrets
from datetime import datetime, timedelta
from typing import Annotated, Never

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, case, delete, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert
from sqlalchemy.orm import Session

from .db import (
    Audit,
    Idempotency,
    LoginAttempt,
    LoginSession,
    Submission,
    Supervision,
    User,
    now,
)

SESSION_LIFETIME = timedelta(hours=8)
READ_METHODS = {"GET", "HEAD", "OPTIONS"}
DUMMY_PASSWORD_HASH = "0" * 32 + "$" + "0" * 64


def password_hash(password, salt=None):
    salt = salt or secrets.token_hex(16)
    value = hashlib.pbkdf2_hmac(
        "sha256", password.encode(), salt.encode(), 310000
    ).hex()
    return f"{salt}${value}"


def verify(password, encoded):
    return hmac.compare_digest(password_hash(password, encoded.split("$")[0]), encoded)


class Input(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


def get_session(request: Request):
    with request.app.state.sessions() as session:
        yield session


def error(code: int, message: str) -> Never:
    raise HTTPException(code, message)


def find_login(session: Session, token: str | None) -> LoginSession:
    login = (
        session.get(LoginSession, hashlib.sha256(token.encode()).hexdigest())
        if token
        else None
    )
    if login is None:
        error(401, "请重新登录")
    return login


def _positive_setting(name):
    value = os.getenv(name)
    if not value:
        return None
    try:
        number = int(value)
    except ValueError:
        number = 0
    if number <= 0:
        raise ValueError(f"{name} must be a positive integer")
    return number


def _failure_policy():
    limit = _positive_setting("AUTH_FAILURE_LIMIT")
    cooldown = _positive_setting("AUTH_COOLDOWN_SECONDS")
    if limit is not None and cooldown is None:
        raise ValueError("Set AUTH_COOLDOWN_SECONDS when overriding AUTH_FAILURE_LIMIT")
    return limit or 10, cooldown


def validate_auth_settings():
    _failure_policy()
    _positive_setting("AUTH_IDLE_SECONDS")


def _idle_cutoff(instant, idle_seconds):
    return (
        datetime.fromisoformat(instant) - timedelta(seconds=idle_seconds)
    ).isoformat()


def login_user(session: Session, login: LoginSession) -> User:
    instant = now()
    idle_seconds = _positive_setting("AUTH_IDLE_SECONDS")
    if login.expires_at <= instant or (
        idle_seconds and login.last_activity_at <= _idle_cutoff(instant, idle_seconds)
    ):
        error(401, "请重新登录")
    user = session.get(User, login.user_id)
    if user is None or not user.enabled:
        error(401, "账号不可用")
    return user


def _advance_activity(request, session, login):
    idle_seconds = _positive_setting("AUTH_IDLE_SECONDS")
    if not idle_seconds or getattr(request.state, "session_activity_recorded", False):
        return
    route = getattr(request.scope.get("route"), "path", None)
    if route is None or route == "/api/v1/auth/logout":
        return
    routes = os.getenv("AUTH_ACTIVITY_ROUTES", "").split(",")
    if [request.method, route] not in [entry.split() for entry in routes]:
        return
    if (
        request.method in READ_METHODS
        and request.headers.get("X-Session-Activity") != "1"
    ):
        return

    instant = now()
    changed = session.execute(
        update(LoginSession)
        .where(
            LoginSession.token_hash == login.token_hash,
            LoginSession.expires_at > instant,
            LoginSession.last_activity_at > _idle_cutoff(instant, idle_seconds),
        )
        .values(
            last_activity_at=case(
                (LoginSession.last_activity_at < instant, instant),
                else_=LoginSession.last_activity_at,
            )
        )
    )
    if not changed.rowcount:
        error(401, "请重新登录")
    session.commit()
    request.state.session_activity_recorded = True


def _authenticate_cookie(
    request: Request, session: Annotated[Session, Depends(get_session)]
) -> tuple[User, LoginSession]:
    login = find_login(session, request.cookies.get("session"))
    user = login_user(session, login)
    if request.method not in READ_METHODS and not hmac.compare_digest(
        request.headers.get("X-CSRF-Token", ""), login.csrf
    ):
        error(403, "请求校验失败，请重新登录")
    _advance_activity(request, session, login)
    return user, login


def authenticated(request: Request, session: Annotated[Session, Depends(get_session)]):
    user, _ = _authenticate_cookie(request, session)
    return user


def audit(session, user, action, obj):
    session.add(Audit(actor_id=user.id, action=action, object_id=obj))


def get_sub(session, user, ident, owner=False):
    sub = session.get(Submission, ident)
    if (
        not sub
        or not can_read(session, user, sub)
        or (owner and sub.student_id != user.id)
    ):
        error(404, "记录不存在或无权访问")
    return sub


def active_supervision(instant=None):
    instant = instant or now()
    return and_(
        Supervision.valid_from <= instant,
        (Supervision.valid_to.is_(None)) | (Supervision.valid_to > instant),
    )


def relation(session, teacher, student):
    return session.scalar(
        select(Supervision).where(
            Supervision.teacher_id == teacher,
            Supervision.student_id == student,
            active_supervision(),
        )
    )


def visible_student(session, user, student_id):
    student = session.get(User, student_id)
    if (
        student
        and student.role == "student"
        and (
            student_id == user.id
            or (
                user.role in ("manager", "teacher")
                and relation(session, user.id, student_id)
            )
        )
    ):
        return student
    return None


def can_read(session, user, sub):
    if not user or not user.enabled or not sub:
        return False
    if sub.student_id == user.id:
        return True
    return bool(
        sub.current_version_id
        and user.role in ("teacher", "manager")
        and relation(session, user.id, sub.student_id)
    )


def supervised_students(user):
    return select(Supervision.student_id).where(
        Supervision.teacher_id == user.id,
        active_supervision(),
    )


def scope_ids(session, user):
    if user.role == "student":
        return [user.id]
    if user.role in ("teacher", "manager"):
        return list(session.scalars(supervised_students(user)))
    return []


def replay(session, request, user, body):
    key = request.headers.get("Idempotency-Key", "")
    if not key or len(key) > 100:
        error(422, "必须提供长度不超过 100 的 Idempotency-Key")
    digest = hashlib.sha256(
        json.dumps(body, sort_keys=True, ensure_ascii=False).encode()
    ).hexdigest()
    operation = request.url.path
    previous = session.scalar(
        select(Idempotency).where(
            Idempotency.user_id == user.id,
            Idempotency.operation == operation,
            Idempotency.key == key,
        )
    )
    if previous:
        if previous.request_hash != digest:
            error(409, "幂等键已用于其他内容")
        return previous.response, None
    return None, dict(
        user_id=user.id, operation=operation, key=key, request_hash=digest
    )


def finish(session, idem, result):
    session.add(Idempotency(**idem, response=result))
    session.commit()
    return result


class Login(Input):
    username: str = Field(max_length=100)
    password: str = Field(max_length=200)


router = APIRouter()


def _lock_login_attempt(session, username_hash):
    insert = sqlite_insert if session.get_bind().dialect.name == "sqlite" else pg_insert
    statement = insert(LoginAttempt).values(
        username_hash=username_hash, failure_count=0
    )
    return session.scalars(
        statement.on_conflict_do_update(
            index_elements=[LoginAttempt.username_hash],
            set_={"username_hash": statement.excluded.username_hash},
        ).returning(LoginAttempt)
    ).one()


def _audit_auth(session, action, result, instant, user_id, object_id):
    session.add(
        Audit(
            actor_id=user_id,
            action=action,
            result=result,
            created_at=instant,
            object_id=object_id,
        )
    )


@router.post("/api/v1/auth/login")
def login(
    body: Login,
    request: Request,
    response: Response,
    session: Annotated[Session, Depends(get_session)],
):
    username_hash = hashlib.sha256(body.username.encode()).hexdigest()
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        _audit_auth(session, "login", "failure", now(), None, username_hash)
        session.commit()
        error(403, "登录来源不允许")

    limit, cooldown = _failure_policy()
    users = select(User).where(User.username == body.username)
    while True:
        candidate = session.execute(
            users.with_only_columns(User.id, User.password_hash)
        ).one_or_none()
        session.rollback()
        valid = verify(
            body.password, candidate.password_hash if candidate else DUMMY_PASSWORD_HASH
        )

        # Acquire the database write lock only after PBKDF2 completes.
        attempt = (
            _lock_login_attempt(session, username_hash) if limit and cooldown else None
        )
        user = session.scalar(users.with_for_update())
        current = (user.id, user.password_hash) if user else None
        if candidate == current:
            break
        session.rollback()

    instant = now()
    if attempt and attempt.locked_until and attempt.locked_until <= instant:
        attempt.failure_count, attempt.locked_until = 0, None
    if (attempt and attempt.locked_until) or not user or not user.enabled or not valid:
        if attempt and not attempt.locked_until:
            attempt.failure_count += 1
            if attempt.failure_count >= limit:
                attempt.locked_until = (
                    datetime.fromisoformat(instant) + timedelta(seconds=cooldown)
                ).isoformat()
        user_id = user.id if user else None
        _audit_auth(
            session, "login", "failure", instant, user_id, user_id or username_hash
        )
        session.commit()
        error(401, "账号或密码错误")

    if attempt:
        attempt.failure_count, attempt.locked_until = 0, None
    token, csrf = secrets.token_urlsafe(32), secrets.token_hex(24)
    session.add(
        LoginSession(
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            user_id=user.id,
            csrf=csrf,
            expires_at=(datetime.fromisoformat(instant) + SESSION_LIFETIME).isoformat(),
            last_activity_at=instant,
        )
    )
    _audit_auth(session, "login", "success", instant, user.id, user.id)
    session.commit()
    response.set_cookie(
        "session",
        token,
        httponly=True,
        samesite="strict",
        max_age=int(SESSION_LIFETIME.total_seconds()),
        secure=os.getenv("COOKIE_SECURE", "0") == "1",
    )
    return {
        "csrf_token": csrf,
        "user": {"id": user.id, "name": user.name, "role": user.role},
    }


@router.get("/api/v1/me")
def me(principal: Annotated[tuple[User, LoginSession], Depends(_authenticate_cookie)]):
    user, login = principal
    return {
        "id": user.id,
        "name": user.name,
        "role": user.role,
        "csrf_token": login.csrf,
    }


@router.post("/api/v1/auth/logout")
def logout(
    response: Response,
    principal: Annotated[tuple[User, LoginSession], Depends(_authenticate_cookie)],
    session: Annotated[Session, Depends(get_session)],
):
    user, login = principal
    removed = session.execute(
        delete(LoginSession).where(LoginSession.token_hash == login.token_hash)
    )
    if not removed.rowcount:
        error(401, "请重新登录")
    _audit_auth(session, "logout", "success", now(), user.id, user.id)
    session.commit()
    response.delete_cookie("session")
    return {"ok": True}
