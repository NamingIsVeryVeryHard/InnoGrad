"""Review, assessment and material organization use the intended credentials."""

import json
from functools import partial
from unittest.mock import patch

import httpx
import pytest

from app.assessments.agent import request_structured
from app.model_client.requests import (
    ReviewConfigError,
    assessment_headers,
    job_config,
    material_model_config,
    request_submission_review,
)
from app.model_client.settings import RuntimeSettings


@pytest.fixture(params=["pi", "dsh"])
def runtime_mode(
    request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch
) -> str:
    mode: str = request.param
    monkeypatch.setenv("AI_MODE", mode)
    monkeypatch.setenv("AI_BASE_URL", "https://ordinary.test/v1")
    monkeypatch.setenv("AI_MODEL", "ordinary-model")
    monkeypatch.setenv("AI_API_KEY", "ordinary-key")
    for field in ("BASE_URL", "NAME", "API_KEY"):
        monkeypatch.delenv(f"ASSESSMENT_MODEL_{field}", raising=False)
    return mode


def test_default_review_mode_uses_pi_and_agent_workflow(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AI_MODE", raising=False)
    monkeypatch.delenv("REVIEW_WORKFLOW", raising=False)
    monkeypatch.setenv("AI_BASE_URL", "https://pi.test")
    monkeypatch.setenv("AI_MODEL", "pi-model")
    monkeypatch.setenv("AI_API_KEY", "pi-key")

    config = job_config()

    assert config["mode"] == "pi"
    assert config["workflow"] == "agent"


@pytest.mark.parametrize("assessment_key", ["assessment-key", None])
def test_review_and_assessment_use_separate_connections(
    monkeypatch: pytest.MonkeyPatch, runtime_mode: str, assessment_key: str | None
) -> None:
    monkeypatch.setenv("ASSESSMENT_MODEL_BASE_URL", "https://assessment.test/v1")
    monkeypatch.setenv("ASSESSMENT_MODEL_NAME", "assessment-model")
    if assessment_key:
        monkeypatch.setenv("ASSESSMENT_MODEL_API_KEY", assessment_key)
    else:
        monkeypatch.delenv("ASSESSMENT_MODEL_API_KEY", raising=False)
    ordinary = job_config()
    assessment = job_config(ordinary=False)
    assert ordinary["mode"] == runtime_mode
    assert assessment["mode"] == "chat"
    frozen = json.dumps([ordinary, assessment])
    assert "assessment-key" not in frozen and "ordinary-key" not in frozen

    with patch(
        "app.harness.runtime.review_json", return_value={"checks": []}
    ) as review:
        assert request_submission_review(ordinary, "核对材料", {}) == {"checks": []}
        runtime: RuntimeSettings = review.call_args.args[0]
        assert runtime.base_url == "https://ordinary.test/v1"
        assert runtime.api_key == "ordinary-key"

    calls: list[tuple[str, str | None, str | None]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content).get("model")
        calls.append((str(request.url), request.headers.get("Authorization"), model))
        if request.url.path == "/v1/review":
            return httpx.Response(200, json={"strategy": 1})
        return httpx.Response(
            200, json={"choices": [{"message": {"content": '{"strategy": 1}'}}]}
        )

    transport = httpx.MockTransport(handle)
    monkeypatch.setattr(httpx, "Client", partial(httpx.Client, transport=transport))
    monkeypatch.setattr(
        httpx, "AsyncClient", partial(httpx.AsyncClient, transport=transport)
    )
    legacy = {**assessment, "base_url": "https://legacy.test/v1", "model": "old-model"}
    legacy.pop("model_profile")
    assert assessment_headers({**legacy, "base_url": assessment["base_url"]}) == {}
    legacy_agent = {**legacy, "mode": "agent"}
    assert request_structured(assessment, {}, "专项评分") == {"strategy": 1}
    for job in (legacy, legacy_agent):
        assert request_structured(job, {}, "旧专项作业") == {"strategy": 1}
        with pytest.raises(ReviewConfigError):
            request_submission_review(job, "旧普通作业", {})

    monkeypatch.setenv("AI_MODE", "chat")
    assert assessment_headers(legacy) == {}
    assert request_submission_review(legacy, "旧普通作业", {}) == {"strategy": 1}
    monkeypatch.setenv("AI_BASE_URL", legacy["base_url"])
    monkeypatch.setenv("AI_API_KEY", "chat-key")
    assert request_structured(legacy, {}, "全局 Chat 模式下的旧作业") == {"strategy": 1}
    assert request_submission_review(legacy, "普通 Chat 作业", {}) == {"strategy": 1}
    monkeypatch.setenv("AI_MODE", "agent")
    monkeypatch.setenv("AI_API_KEY", "agent-key")
    assert request_submission_review(legacy_agent, "普通 Agent 作业", {}) == {
        "strategy": 1
    }
    assert calls == [
        (
            "https://assessment.test/v1/chat/completions",
            f"Bearer {assessment_key}" if assessment_key else None,
            "assessment-model",
        ),
        ("https://legacy.test/v1/chat/completions", None, "old-model"),
        ("https://legacy.test/v1/review", None, None),
        ("https://legacy.test/v1/chat/completions", None, "old-model"),
        ("https://legacy.test/v1/chat/completions", "Bearer chat-key", "old-model"),
        ("https://legacy.test/v1/chat/completions", "Bearer chat-key", "old-model"),
        ("https://legacy.test/v1/review", "Bearer agent-key", None),
    ]


@pytest.mark.parametrize("mode", ["pi", "dsh", "retired"])
def test_material_organization_needs_its_own_model(
    monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    monkeypatch.setenv("AI_MODE", mode)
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


@pytest.mark.parametrize(
    ("active", "frozen"),
    [("chat", "retired"), ("retired", "agent"), ("retired", "chat")],
)
def test_unsupported_modes_never_send_requests(
    monkeypatch: pytest.MonkeyPatch, active: str, frozen: str
) -> None:
    monkeypatch.setenv("AI_MODE", active)
    monkeypatch.setenv("AI_API_KEY", "chat-key")
    monkeypatch.setenv("AI_BASE_URL", "https://chat.test/v1")
    monkeypatch.setenv("AI_MODEL", "chat-model")
    config = {"mode": frozen, "base_url": "https://old.test", "model": "old-model"}
    with (
        patch("httpx.Client.send") as send,
        patch("httpx.AsyncClient.send") as async_send,
    ):
        with pytest.raises(ReviewConfigError):
            request_submission_review(config, "历史审核", {})
        with pytest.raises(ReviewConfigError):
            request_structured(config, {}, "历史专项评分")
        send.assert_not_called()
        async_send.assert_not_called()
    if active == "retired":
        with pytest.raises(ValueError, match="AI_MODE"):
            job_config()


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("BASE_URL", "https://assessment.test/v1"),
        ("NAME", "score"),
        ("API_KEY", "assessment-key"),
    ],
)
def test_partial_assessment_profile_never_uses_the_primary_model(
    monkeypatch: pytest.MonkeyPatch, runtime_mode: str, field: str, value: str
) -> None:
    monkeypatch.setenv("ASSESSMENT_MODEL_" + field, value)
    assert job_config()["mode"] == runtime_mode
    with pytest.raises(ValueError, match="ASSESSMENT_MODEL_BASE_URL"):
        job_config(ordinary=False)


def test_only_pi_can_score_with_the_primary_runtime(runtime_mode: str) -> None:
    if runtime_mode == "dsh":
        with pytest.raises(ValueError, match="ASSESSMENT_MODEL_BASE_URL"):
            job_config(ordinary=False)
        return
    config = job_config(ordinary=False)
    assert config["mode"] == "pi" and "ordinary-key" not in json.dumps(config)
    with patch("app.harness.runtime.run_agent") as agent:
        for field, value in (
            ("mode", "dsh"),
            ("base_url", "https://other.test"),
            ("model", "other-model"),
            ("api", "anthropic-messages"),
        ):
            with pytest.raises(ReviewConfigError):
                request_structured({**config, field: value}, {}, "专项评分")
        agent.assert_not_called()
