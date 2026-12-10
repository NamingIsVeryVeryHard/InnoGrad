import hashlib
import json
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app import access
from app.db import User
from app.main import create_app

START = datetime(2040, 1, 1, 12, 0, 0, 123456, tzinfo=UTC)
LOGIN = "/api/v1/auth/login"
LOGOUT = "/api/v1/auth/logout"
SUBMISSIONS = "/api/v1/submissions"
PASSWORD = "synthetic-auth-test-password"


@pytest.fixture
def clock(monkeypatch):
    def set_time(seconds):
        instant = (START + timedelta(seconds=seconds)).isoformat()
        monkeypatch.setattr(access, "now", lambda: instant)
        return instant

    set_time(0)
    return set_time


@pytest.fixture
def auth_env(monkeypatch, clock, request):
    monkeypatch.setenv("AUTH_FAILURE_LIMIT", "3")
    monkeypatch.setenv("AUTH_COOLDOWN_SECONDS", "60")
    monkeypatch.setenv("AUTH_IDLE_SECONDS", "10")
    monkeypatch.setenv("AUTH_ACTIVITY_ROUTES", f"POST {SUBMISSIONS}")
    app, clients, ids = request.getfixturevalue("app_env")
    with app.state.sessions.begin() as session:
        session.get(User, ids["student1"]).password_hash = access.password_hash(
            PASSWORD
        )
    return app, clients, ids


def sign_in(client, username, password):
    return client.post(LOGIN, json={"username": username, "password": password})


def read_rows(app, query, parameters=()):
    with closing(sqlite3.connect(app.state.engine.url.database)) as connection:
        connection.row_factory = sqlite3.Row
        return [dict(row) for row in connection.execute(query, parameters)]


def test_incomplete_lockout_policy_fails_at_startup(monkeypatch, tmp_path):
    monkeypatch.setenv("AUTH_FAILURE_LIMIT", "3")
    monkeypatch.delenv("AUTH_COOLDOWN_SECONDS", raising=False)
    with pytest.raises(ValueError, match="AUTH_COOLDOWN_SECONDS"):
        create_app(f"sqlite:///{tmp_path / 'invalid.db'}", tmp_path / "files")


def test_unconfigured_policy_preserves_absolute_lifetime_and_audit(
    monkeypatch, clock, request
):
    for name in (
        "AUTH_IDLE_SECONDS",
        "AUTH_ACTIVITY_ROUTES",
        "AUTH_FAILURE_LIMIT",
        "AUTH_COOLDOWN_SECONDS",
    ):
        monkeypatch.delenv(name, raising=False)
    app, clients, _ = request.getfixturevalue("app_env")
    client = clients["student1"]
    clock(28799)
    assert client.get("/api/v1/me").status_code == 200
    assert sign_in(TestClient(app), "missing", "incorrect").status_code == 401
    assert read_rows(
        app, "SELECT actor_id,result FROM audit_logs WHERE result='failure'"
    ) == [{"actor_id": None, "result": "failure"}]
    clock(28800)
    assert client.get("/api/v1/me").status_code == 401


def test_default_threshold_is_ten(monkeypatch, clock, request):
    monkeypatch.delenv("AUTH_FAILURE_LIMIT", raising=False)
    monkeypatch.setenv("AUTH_COOLDOWN_SECONDS", "60")
    app, _, ids = request.getfixturevalue("app_env")
    with app.state.sessions.begin() as session:
        session.get(User, ids["student1"]).password_hash = access.password_hash(
            PASSWORD
        )
    client = TestClient(app)
    for _ in range(9):
        assert sign_in(client, "student1", "incorrect").status_code == 401
    assert sign_in(client, "student1", PASSWORD).status_code == 200
    for _ in range(10):
        assert sign_in(client, "student1", "incorrect").status_code == 401
    assert sign_in(client, "student1", PASSWORD).status_code == 401
    clock(60)
    assert sign_in(client, "student1", PASSWORD).status_code == 200


def test_failure_limit_and_reset(auth_env, clock):
    app, _, _ = auth_env
    client = TestClient(app)
    for _ in range(3):
        known = sign_in(client, "student1", "incorrect")
        unknown = sign_in(client, "absent", "incorrect")
        assert known.status_code == unknown.status_code == 401
        assert (known.content, known.headers) == (unknown.content, unknown.headers)
    clock(59)
    locked = sign_in(client, "student1", PASSWORD)
    unknown = sign_in(client, "absent", PASSWORD)
    assert locked.status_code == unknown.status_code == 401
    assert (locked.content, locked.headers) == (unknown.content, unknown.headers)
    clock(60)
    assert sign_in(client, "student1", "incorrect").status_code == 401
    assert sign_in(client, "student1", PASSWORD).status_code == 200
    for _ in range(2):
        assert sign_in(client, "student1", "incorrect").status_code == 401
    assert sign_in(client, "student1", PASSWORD).status_code == 200


def test_concurrent_failures_reach_limit(auth_env):
    app, _, ids = auth_env
    barrier = Barrier(3)

    def fail_login(_):
        with TestClient(app) as client:
            barrier.wait(timeout=10)
            return sign_in(client, "student1", "incorrect").status_code

    with ThreadPoolExecutor(3) as pool:
        assert list(pool.map(fail_login, range(3))) == [401] * 3
    failures = read_rows(
        app,
        "SELECT * FROM audit_logs WHERE actor_id=? AND result='failure'",
        (ids["student1"],),
    )
    assert len(failures) == 3
    [attempt] = read_rows(
        app,
        "SELECT failure_count, locked_until FROM login_attempts WHERE username_hash=?",
        (hashlib.sha256(b"student1").hexdigest(),),
    )
    assert attempt == {
        "failure_count": 3,
        "locked_until": (START + timedelta(seconds=60)).isoformat(),
    }
    assert sign_in(TestClient(app), "student1", PASSWORD).status_code == 401


def test_correct_password_racing_threshold(auth_env):
    app, _, _ = auth_env
    client = TestClient(app)
    for _ in range(2):
        assert sign_in(client, "student1", "incorrect").status_code == 401
    barrier = Barrier(2)

    def attempt(password):
        with TestClient(app) as contender:
            barrier.wait(timeout=10)
            return sign_in(contender, "student1", password).status_code

    with ThreadPoolExecutor(2) as pool:
        correct, incorrect = pool.map(attempt, [PASSWORD, "incorrect"])
    assert incorrect == 401
    [row] = read_rows(
        app,
        "SELECT failure_count FROM login_attempts WHERE username_hash=?",
        (hashlib.sha256(b"student1").hexdigest(),),
    )
    assert (correct, row["failure_count"]) in {(401, 3), (200, 1)}
    assert sign_in(client, "student1", PASSWORD).status_code == correct


def test_disabled_account_rejects_old_cookie_and_audits_failure(auth_env):
    app, clients, ids = auth_env
    with app.state.sessions.begin() as session:
        session.get(User, ids["student1"]).enabled = 0
    assert clients["student1"].get("/api/v1/me").status_code == 401
    client = TestClient(app)
    known = sign_in(client, "student1", PASSWORD)
    unknown = sign_in(client, "absent", PASSWORD)
    assert known.status_code == unknown.status_code == 401
    assert (known.content, known.headers) == (unknown.content, unknown.headers)
    assert read_rows(
        app,
        "SELECT action,result FROM audit_logs WHERE actor_id=? AND result='failure'",
        (ids["student1"],),
    ) == [{"action": "login", "result": "failure"}]


def test_origin_denial_does_not_lock_target(auth_env, clock):
    app, _, _ = auth_env
    client = TestClient(app)
    instant = clock(1)
    for _ in range(3):
        response = client.post(
            LOGIN,
            json={"username": "student1", "password": PASSWORD},
            headers={"Origin": "https://unrelated.invalid"},
        )
        assert response.status_code == 403
    events = read_rows(
        app,
        "SELECT actor_id,action,result FROM audit_logs WHERE created_at=?",
        (instant,),
    )
    assert events == [{"actor_id": None, "action": "login", "result": "failure"}] * 3
    assert sign_in(client, "student1", PASSWORD).status_code == 200


def test_audit_and_logout(auth_env, clock):
    app, _, ids = auth_env
    client = TestClient(app)
    known_time = clock(1)
    assert sign_in(client, "student1", "incorrect-secret").status_code == 401
    unknown_time = clock(2)
    assert sign_in(client, "missing-account", "unknown-secret").status_code == 401
    login_time = clock(3)
    response = sign_in(client, "student1", PASSWORD)
    assert response.status_code == 200
    session_cookie = client.cookies["session"]
    csrf = response.json()["csrf_token"]
    assert client.post(LOGOUT).status_code == 403
    assert client.get("/api/v1/me").status_code == 200
    logout_time = clock(4)
    assert client.post(LOGOUT, headers={"X-CSRF-Token": csrf}).json() == {"ok": True}
    assert "session" not in client.cookies
    client.cookies.set("session", session_cookie)
    assert client.get("/api/v1/me").status_code == 401
    events = read_rows(
        app,
        "SELECT * FROM audit_logs WHERE created_at>=? ORDER BY created_at",
        (known_time,),
    )
    assert [
        (row["created_at"], row["actor_id"], row["action"], row["result"])
        for row in events
    ] == [
        (known_time, ids["student1"], "login", "failure"),
        (unknown_time, None, "login", "failure"),
        (login_time, ids["student1"], "login", "success"),
        (logout_time, ids["student1"], "logout", "success"),
    ]
    assert events[1]["object_id"] == hashlib.sha256(b"missing-account").hexdigest()
    encoded = json.dumps(events)
    for secret in (
        PASSWORD,
        "incorrect-secret",
        "unknown-secret",
        session_cookie,
        csrf,
    ):
        assert secret not in encoded


def test_concurrent_logout_audits_only_revoked_session(auth_env):
    app, clients, ids = auth_env
    cookie = clients["student1"].cookies["session"]
    csrf = clients["student1"].headers["X-CSRF-Token"]
    barrier = Barrier(2)

    def logout(_):
        with TestClient(app) as client:
            client.cookies.set("session", cookie)
            barrier.wait(timeout=10)
            return client.post(LOGOUT, headers={"X-CSRF-Token": csrf}).status_code

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(logout, range(2))) == [200, 401]
    assert read_rows(
        app, "SELECT actor_id,result FROM audit_logs WHERE action='logout'"
    ) == [{"actor_id": ids["student1"], "result": "success"}]


def test_activity_extends_idle_but_polls_and_invalid_csrf_do_not(auth_env, clock):
    app, clients, ids = auth_env
    student = clients["student1"]
    teacher = clients["teacher"]
    clock(9)
    body = {"kind": "paper", "reviewer_id": ids["teacher"]}
    response = student.post(
        SUBMISSIONS, json=body, headers={"Idempotency-Key": "activity"}
    )
    assert response.status_code == 201, response.text
    ident = response.json()["id"]
    assert teacher.get("/api/v1/workbench/summary").status_code == 200
    clock(10)
    assert teacher.get("/api/v1/workbench/summary").status_code == 401
    clock(18)
    assert student.get(SUBMISSIONS).status_code == 200
    assert student.get(f"{SUBMISSIONS}/{ident}").status_code == 200
    assert (
        student.post(
            SUBMISSIONS, json=body, headers={"X-CSRF-Token": "bad"}
        ).status_code
        == 403
    )
    bearer = student.cookies["session"]
    clock(19)
    assert student.post(SUBMISSIONS, json=body).status_code == 401
    assert student.get("/api/v1/me").status_code == 401
    assert (
        TestClient(app)
        .get(
            "/api/v1/files/missing/download",
            headers={"Authorization": f"Bearer {bearer}"},
        )
        .status_code
        == 401
    )


def test_manual_and_polled_reads_of_same_route(monkeypatch, clock, request):
    route = "/api/v1/workbench/summary"
    monkeypatch.setenv("AUTH_ACTIVITY_ROUTES", f"GET {route}")
    monkeypatch.setenv("AUTH_IDLE_SECONDS", "10")
    _, clients, _ = request.getfixturevalue("app_env")
    teacher = clients["teacher"]
    clock(9)
    assert teacher.get(route, headers={"X-Session-Activity": "1"}).status_code == 200
    clock(18)
    assert teacher.get(route).status_code == 200
    clock(19)
    assert teacher.get(route, headers={"X-Session-Activity": "1"}).status_code == 401


def test_activity_cannot_extend_absolute_expiry(monkeypatch, clock, request):
    monkeypatch.setenv("AUTH_IDLE_SECONDS", "18000")
    monkeypatch.setenv("AUTH_ACTIVITY_ROUTES", f"POST {SUBMISSIONS}")
    _, clients, ids = request.getfixturevalue("app_env")
    student = clients["student1"]
    body = {"kind": "paper", "reviewer_id": ids["teacher"]}
    for second in (14400, 28799):
        clock(second)
        assert (
            student.post(
                SUBMISSIONS, json=body, headers={"Idempotency-Key": str(second)}
            ).status_code
            == 201
        )
    clock(28800)
    assert student.get(SUBMISSIONS).status_code == 401


def test_upgrade_legacy_sessions_and_audit(tmp_path, monkeypatch, clock):
    backend = Path(__file__).resolve().parents[2]
    database = tmp_path / "upgrade.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{database}")
    monkeypatch.setenv("AUTH_IDLE_SECONDS", "10")
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "migrations"))
    command.upgrade(config, "f73c4ad81206")
    with closing(sqlite3.connect(database)) as connection, connection:
        connection.execute(
            "INSERT INTO users (id,username,name,role,password_hash,enabled) VALUES ('u','u','User','student','unused',1)"
        )
        for token, age in [("recent", 9), ("idle", 10), ("expired", 28800)]:
            expiry = (START + timedelta(seconds=28800 - age)).isoformat()
            connection.execute(
                "INSERT INTO login_sessions (token_hash,user_id,csrf,expires_at) VALUES (?,'u','legacy-csrf',?)",
                (hashlib.sha256(token.encode()).hexdigest(), expiry),
            )
        connection.execute(
            "INSERT INTO audit_logs (id,actor_id,action,object_id,created_at) VALUES ('audit','u','login','u',?)",
            (START.isoformat(),),
        )
    command.upgrade(config, "head")
    app = create_app(f"sqlite:///{database}", tmp_path / "files")
    with TestClient(app) as client:
        for token, expected in [("recent", 200), ("idle", 401), ("expired", 401)]:
            client.cookies.set("session", token)
            response = client.get("/api/v1/me")
            assert response.status_code == expected
            if expected == 200:
                assert response.json()["csrf_token"] == "legacy-csrf"
        client.cookies.set("session", "recent")
        clock(0.999999)
        assert client.get("/api/v1/me").status_code == 200
        clock(1)
        assert client.get("/api/v1/me").status_code == 401
    assert read_rows(
        app, "SELECT id,actor_id,action,object_id,created_at,result FROM audit_logs"
    ) == [
        {
            "id": "audit",
            "actor_id": "u",
            "action": "login",
            "object_id": "u",
            "created_at": START.isoformat(),
            "result": "success",
        }
    ]
