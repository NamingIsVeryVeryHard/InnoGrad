import base64
import json

import httpx
import pytest

from app.assessments.agent import request_structured
from app.model_client import innoagent
from app.model_client.innoagent import AgentClient, InnoAgentError
from app.model_client.requests import job_config, request_submission_review
from app.submissions.review import AgentResult


@pytest.mark.parametrize("active", [True, False])
def test_review_requires_workspace_permission_and_cleans_up(active):
    paths = []
    payload = {
        "output_schema": AgentResult.model_json_schema(),
        "blocks": [{"text": "合成原文"}],
    }
    report = {"checks": [{"rule_id": "proof"}]}

    def handle(request):
        path = request.url.path
        paths.append((request.method, path))
        if path == "/api/workspaces":
            return httpx.Response(201, json={"id": "ws", "isTemp": False})
        if path == "/api/workspace/upload":
            body = json.loads(request.content)
            assert body["workspaceId"] == "ws"
            files = {
                entry["path"]: json.loads(base64.b64decode(entry["dataBase64"]))
                for entry in body["files"]
            }
            assert files["review-input.json"] == {"blocks": payload["blocks"]}
            assert files["review-output-schema.json"] == payload["output_schema"]
            marker = files[".pi/extensions/innoagent-review-permissions.json"]
            assert marker["ownedPaths"] == [
                "review-input.json",
                "review-output-schema.json",
            ]
            assert marker["workspaceId"] == "ws"
            return httpx.Response(
                201, json={"uploaded": [{"path": name} for name in files]}
            )
        if path == "/api/sessions":
            return httpx.Response(201, json={"id": "session", "workspaceId": "ws"})
        if path == "/api/permissions/status":
            assert dict(request.url.params) == {
                "sessionId": "session",
                "workspaceId": "ws",
                "skill": "submission-review",
            }
            return httpx.Response(
                200,
                json={
                    **dict(request.url.params),
                    "active": active,
                    "guardActive": active,
                    "permissionSystemActive": True,
                    "workspaceBound": True,
                },
            )
        if path == "/api/chat/stream":
            assert active
            body = json.loads(request.content)
            assert body["sessionId"] == "session"
            assert body["prompt"].startswith("/skill:submission-review")
            assert "合成原文" not in body["prompt"]
            events = [
                {"type": "text_start"},
                {"type": "text_delta", "delta": json.dumps(report)},
                {"type": "done", "persisted": True},
            ]
            return httpx.Response(
                200,
                text="".join(
                    f"data: {json.dumps({'event': event})}\n\n" for event in events
                ),
            )
        if path == "/api/workspaces/ws":
            assert request.url.params["removeFiles"] == "1"
        assert request.method == "DELETE"
        return httpx.Response(200)

    with httpx.Client(
        base_url="http://127.0.0.1:3107", transport=httpx.MockTransport(handle)
    ) as client:
        agent = AgentClient(client, 10)
        if active:
            assert agent.review("核对材料", payload) == report
        else:
            with pytest.raises(InnoAgentError, match="只读权限未生效"):
                agent.review("核对材料", payload)
    assert paths[-2:] == [
        ("DELETE", "/api/sessions/session"),
        ("DELETE", "/api/workspaces/ws"),
    ]


def test_abort_uses_cleanup_timeout_after_execution_deadline():
    paths = []

    def handle(request):
        paths.append((request.method, request.url.path))
        if len(paths) == 1:
            return httpx.Response(409)
        if request.method == "GET":
            return httpx.Response(200, json={"stream": {"turnId": "turn"}})
        if request.method == "POST":
            return httpx.Response(202, json={"cancelRequested": True})
        return httpx.Response(200)

    with httpx.Client(
        base_url="http://127.0.0.1:3107", transport=httpx.MockTransport(handle)
    ) as client:
        AgentClient(client, 0)._remove_session("session")
    assert paths == [
        ("DELETE", "/api/sessions/session"),
        ("GET", "/api/chat/status/session"),
        ("POST", "/api/chat/session/turn/abort"),
        ("DELETE", "/api/sessions/session"),
    ]


@pytest.mark.parametrize("assessment_key", ["assessment-key", None])
def test_innoagent_and_assessment_chat_use_separate_connections(
    monkeypatch, assessment_key
):
    monkeypatch.setenv("AI_MODE", "innoagent")
    monkeypatch.setenv("AI_BASE_URL", "http://127.0.0.1:3107")
    monkeypatch.setenv("AI_API_KEY", "ordinary-key")
    monkeypatch.setenv("ASSESSMENT_MODEL_BASE_URL", "https://assessment.test/v1")
    monkeypatch.setenv("ASSESSMENT_MODEL_NAME", "assessment-model")
    if assessment_key:
        monkeypatch.setenv("ASSESSMENT_MODEL_API_KEY", assessment_key)
    else:
        monkeypatch.delenv("ASSESSMENT_MODEL_API_KEY", raising=False)
    ordinary = job_config()
    assessment = job_config(ordinary=False)
    assert ordinary["mode"] == "innoagent"
    assert assessment["mode"] == "chat"
    assert "assessment-key" not in json.dumps(assessment)
    assert "ordinary-key" not in json.dumps(ordinary)

    def native_review(self, instruction, payload):
        assert str(self.client.base_url) == "http://127.0.0.1:3107"
        assert self.client.headers["Authorization"] == "Bearer ordinary-key"
        return {"checks": []}

    monkeypatch.setattr(innoagent.AgentClient, "review", native_review)
    assert request_submission_review(ordinary, "核对材料", {}) == {"checks": []}

    legacy = {**assessment, "base_url": "https://legacy.test/v1", "model": "old-model"}
    legacy.pop("model_profile")
    calls = []

    def handle(request):
        if request.url.path == "/v1/review":
            assert request.url.host == "legacy.test"
            assert "Authorization" not in request.headers
            return httpx.Response(200, json={"strategy": 1})
        assert request.url.path == "/v1/chat/completions"
        calls.append(
            (
                request.url.host,
                request.headers.get("Authorization"),
                json.loads(request.content)["model"],
            )
        )
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"strategy": 1}'}}]}
        )

    async_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        lambda **kwargs: async_client(transport=httpx.MockTransport(handle), **kwargs),
    )
    assert request_structured(assessment, {}, "专项评分") == {"strategy": 1}
    assert request_structured(legacy, {}, "旧专项作业") == {"strategy": 1}
    client = httpx.Client
    monkeypatch.setattr(
        httpx,
        "Client",
        lambda **kwargs: client(transport=httpx.MockTransport(handle), **kwargs),
    )
    legacy_agent = {**legacy, "mode": "agent"}
    assert request_structured(legacy_agent, {}, "旧专项 Agent 作业") == {"strategy": 1}
    assert request_submission_review(legacy_agent, "旧普通 Agent 作业", {}) == {
        "strategy": 1
    }
    assert request_submission_review(legacy, "旧普通 Chat 作业", {}) == {"strategy": 1}
    monkeypatch.setenv("AI_MODE", "chat")
    assert request_structured(legacy, {}, "全局 Chat 模式下的旧作业") == {"strategy": 1}
    assert calls == [
        (
            "assessment.test",
            f"Bearer {assessment_key}" if assessment_key else None,
            "assessment-model",
        ),
        ("legacy.test", None, "old-model"),
        ("legacy.test", None, "old-model"),
        ("legacy.test", "Bearer ordinary-key", "old-model"),
    ]


def test_material_organization_needs_its_own_model_in_native_mode(monkeypatch):
    from app.model_client.requests import material_model_config

    monkeypatch.setenv("AI_MODE", "innoagent")
    monkeypatch.setenv("AI_MODEL", "ordinary-model")
    monkeypatch.setenv("AI_BASE_URL", "https://ordinary.test")
    monkeypatch.setenv("AI_API_KEY", "ordinary-key")
    for prefix in ("MODEL", "MATERIAL_MODEL"):
        for suffix in ("BASE_URL", "NAME", "API_KEY"):
            monkeypatch.delenv(f"{prefix}_{suffix}", raising=False)
    assert material_model_config() is None
    monkeypatch.setenv("MATERIAL_MODEL_BASE_URL", "https://material.test/v1")
    monkeypatch.setenv("MATERIAL_MODEL_NAME", "material-model")
    assert material_model_config() is None
    monkeypatch.setenv("MATERIAL_MODEL_API_KEY", "material-key")
    assert material_model_config() == (
        "https://material.test/v1",
        "material-model",
        "material-key",
    )


def test_frozen_native_job_after_switch_to_chat(monkeypatch):
    monkeypatch.setenv("AI_MODE", "chat")
    monkeypatch.setenv("AI_API_KEY", "chat-key")
    monkeypatch.setenv("AI_BASE_URL", "https://chat.test/v1")

    def check_headers(config, instruction, payload, headers):
        assert headers == {}
        return {"checks": []}

    monkeypatch.setattr(innoagent, "request_review", check_headers)
    frozen = {"mode": "innoagent", "base_url": "https://ordinary.test"}
    assert request_submission_review(frozen, "历史审核", {}) == {"checks": []}


def test_innoagent_never_falls_back_to_ordinary_model_for_assessments(monkeypatch):
    monkeypatch.setenv("AI_MODE", "innoagent")
    monkeypatch.setenv("AI_BASE_URL", "http://127.0.0.1:3107")
    monkeypatch.setenv("AI_MODEL", "ordinary-model")
    monkeypatch.delenv("ASSESSMENT_MODEL_BASE_URL", raising=False)
    with pytest.raises(ValueError, match="ASSESSMENT_MODEL_BASE_URL"):
        job_config(ordinary=False)
