"""Bearer authentication for the MCP resource and browser-managed personal tokens."""

import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta
from threading import Lock
from time import monotonic, time
from typing import Annotated, Literal, Never
from urllib.parse import quote, urlsplit
from uuid import uuid4

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPublicKey
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import BigInteger, ForeignKey, String, delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Mapped, Session, mapped_column

from ..access import authenticated, find_login, get_session, login_user
from ..db import Audit, Base, LoginSession, User, now

_METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"
_TOKEN_PATH = "/api/v1/mcp/tokens"
_TOKEN_PREFIX = "mcp_"
_TOKEN_LIFETIME = timedelta(minutes=15)
_ALGORITHM = "RS256"
_CLIENT_PATTERN = r"[A-Za-z0-9._~:/-]{1,128}"
_SCOPES = frozenset({"read", "write"})
_READ = frozenset({"read"})
_ROLE_SCOPES = {
    "manager": _SCOPES,
    "teacher": _SCOPES,
    "student": _SCOPES,
    "operator": _READ,
}
_JWKS_TTL = 60
_JWKS_TIMEOUT = 3
_MAX_JWKS_BYTES = 65536


@dataclass(frozen=True)
class Principal:
    user: User
    client_id: str
    scopes: frozenset[str]


class McpPersonalToken(Base):
    __tablename__ = "mcp_personal_tokens"

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    login_hash: Mapped[str] = mapped_column(
        ForeignKey("login_sessions.token_hash", ondelete="CASCADE"), index=True
    )
    client_id: Mapped[str] = mapped_column(String(128))
    resource: Mapped[str] = mapped_column(String(512))
    user_role: Mapped[str] = mapped_column(String(30))
    scope: Mapped[str] = mapped_column(String(10))
    expires_at: Mapped[str] = mapped_column(String(40))


class McpSubjectMapping(Base):
    """Only a trusted provisioner may enable a verified issuer/subject binding."""

    __tablename__ = "mcp_subject_mappings"

    issuer: Mapped[str] = mapped_column(String(255), primary_key=True)
    subject: Mapped[str] = mapped_column(String(255), primary_key=True)
    user_id: Mapped[str] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    user_role: Mapped[str] = mapped_column(String(30))
    enabled: Mapped[bool] = mapped_column(default=False)
    allow_write: Mapped[bool] = mapped_column(default=False)
    # Rebinding a subject or restoring a grant must not revive older tokens.
    tokens_valid_after: Mapped[int] = mapped_column(
        BigInteger, default=lambda: int(time()), onupdate=lambda: int(time())
    )


@dataclass(frozen=True)
class _OAuth:
    issuer: str
    audience: str
    jwks_url: str
    client_ids: frozenset[str]


def _https_url(value: str, *, allow_query: bool = False) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "https"
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and (parsed.port is None or parsed.port > 0)
            and (allow_query or "?" not in value)
            and "#" not in value
            and not any(char.isspace() or char in '\\"' for char in value)
        )
    except ValueError:
        return False


def _oauth() -> _OAuth | None:
    issuer = os.getenv("MCP_OAUTH_ISSUER", "").strip()
    audience = os.getenv("MCP_OAUTH_AUDIENCE", "").strip()
    jwks_url = os.getenv("MCP_OAUTH_JWKS_URL", "").strip()
    clients = os.getenv("MCP_OAUTH_CLIENT_IDS", "").strip()
    if not any((issuer, audience, jwks_url, clients)):
        return None

    client_ids = frozenset(part.strip() for part in clients.split(","))
    if (
        len(issuer) > 255
        or not _https_url(issuer)
        or not audience
        or not _https_url(jwks_url, allow_query=True)
        or not all(re.fullmatch(_CLIENT_PATTERN, client) for client in client_ids)
    ):
        raise ValueError(
            "Configure MCP_OAUTH_ISSUER, MCP_OAUTH_AUDIENCE, "
            "MCP_OAUTH_JWKS_URL and MCP_OAUTH_CLIENT_IDS together"
        )
    return _OAuth(issuer, audience, jwks_url, client_ids)


def _base_url(base_url: str) -> str:
    configured = os.getenv("MCP_PUBLIC_BASE_URL", "").strip()
    if configured and (not _https_url(configured) or len(configured) > 508):
        raise ValueError("MCP_PUBLIC_BASE_URL must be an HTTPS base URL")
    return (configured or base_url).rstrip("/")


def validate_settings() -> None:
    """Run once during application startup to catch partial OAuth configuration."""
    _oauth()
    _base_url("")


def challenge(base_url: str) -> str:
    url = quote(_base_url(base_url) + _METADATA_PATH, safe=":/[]%-._~")
    return f'Bearer resource_metadata="{url}", scope="read"'


def _unauthorized(base_url: str, *, invalid: bool = True) -> Never:
    header = challenge(base_url)
    if invalid:
        header += ', error="invalid_token"'
    raise HTTPException(
        401, "需要有效的 MCP 访问令牌", headers={"WWW-Authenticate": header}
    )


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _parse_scope(scope: str) -> frozenset[str]:
    scopes = frozenset(scope.split(" "))
    if "read" not in scopes or not scopes <= _SCOPES:
        raise ValueError("Expected read or read write")
    return scopes


class _Jwks(BaseModel):
    model_config = ConfigDict(strict=True)
    keys: list[dict[str, object]] = Field(max_length=64)


@dataclass(frozen=True)
class _CachedKeys:
    url: str
    expires_at: float
    keys: dict[str, RSAPublicKey]


_key_lock = Lock()
_cached_keys: _CachedKeys | None = None


def _fetch_keys(url: str) -> dict[str, RSAPublicKey]:
    data = bytearray()
    deadline = monotonic() + _JWKS_TIMEOUT
    with (
        httpx.Client(
            trust_env=False, follow_redirects=False, timeout=_JWKS_TIMEOUT
        ) as client,
        client.stream("GET", url, headers={"Accept-Encoding": "identity"}) as response,
    ):
        response.raise_for_status()
        if response.headers.get("Content-Encoding", "identity") != "identity":
            raise ValueError("Unexpected JWKS content encoding")
        for chunk in response.iter_raw():
            if monotonic() >= deadline or len(data) + len(chunk) > _MAX_JWKS_BYTES:
                raise ValueError("JWKS response exceeded its time or size limit")
            data.extend(chunk)

    keys: dict[str, RSAPublicKey] = {}
    for item in _Jwks.model_validate_json(data).keys:
        if (
            item.get("kty") != "RSA"
            or item.get("alg", _ALGORITHM) != _ALGORITHM
            or item.get("use", "sig") != "sig"
            or item.get("key_ops", ["verify"]) != ["verify"]
        ):
            continue
        kid = item.get("kid")
        modulus, exponent = item.get("n"), item.get("e")
        if (
            not isinstance(kid, str)
            or not 0 < len(kid) <= 255
            or kid in keys
            or not isinstance(modulus, str)
            or not isinstance(exponent, str)
        ):
            raise ValueError("Invalid or duplicate RSA signing key")
        key: object = jwt.PyJWK.from_dict(
            {"kty": "RSA", "n": modulus, "e": exponent}, algorithm=_ALGORITHM
        ).key
        if not isinstance(key, RSAPublicKey) or key.key_size < 2048:
            raise ValueError("Invalid RSA signing key")
        keys[kid] = key
    return keys


def _signing_keys(url: str) -> dict[str, RSAPublicKey]:
    global _cached_keys
    with _key_lock:
        if (
            _cached_keys is None
            or _cached_keys.url != url
            or _cached_keys.expires_at <= monotonic()
        ):
            # Refresh on a fixed interval so unknown key IDs cannot trigger downloads.
            try:
                keys = _fetch_keys(url)
                ttl = _JWKS_TTL
            except (httpx.HTTPError, httpx.InvalidURL, jwt.PyJWTError, ValueError):
                keys = {}
                ttl = _JWKS_TIMEOUT
            _cached_keys = _CachedKeys(url, monotonic() + ttl, keys)
        return _cached_keys.keys


class _AccessClaims(BaseModel):
    model_config = ConfigDict(strict=True)

    iss: str
    aud: str | list[str]
    sub: str = Field(min_length=1, max_length=255, pattern=r"^[^\x00-\x1f\x7f]+$")
    client_id: str = Field(pattern=rf"^{_CLIENT_PATTERN}$")
    jti: str = Field(min_length=1)
    scope: str
    exp: int
    iat: int
    nbf: int | None = None


def _verify_external(token: str, oauth: _OAuth) -> tuple[_AccessClaims, frozenset[str]]:
    header: dict[str, object] = jwt.get_unverified_header(token)
    kid = header.get("kid")
    if (
        header.get("alg") != _ALGORITHM
        or header.get("typ") not in ("at+jwt", "application/at+jwt")
        or any(name in header for name in ("crit", "jku", "jwk", "x5u"))
        or not isinstance(kid, str)
        or not 0 < len(kid) <= 255
    ):
        raise ValueError("Invalid access token header")
    key = _signing_keys(oauth.jwks_url).get(kid)
    if key is None:
        raise ValueError("Unknown signing key")
    payload: dict[str, object] = jwt.decode(
        token,
        key=key,
        algorithms=[_ALGORITHM],
        issuer=oauth.issuer,
        audience=oauth.audience,
        options={
            "require": ["iss", "aud", "sub", "exp", "iat", "jti", "scope", "client_id"]
        },
    )
    claims = _AccessClaims.model_validate(payload)
    if (
        claims.iss != oauth.issuer
        or claims.aud not in (oauth.audience, [oauth.audience])
        or claims.client_id not in oauth.client_ids
        or claims.sub in oauth.client_ids
        or claims.exp <= claims.iat
        or "cnf" in payload
    ):
        raise ValueError("Invalid access token claims")
    return claims, _parse_scope(claims.scope)


def _authenticate_external(
    session: Session, token: str, oauth: _OAuth, base_url: str
) -> Principal:
    try:
        claims, scopes = _verify_external(token, oauth)
    except (jwt.PyJWTError, ValueError, OverflowError, TypeError, RecursionError):
        _unauthorized(base_url)

    row = session.execute(
        select(McpSubjectMapping, User)
        .join(User, User.id == McpSubjectMapping.user_id)
        .where(
            McpSubjectMapping.issuer == claims.iss,
            McpSubjectMapping.subject == claims.sub,
            McpSubjectMapping.enabled.is_(True),
            McpSubjectMapping.tokens_valid_after < claims.iat,
            User.enabled == 1,
            User.role == McpSubjectMapping.user_role,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        _unauthorized(base_url)
    mapping, user = row
    permitted = _ROLE_SCOPES.get(user.role, frozenset())
    if not mapping.allow_write:
        permitted &= _READ
    scopes &= permitted
    if not scopes:
        _unauthorized(base_url)
    return Principal(user, claims.client_id, scopes)


def _authenticate_personal(session: Session, token: str, base_url: str) -> Principal:
    if not re.fullmatch(r"mcp_[A-Za-z0-9_-]{43}", token):
        _unauthorized(base_url)

    row = session.execute(
        select(McpPersonalToken, LoginSession, User)
        .join(LoginSession, LoginSession.token_hash == McpPersonalToken.login_hash)
        .join(User, User.id == LoginSession.user_id)
        .where(
            McpPersonalToken.token_hash == _digest(token),
            McpPersonalToken.resource == _base_url(base_url) + "/mcp",
            McpPersonalToken.expires_at > now(),
            User.role == McpPersonalToken.user_role,
        )
        .execution_options(populate_existing=True)
    ).one_or_none()
    if row is None:
        _unauthorized(base_url)
    grant, login, _ = row
    try:
        user = login_user(session, login)
        scopes = _parse_scope(grant.scope)
    except (HTTPException, ValueError):
        _unauthorized(base_url)
    if not scopes <= _ROLE_SCOPES.get(user.role, frozenset()):
        _unauthorized(base_url)
    return Principal(user, grant.client_id, scopes)


def authenticate(session: Session, token: str | None, base_url: str) -> Principal:
    """Authenticate a bearer token before starting any MCP database writes."""
    if not token:
        _unauthorized(base_url, invalid=False)
    if len(token) > 8192 or token.startswith("turn_"):
        _unauthorized(base_url)
    oauth = _oauth()
    if oauth is None:
        return _authenticate_personal(session, token, base_url)
    if token.startswith(_TOKEN_PREFIX):
        _unauthorized(base_url)
    return _authenticate_external(session, token, oauth, base_url)


class _TokenRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    client_id: str = Field(pattern=rf"^{_CLIENT_PATTERN}$")
    scopes: list[Literal["read", "write"]] = Field(min_length=1, max_length=2)


router = APIRouter()


@router.get(_METADATA_PATH)
def protected_resource(request: Request) -> dict[str, str | list[str]]:
    metadata: dict[str, str | list[str]] = {
        "resource": _base_url(str(request.base_url)) + "/mcp",
        "scopes_supported": sorted(_SCOPES),
        "bearer_methods_supported": ["header"],
    }
    oauth = _oauth()
    if oauth is not None:
        metadata["authorization_servers"] = [oauth.issuer]
    return metadata


@router.post(_TOKEN_PATH)
def issue_token(
    body: _TokenRequest,
    request: Request,
    response: Response,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> dict[str, str | int]:
    if _oauth() is not None:
        raise HTTPException(403, "请使用学校授权服务器获取 MCP 访问令牌")
    scopes = frozenset(body.scopes)
    if "read" not in scopes or len(scopes) != len(body.scopes):
        raise HTTPException(422, "write 需要同时授予 read，权限不得重复")
    if not scopes <= _ROLE_SCOPES.get(user.role, frozenset()):
        raise HTTPException(403, "账号没有申请的 MCP 权限")

    login = find_login(session, request.cookies.get("session"))
    issued_at = datetime.fromisoformat(now())
    expiry = min(issued_at + _TOKEN_LIFETIME, datetime.fromisoformat(login.expires_at))
    token = _TOKEN_PREFIX + secrets.token_urlsafe(32)
    token_id = str(uuid4())
    login_hash = login.token_hash
    scope = " ".join(sorted(scopes))
    session.add(
        McpPersonalToken(
            id=token_id,
            token_hash=_digest(token),
            login_hash=login_hash,
            client_id=body.client_id,
            resource=_base_url(str(request.base_url)) + "/mcp",
            user_role=user.role,
            scope=scope,
            expires_at=expiry.isoformat(),
        )
    )
    session.add(Audit(actor_id=user.id, action="mcp_token_issue", object_id=token_id))
    try:
        session.commit()
    except IntegrityError:
        session.rollback()
        if session.get(LoginSession, login_hash) is None:
            raise HTTPException(401, "请重新登录") from None
        raise
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return {
        "access_token": token,
        "token_type": "Bearer",
        "token_id": token_id,
        "scope": scope,
        "expires_in": int((expiry - issued_at).total_seconds()),
    }


@router.delete(_TOKEN_PATH + "/{token_id}", status_code=204)
def revoke_token(
    token_id: str,
    user: Annotated[User, Depends(authenticated)],
    session: Annotated[Session, Depends(get_session)],
) -> None:
    removed = session.scalar(
        delete(McpPersonalToken)
        .where(
            McpPersonalToken.id == token_id,
            McpPersonalToken.login_hash.in_(
                select(LoginSession.token_hash).where(LoginSession.user_id == user.id)
            ),
        )
        .returning(McpPersonalToken.id)
    )
    if removed is None:
        raise HTTPException(404, "MCP 访问令牌不存在")
    session.add(Audit(actor_id=user.id, action="mcp_token_revoke", object_id=removed))
    session.commit()
