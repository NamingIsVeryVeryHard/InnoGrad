"""Request authentication, active supervision and object access."""

import json
import hashlib
import hmac
import secrets

from datetime import datetime, timedelta, timezone
import os
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import and_, select

from .db import Idempotency, Audit, LoginSession, Submission, Supervision, User, now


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


def error(code, message):
    raise HTTPException(code, message)


def find_login(session, token):
    return session.get(LoginSession, hashlib.sha256(token.encode()).hexdigest()) if token else None


def login_user(session, login):
    if login is None or login.expires_at <= now():
        error(401, "请重新登录")
    user = session.get(User, login.user_id)
    if user is None or not user.enabled:
        error(401, "账号不可用")
    return user


def authenticated(request: Request, session=Depends(get_session)):
    login = find_login(session, request.cookies.get("session"))
    user = login_user(session, login)
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if not hmac.compare_digest(request.headers.get("X-CSRF-Token", ""), login.csrf):
            error(403, "请求校验失败，请重新登录")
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


@router.post("/api/v1/auth/login")
def login(
    body: Login, request: Request, response: Response, session=Depends(get_session)
):
    origin = request.headers.get("origin")
    if origin and origin != str(request.base_url).rstrip("/"):
        error(403, "登录来源不允许")
    user = session.scalar(select(User).where(User.username == body.username))
    dummy = "0" * 32 + "$" + "0" * 64
    valid = verify(body.password, user.password_hash if user else dummy)
    if not user or not user.enabled or not valid:
        error(401, "账号或密码错误")
    token, csrf = secrets.token_urlsafe(32), secrets.token_hex(24)
    session.add(
        LoginSession(
            token_hash=hashlib.sha256(token.encode()).hexdigest(),
            user_id=user.id,
            csrf=csrf,
            expires_at=(datetime.now(timezone.utc) + timedelta(hours=8)).isoformat(),
        )
    )
    audit(session, user, "login", user.id)
    session.commit()
    response.set_cookie(
        "session",
        token,
        httponly=True,
        samesite="strict",
        max_age=28800,
        secure=os.getenv("COOKIE_SECURE", "0") == "1",
    )
    return {
        "csrf_token": csrf,
        "user": {"id": user.id, "name": user.name, "role": user.role},
    }


@router.get("/api/v1/me")
def me(request: Request, user=Depends(authenticated), session=Depends(get_session)):
    login = find_login(session, request.cookies["session"])
    return {
        "id": user.id,
        "name": user.name,
        "role": user.role,
        "csrf_token": login.csrf,
    }


@router.post("/api/v1/auth/logout")
def logout(
    request: Request,
    response: Response,
    user=Depends(authenticated),
    session=Depends(get_session),
):
    login = find_login(session, request.cookies["session"])
    session.delete(login)
    session.commit()
    response.delete_cookie("session")
    return {"ok": True}
