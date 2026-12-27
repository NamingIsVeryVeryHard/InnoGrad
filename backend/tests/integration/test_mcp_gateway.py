from concurrent.futures import ThreadPoolExecutor

from fastapi import FastAPI
from httpx import Client, Response
from pydantic import TypeAdapter

from app.mcp.protocol import MODERN, NAMESPACE

AppEnv = tuple[FastAPI, dict[str, Client], dict[str, str]]
OBJECT = TypeAdapter(dict[str, object])
OBJECTS = TypeAdapter(list[dict[str, object]])


def token(client: Client, *, write: bool = True) -> dict[str, str]:
    response = client.post(
        "/api/v1/mcp/tokens",
        json={"client_id": "pi", "scopes": ["read", "write"] if write else ["read"]},
    ).raise_for_status()
    value = OBJECT.validate_json(response.content)["access_token"]
    return {"Authorization": f"Bearer {value}"}


def result(response: Response) -> dict[str, object]:
    packet = OBJECT.validate_json(response.raise_for_status().content)
    assert "error" not in packet, packet
    return OBJECT.validate_python(packet["result"])


def call(
    client: Client, auth: dict[str, str], tool_name: str, **args: object
) -> dict[str, object]:
    response = client.post(
        "/mcp",
        headers=auth,
        json={
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": tool_name, "arguments": args},
        },
    )
    return OBJECT.validate_python(result(response)["structuredContent"])


def test_handshake_discovery_and_permissions(app_env: AppEnv) -> None:
    _, clients, _ = app_env
    client = clients["student1"]
    auth = token(client, write=False)
    packet = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}
    denied = client.post("/mcp", json=packet)
    assert denied.status_code == 401
    assert "resource_metadata" in denied.headers["www-authenticate"]
    assert (
        client.post(
            "/mcp", headers={**auth, "Origin": "https://untrusted.invalid"}, json=packet
        ).status_code
        == 403
    )
    initialize = {
        **packet,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "pi", "version": "1"},
        },
    }
    assert (
        result(client.post("/mcp", headers=auth, json=initialize))["protocolVersion"]
        == "2025-11-25"
    )
    response = client.post("/mcp", headers=auth, json=packet)
    assert response.headers["cache-control"] == "no-store"
    names = {
        item["name"] for item in OBJECTS.validate_python(result(response)["tools"])
    }
    assert {"get_my_context", "get_job", "get_submission"} <= names
    assert names.isdisjoint(
        {"prepare_upload", "create_student_record", "list_review_queue"}
    )
    assert (
        call(client, auth, "prepare_upload", idempotency_key="forbidden")["status"]
        == 403
    )
    meta = {
        NAMESPACE + "protocolVersion": MODERN,
        NAMESPACE + "clientCapabilities": {},
        NAMESPACE + "clientInfo": {"name": "bot", "version": "1"},
    }
    headers = {**auth, "MCP-Protocol-Version": MODERN, "Mcp-Method": "server/discover"}
    discovery = {**packet, "method": "server/discover", "params": {"_meta": meta}}
    info = result(client.post("/mcp", headers=headers, json=discovery))
    assert info["resultType"] == "complete"
    assert info["_meta"] == {
        NAMESPACE + "serverInfo": {"name": "innograd", "version": "1.0"}
    }
    query = {
        **packet,
        "method": "tools/call",
        "params": {"_meta": meta, "name": "get_my_context"},
    }
    assert client.post("/mcp", headers=headers, json=query).status_code == 400
    headers.update({"Mcp-Method": "tools/call", "Mcp-Name": "get_my_context"})
    identity = result(client.post("/mcp", headers=headers, json=query))
    assert OBJECT.validate_python(identity["structuredContent"])["role"] == "student"


def test_same_key_concurrent_and_failed_write_retry(app_env: AppEnv) -> None:
    _, clients, _ = app_env
    client = clients["manager"]
    auth = token(client)
    args = {"idempotency_key": "admission-1", "student_number": "0000101"}
    assert call(client, auth, "create_student_record", **args)["status"] == 422

    def create(_: int) -> object:
        return call(client, auth, "create_student_record", **args, name="林晨")[
            "student_id"
        ]

    with ThreadPoolExecutor(max_workers=6) as pool:
        identifiers = set(pool.map(create, range(12)))
    assert len(identifiers) == 1
    assert (
        call(client, auth, "create_student_record", **args, name="另一姓名")["status"]
        == 409
    )


def test_confirmation_requires_owner_csrf_and_cannot_be_replayed(
    app_env: AppEnv,
) -> None:
    _, clients, ids = app_env
    manager = clients["manager"]
    auth = token(manager)
    record = call(
        manager,
        auth,
        "create_student_record",
        idempotency_key="record",
        student_number="0123",
        name="林晨",
    )
    decision = call(
        manager,
        auth,
        "change_supervision",
        idempotency_key="consent",
        student_id=record["student_id"],
        expected_version=record["version"],
        action="add",
        teacher_id=ids["teacher"],
    )
    assert decision["status"] == "confirmation_required"
    url = str(decision["confirmation_url"])
    assert clients["teacher"].get(url).status_code == 404
    assert manager.get(url).status_code == 200
    endpoint = f"/api/v1/mcp/confirmations/{decision['confirmation_id']}"
    approval = {"decision": "approve"}
    assert (
        manager.post(endpoint, headers={"X-CSRF-Token": ""}, json=approval).status_code
        == 403
    )
    assert clients["teacher"].post(endpoint, json=approval).status_code == 404
    receipt = manager.post(endpoint, json=approval).raise_for_status()
    assert OBJECT.validate_json(receipt.content)["status"] == "approved"
    assert manager.post(endpoint, json=approval).content == receipt.content
    teacher = clients["teacher"]
    visible = call(teacher, token(teacher), "get_student", student_number="0123")
    assert visible["student_id"] == record["student_id"]


def test_old_approval_rechecks_version_and_decline_is_final(app_env: AppEnv) -> None:
    _, clients, ids = app_env
    student = clients["student1"]
    auth = token(student)
    draft = call(
        student,
        auth,
        "create_draft",
        kind="paper",
        reviewer_id=ids["teacher"],
        idempotency_key="paper",
    )
    identifier = draft["id"]
    request = call(
        student,
        auth,
        "submit_for_review",
        submission_id=identifier,
        expected_version=0,
        idempotency_key="submit",
    )
    saved = call(
        student,
        auth,
        "save_draft",
        submission_id=identifier,
        expected_version=0,
        form={"title": "新题名 <script>test</script>"},
        idempotency_key="new-title",
    )
    assert saved["lock_version"] == 1
    page = student.get(str(request["confirmation_url"])).raise_for_status()
    assert "工作稿已更新" in page.text and "<script>test</script>" not in page.text
    endpoint = f"/api/v1/mcp/confirmations/{request['confirmation_id']}"
    assert student.post(endpoint, json={"decision": "approve"}).status_code == 409
    declined = student.post(endpoint, json={"decision": "decline"}).raise_for_status()
    assert OBJECT.validate_json(declined.content)["status"] == "declined"
    assert (
        student.post(endpoint, json={"decision": "approve"}).content == declined.content
    )
    assert (
        call(student, auth, "get_submission", submission_id=identifier)["status"]
        == "draft"
    )
