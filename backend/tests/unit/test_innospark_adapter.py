from typing import Any
import json
import os
import asyncio
import time
import httpx
import pytest

from app.model_client import transport as model_transport
from app.assessments import agent as assessment_agent
from app.assessments.annual import DIMENSIONS, annual_requirements
from app.model_client.settings import load_model_settings


def config():
    return {"mode": "chat", "model": "test-model", "base_url": "https://model.invalid/v1", "stream": True}


def patch_client(monkeypatch, handler):
    original = httpx.AsyncClient
    monkeypatch.setattr(model_transport.httpx, "AsyncClient", lambda **kw: original(transport=httpx.MockTransport(handler), **kw))


def sse(content, reason="stop"):
    packet = {"choices": [{"delta": {"content": content}, "finish_reason": reason}]}
    return httpx.Response(200, headers={"content-type": "text/event-stream"},
                          text="data: " + json.dumps(packet) + "\n\ndata: [DONE]\n\n")


def test_fenced_stream_and_request_options(monkeypatch):
    def handler(request):
        body = json.loads(request.content)
        assert body["stream"] is True and body["max_tokens"] == 8192
        assert request.headers["authorization"] == "Bearer test-only"
        return sse('```json\n{"ok":true}\n```')
    monkeypatch.setenv("AI_API_KEY", "test-only")
    patch_client(monkeypatch, handler)
    assert model_transport.chat_json(config(), {}, "JSON") == {"ok": True}


def test_json_response_fallback(monkeypatch):
    patch_client(monkeypatch, lambda r: httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}, "finish_reason": "stop"}]}))
    assert model_transport.chat_json(config(), {}, "JSON")["ok"]


@pytest.mark.parametrize("reason", ["length", "content_filter"])
def test_incomplete_stream_is_not_score(monkeypatch, reason):
    patch_client(monkeypatch, lambda r: sse('{"ok":true}', reason))
    with pytest.raises(ValueError, match="截断"):
        model_transport.chat_json(config(), {}, "JSON")


def test_auth_failure_no_retry_no_secret_error(monkeypatch):
    calls = []
    patch_client(monkeypatch, lambda r: calls.append(r) or httpx.Response(401, text="secret-provider-body"))
    with pytest.raises(httpx.HTTPStatusError) as error:
        model_transport.chat_json(config(), {}, "JSON")
    assert len(calls) == 1
    safe = assessment_agent.safe_error(error.value)
    assert "401" in safe and "secret-provider-body" not in safe


def test_transient_error_retried_once(monkeypatch):
    calls = []
    monkeypatch.setattr(model_transport.time, "sleep", lambda _: None)
    patch_client(monkeypatch, lambda r: calls.append(r) or (httpx.Response(503) if len(calls) == 1 else sse('{"ok":true}')))
    assert model_transport.chat_json(config(), {}, "JSON")["ok"]
    assert len(calls) == 2


def test_config_import_only_model_keys(tmp_path, monkeypatch):
    legacy = tmp_path / "legacy.env"
    legacy.write_text("AI_MODEL=synthetic-model\nAI_API_KEY=synthetic-secret\nDATABASE_URL=do-not-import\nDEEPSEEK_API_KEY=do-not-import\n", encoding="utf-8")
    monkeypatch.setenv("AI_CONFIG_FILE", str(legacy))
    monkeypatch.setenv("AI_MODE", "chat")
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    load_model_settings(tmp_path / "absent.env")
    assert os.getenv("AI_MODEL") == "synthetic-model"
    assert os.getenv("DATABASE_URL") is None and os.getenv("DEEPSEEK_API_KEY") is None


def valid_facts():
    return {"dimensions": [{"name": name, "claim_present": True, "observed_present": True,
                            "grade_known": True, "goal_count": 2, "action_count": 3,
                            "target_status": "达标", "basis": "合成测试事实", "suggestion": "",
                            "source_ids": ["B0001"]}
                           for name in DIMENSIONS], "ai_writing_note": "不作确定判断"}


def test_annual_repairs_schema_once_then_scores(monkeypatch):
    text = ("博士二年级，年度目标为发表论文和完成课程，已修满30学分，阅读文献60篇，"
            "完成科研实验和系统设计、开发、测试，参加学术交流会议，智能教育项目在学校部署应用。")
    calls = []
    def request(*args):
        calls.append(args)
        return {"bad": True} if len(calls) == 1 else valid_facts()
    monkeypatch.setattr(assessment_agent, "request_structured", request)
    result = assessment_agent.suggest({"snapshot": {"requirements": annual_requirements(required_credits=30), "form": {}}}, config(),
                                      [{"file_id": "f", "page_number": 1, "paragraph_id": None, "text": text}])
    assert result["total"] == 100 and result["repaired"] is True
    assert result["facts"][0]["evidence"][0]["quote"] == text
    assert len(calls) == 2 and "repair" in calls[1][1]


def test_assessment_uses_single_semantic_pipeline(monkeypatch):
    from app.submissions import review
    monkeypatch.setattr(review, "invoke_model", lambda *a: pytest.fail("must not call generic model first"))
    monkeypatch.setattr(assessment_agent, "suggest", lambda *a: {"total": 70, "facts": []})
    pack: dict[str, Any] = {"files": [], "snapshot": {"form": {"title": "测试", "summary": "测试", "plan": "测试"}, "requirements": annual_requirements()}}
    result = review.analyze(pack, config(), ".")
    assert result["assessment"]["model"] == "test-model"
    assert result["automatic_approval"] is False


def test_reference_ids_cannot_point_outside_version():
    blocks = [{"file_id": "f", "page_number": 1, "paragraph_id": None, "text": "合成测试事实"}]
    values = valid_facts()
    values["dimensions"][0]["source_ids"] = ["B9999"]
    with pytest.raises(ValueError, match="原文片段编号不存在"):
        assessment_agent.validate_references(values, assessment_agent.source_catalog(blocks), blocks, annual_requirements())


def test_reference_spans_preserve_original_text_and_locations():
    text = "合成测试材料。" * 300
    blocks = [{"file_id": "f", "page_number": 3, "paragraph_id": None, "text": text}]
    catalog = assessment_agent.source_catalog(blocks)
    assert "".join(v["quote"] for v in catalog.values()) == text
    assert all(len(v["quote"]) <= 1000 for v in catalog.values())
    for span in catalog.values():
        assert span["quote"] == text[span["start"]:span["end"]]
        assert span["page_number"] == 3 and span["file_id"] == "f"


def test_total_deadline_interrupts_stalled_stream(monkeypatch):
    class StalledStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b': heartbeat\n\n'
            await asyncio.sleep(10)

    patch_client(monkeypatch, lambda r: httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=StalledStream()))
    events = []
    started = time.monotonic()
    with pytest.raises(model_transport.ModelTimeout) as error:
        model_transport.chat_json({**config(), "_deadline": started + .1,
                                   "_progress": lambda stage, **kw: events.append(stage)}, {}, "JSON")
    assert time.monotonic() - started < 2
    assert error.value.stage == "waiting_output"
    assert "等待首段评分文字" in assessment_agent.safe_error(error.value)
    assert events.count("connecting") == 1


def test_partial_stream_does_not_start_another_generation(monkeypatch):
    class BrokenStream(httpx.AsyncByteStream):
        async def __aiter__(self):
            yield b'data: {"choices":[{"delta":{"content":"partial"}}]}\n\n'
            raise httpx.RemoteProtocolError("private-provider-error")

    calls = []
    patch_client(monkeypatch, lambda r: calls.append(r) or httpx.Response(200, headers={"content-type": "text/event-stream"}, stream=BrokenStream()))
    with pytest.raises(httpx.RemoteProtocolError):
        model_transport.chat_json(config(), {}, "JSON")
    assert len(calls) == 1


def test_structure_repair_shares_deadline(monkeypatch):
    deadlines = []
    def request(config, *args):
        deadlines.append(config["_deadline"])
        return {} if len(deadlines) == 1 else {"ok": True}
    def validate(value: dict[str, bool]) -> dict[str, bool]:
        if "ok" not in value:
            raise ValueError("bad structure")
        return value
    monkeypatch.setattr(assessment_agent, "request_structured", request)
    value, repaired = assessment_agent.validated_request(config(), {}, "JSON", validate)
    assert value["ok"] and repaired and deadlines[0] == deadlines[1]
