"""Exercise the browser token endpoints and bearer verification against a test DB."""

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from time import time

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient
from jwt.algorithms import RSAAlgorithm
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app import access
from app.db import Audit, LoginSession
from app.mcp import auth
from app.mcp.auth import McpPersonalToken, McpSubjectMapping, authenticate, challenge

AppEnv = tuple[FastAPI, dict[str, httpx.Client], dict[str, str]]
BASE = "http://testserver"
TOKENS = "/api/v1/mcp/tokens"
METADATA = "/.well-known/oauth-protected-resource/mcp"
SCOPES = ["read", "write"]
PI = {"client_id": "pi", "scopes": SCOPES}
PUBLIC = "https://grad.example.edu/innograd"
ISSUER = "https://accounts.example.edu"
JWKS = ISSUER + "/keys"
AUDIENCE = PUBLIC + "/mcp"
OAUTH = {
    "MCP_PUBLIC_BASE_URL": PUBLIC,
    "MCP_OAUTH_ISSUER": ISSUER,
    "MCP_OAUTH_AUDIENCE": AUDIENCE,
    "MCP_OAUTH_JWKS_URL": JWKS,
    "MCP_OAUTH_CLIENT_IDS": "pi, campus",
}


@pytest.fixture(autouse=True)
def isolated_auth(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in OAUTH:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(auth, "_cached_keys", None)


@pytest.fixture
def auth_env(app_env: AppEnv) -> AppEnv:
    seeded, signed_in, ids = app_env
    app = FastAPI()
    app.state.sessions = seeded.state.sessions
    app.include_router(access.router)
    app.include_router(auth.router)
    clients: dict[str, httpx.Client] = {
        name: TestClient(
            app,
            cookies=client.cookies,
            headers={"X-CSRF-Token": client.headers["X-CSRF-Token"]},
        )
        for name, client in signed_in.items()
    }
    clients["anonymous"] = TestClient(app)
    return app, clients, ids


class Issued(BaseModel):
    access_token: str
    token_id: str
    token_type: str
    scope: str
    expires_in: int


def issue(client: httpx.Client) -> Issued:
    response = client.post(TOKENS, json=PI)
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    return Issued.model_validate_json(response.content)


def denied(session: Session, token: str | None, base: str = BASE) -> None:
    with pytest.raises(HTTPException) as failure:
        authenticate(session, token, base)
    error = failure.value
    assert error.status_code == 401
    assert error.headers
    header = error.headers["WWW-Authenticate"]
    assert header.startswith(challenge(base))
    assert ('error="invalid_token"' in header) == bool(token)


def test_pi_token_is_distinct_and_bound_to_resource_and_login(auth_env: AppEnv) -> None:
    app, clients, ids = auth_env
    client = clients["teacher"]
    assert client.get(METADATA).json() == {
        "resource": BASE + "/mcp",
        "scopes_supported": SCOPES,
        "bearer_methods_supported": ["header"],
    }
    assert (
        challenge(BASE + "/")
        == f'Bearer resource_metadata="{BASE}{METADATA}", scope="read"'
    )
    issued = issue(client)
    assert issued.token_type == "Bearer"
    assert issued.scope == "read write"
    assert issued.expires_in == 900
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions() as session:
        stored = session.get(McpPersonalToken, issued.token_id)
        assert stored
        assert (
            stored.token_hash
            == hashlib.sha256(issued.access_token.encode()).hexdigest()
        )
        cookie = client.cookies["session"]
        assert stored.login_hash == hashlib.sha256(cookie.encode()).hexdigest()
        principal = authenticate(session, issued.access_token, BASE + "/")
        assert principal.user.id == ids["teacher"]
        assert principal.client_id == "pi"
        assert principal.scopes == frozenset(SCOPES)
        for token in (None, cookie, "turn_" + cookie, "mcp_" + cookie):
            denied(session, token)
        denied(session, issued.access_token, "https://other.example.edu")
    assert client.post("/api/v1/auth/logout").status_code == 200
    with sessions() as session:
        assert session.get(McpPersonalToken, issued.token_id) is None
        denied(session, issued.access_token)


def test_issue_and_revoke_require_own_cookie_and_csrf(auth_env: AppEnv) -> None:
    app, clients, ids = auth_env
    client, other = clients["student1"], clients["student2"]
    issued = issue(client)
    path = f"{TOKENS}/{issued.token_id}"
    anonymous = clients["anonymous"]
    anonymous.headers["Authorization"] = "Bearer " + issued.access_token
    assert anonymous.post(TOKENS, json=PI).status_code == 401
    assert anonymous.delete(path).status_code == 401
    wrong = {"X-CSRF-Token": other.headers["X-CSRF-Token"]}
    assert client.post(TOKENS, json=PI, headers=wrong).status_code == 403
    assert client.delete(path, headers=wrong).status_code == 403
    assert other.delete(path).status_code == 404
    sibling = issue(client)
    assert client.delete(path).status_code == 204
    assert client.delete(path).status_code == 404
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions() as session:
        denied(session, issued.access_token)
        assert (
            authenticate(session, sibling.access_token, BASE).user.id == ids["student1"]
        )
        records = session.scalars(
            select(Audit).where(Audit.object_id == issued.token_id)
        )
        assert {(record.action, record.actor_id) for record in records} == {
            ("mcp_token_issue", ids["student1"]),
            ("mcp_token_revoke", ids["student1"]),
        }


def test_requested_scopes_cannot_exceed_role(auth_env: AppEnv) -> None:
    app, clients, _ = auth_env
    for body in (
        dict(PI, scopes=[]),
        dict(PI, scopes=["write"]),
        dict(PI, scopes=["read", "read"]),
        dict(PI, scopes=["read", "admin"]),
        dict(PI, client_id=""),
        dict(PI, user_id="manager"),
    ):
        assert clients["manager"].post(TOKENS, json=body).status_code == 422
    operator = clients["operator"]
    assert operator.post(TOKENS, json=PI).status_code == 403
    response = operator.post(TOKENS, json=dict(PI, scopes=["read"]))
    assert response.status_code == 200
    issued = Issued.model_validate_json(response.content)
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions() as session:
        assert authenticate(session, issued.access_token, BASE).scopes == {"read"}


def test_access_rechecks_current_login_account_role_and_expiry(
    auth_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, ids = auth_env
    token = issue(clients["teacher"]).access_token
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions.begin() as session:
        user = authenticate(session, token, BASE).user
        user.enabled = 0
        denied(session, token)
        user.enabled = 1
        user.role = "manager"
        denied(session, token)
        user.role = "teacher"
        login = session.scalar(
            select(LoginSession).where(LoginSession.user_id == ids["teacher"])
        )
        assert login
        now = datetime.now(UTC)
        login.last_activity_at = (now - timedelta(minutes=2)).isoformat()
        monkeypatch.setenv("AUTH_IDLE_SECONDS", "60")
        denied(session, token)
        login.last_activity_at = now.isoformat()
        assert authenticate(session, token, BASE).user.id == ids["teacher"]
        monkeypatch.setattr(auth, "now", (now + timedelta(minutes=15)).isoformat)
        denied(session, token)


def configure_oauth(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in OAUTH.items():
        monkeypatch.setenv(name, value)


def test_partial_or_unsafe_oauth_settings_are_rejected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auth.validate_settings()
    monkeypatch.setenv("MCP_OAUTH_ISSUER", ISSUER)
    with pytest.raises(ValueError):
        auth.validate_settings()
    configure_oauth(monkeypatch)
    auth.validate_settings()
    for name, value in (
        ("MCP_OAUTH_ISSUER", "http://accounts.example.edu"),
        ("MCP_OAUTH_ISSUER", "https://accounts.example.edu?x"),
        ("MCP_OAUTH_AUDIENCE", ""),
        ("MCP_OAUTH_JWKS_URL", "http://accounts.example.edu/keys"),
        ("MCP_OAUTH_JWKS_URL", "https://user@accounts.example.edu/keys"),
        ("MCP_OAUTH_CLIENT_IDS", "*"),
        ("MCP_OAUTH_CLIENT_IDS", ""),
        ("MCP_PUBLIC_BASE_URL", "http://grad.example.edu"),
    ):
        with monkeypatch.context() as context:
            context.setenv(name, value)
            with pytest.raises(ValueError):
                auth.validate_settings()


def test_external_discovery_and_no_local_fallback(
    auth_env: AppEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, clients, _ = auth_env
    client = clients["manager"]
    issued = issue(client)
    configure_oauth(monkeypatch)
    assert client.get(METADATA).json() == {
        "resource": AUDIENCE,
        "authorization_servers": [ISSUER],
        "scopes_supported": SCOPES,
        "bearer_methods_supported": ["header"],
    }
    assert (
        challenge(BASE)
        == f'Bearer resource_metadata="{PUBLIC}{METADATA}", scope="read"'
    )
    assert client.post(TOKENS, json=PI).status_code == 403
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions() as session:
        denied(session, issued.access_token)
        denied(session, client.cookies["session"])
        denied(session, "turn_local")


@pytest.fixture(scope="module")
def signing_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


@dataclass
class University:
    key: rsa.RSAPrivateKey
    issued_at: int
    jwks: bytes
    requests: int = 0
    status: int = 200

    def token(
        self,
        *,
        kid: str = "university",
        typ: str = "at+jwt",
        **overrides: object,
    ) -> str:
        claims: dict[str, object] = {
            "iss": ISSUER,
            "aud": AUDIENCE,
            "iat": self.issued_at,
            "exp": self.issued_at + 300,
            "sub": "member-42",
            "jti": "ticket-1",
            "client_id": "campus",
            "scope": "read write",
            **overrides,
        }
        return jwt.encode(
            claims, self.key, algorithm="RS256", headers={"kid": kid, "typ": typ}
        )

    def binding(self, user_id: str) -> McpSubjectMapping:
        return McpSubjectMapping(
            issuer=ISSUER,
            subject="member-42",
            user_id=user_id,
            user_role="student",
            enabled=True,
            allow_write=True,
            tokens_valid_after=self.issued_at - 1,
        )


@pytest.fixture
def university(
    monkeypatch: pytest.MonkeyPatch, signing_key: rsa.RSAPrivateKey
) -> University:
    configure_oauth(monkeypatch)
    jwk: dict[str, object] = RSAAlgorithm.to_jwk(signing_key.public_key(), as_dict=True)
    jwk.update({"kid": "university", "use": "sig", "alg": "RS256"})
    university = University(
        signing_key, int(time()) - 2, json.dumps({"keys": [jwk]}).encode()
    )

    def handle(
        _transport: httpx.HTTPTransport, request: httpx.Request
    ) -> httpx.Response:
        assert request.method == "GET"
        assert str(request.url) == JWKS
        assert "Authorization" not in request.headers
        assert "Cookie" not in request.headers
        university.requests += 1
        return httpx.Response(
            university.status,
            headers={"Location": "https://elsewhere.example.edu/keys"},
            stream=httpx.ByteStream(university.jwks),
        )

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return university


def test_verified_mapping_and_live_revocation(
    app_env: AppEnv, university: University
) -> None:
    app, _, ids = app_env
    sessions: sessionmaker[Session] = app.state.sessions
    token = university.token()
    with sessions.begin() as session:
        denied(session, university.token(sub=ids["student1"]))
        denied(session, university.token(sub="student1"))
        denied(session, token)
        mapping = university.binding(ids["student1"])
        mapping.allow_write = False
        session.add(mapping)
        principal = authenticate(session, token, BASE)
        assert principal.user.id == ids["student1"]
        assert principal.client_id == "campus"
        assert principal.scopes == {"read"}
        mapping.enabled = False
        denied(session, token)
        mapping.enabled = True
        mapping.user_id = ids["student2"]
        denied(session, token)
        assert mapping.tokens_valid_after >= university.issued_at
    assert university.requests == 1


def test_only_access_tokens_for_this_resource_and_client_are_accepted(
    app_env: AppEnv, university: University
) -> None:
    app, _, ids = app_env
    sessions: sessionmaker[Session] = app.state.sessions
    with sessions.begin() as session:
        session.add(university.binding(ids["student1"]))
        principal = authenticate(session, university.token(), BASE)
        assert principal.scopes == frozenset(SCOPES)
        assert authenticate(session, university.token(scope="read"), BASE).scopes == {
            "read"
        }
        for invalid in (
            university.token(iss=ISSUER + "/other"),
            university.token(aud="other"),
            university.token(aud=[AUDIENCE, "other"]),
            university.token(client_id="camp"),
            university.token(client_id=None),
            university.token(scope="write"),
            university.token(scope="read admin"),
            university.token(scope=["read"]),
            university.token(exp=university.issued_at - 1),
            university.token(iat=university.issued_at + 60),
            university.token(nbf=university.issued_at + 60),
            university.token(iat=university.issued_at - 1),
            university.token(kid="unregistered"),
            university.token(typ="JWT"),
            university.token(cnf={"jkt": "sender-bound"}),
        ):
            denied(session, invalid)
        principal.user.enabled = 0
        denied(session, university.token())
        principal.user.enabled = 1
        principal.user.role = "manager"
        denied(session, university.token())
    assert university.requests == 1


def test_invalid_signatures_and_jwks_refresh_fail_closed(
    app_env: AppEnv, university: University, monkeypatch: pytest.MonkeyPatch
) -> None:
    app, _, ids = app_env
    sessions: sessionmaker[Session] = app.state.sessions
    clock = 100.0
    monkeypatch.setattr(auth, "monotonic", lambda: clock)
    token = university.token()
    with sessions.begin() as session:
        session.add(university.binding(ids["student1"]))
        forged = jwt.encode(
            {},
            "a" * 32,
            algorithm="HS256",
            headers={"typ": "at+jwt", "kid": "university"},
        )
        denied(session, forged)
        assert university.requests == 0
        university.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        denied(session, university.token())
        assert authenticate(session, token, BASE).user.id == ids["student1"]
        assert university.requests == 1
        clock += 61
        university.status = 302
        denied(session, token)
        assert university.requests == 2
        clock += 4
        university.status = 200
        university.jwks = b"x" * 65537
        denied(session, token)
        assert university.requests == 3
