"""Outbound model requests and execution configuration."""

import json
import os
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

from ..review_trace import stage
from .settings import RUNTIME_MODES, RuntimeSettings, runtime_settings

PROMPT_VERSION = "review-assistant-3"
PARSER_VERSION = "mineru-local-ocr-4"
NATIVE_REVIEW_MODES = RUNTIME_MODES
_HTTP_REVIEW_MODES = ("agent", "chat")
SEMANTIC_REVIEW_MODES = (*_HTTP_REVIEW_MODES, *NATIVE_REVIEW_MODES)
REVIEW_MODES = ("rules", *SEMANTIC_REVIEW_MODES)


def job_config(*, ordinary: bool = True) -> dict[str, Any]:
    mode = os.getenv("AI_MODE", "rules")
    if mode not in REVIEW_MODES:
        raise ValueError("AI_MODE 必须为 rules、chat、agent、pi 或 dsh")
    dedicated_assessment = (
        not ordinary
        and mode in RUNTIME_MODES
        and (
            mode == "dsh"
            or any(
                os.getenv(f"ASSESSMENT_MODEL_{field}", "").strip()
                for field in ("BASE_URL", "NAME", "API_KEY")
            )
        )
    )
    runtime = (
        runtime_settings()
        if mode in RUNTIME_MODES and not dedicated_assessment
        else None
    )
    if runtime:
        base, model = runtime.base_url, runtime.model
    elif dedicated_assessment:
        mode = "chat"
        base = os.getenv("ASSESSMENT_MODEL_BASE_URL", "").strip().rstrip("/")
        model = os.getenv("ASSESSMENT_MODEL_NAME", "").strip()
        if not base or not model:
            raise ValueError(
                "请配置 ASSESSMENT_MODEL_BASE_URL 和 ASSESSMENT_MODEL_NAME"
            )
    else:
        base = os.getenv("AI_BASE_URL", "").rstrip("/")
        model = os.getenv("AI_MODEL", "")
        if mode != "rules" and (not base or (mode == "chat" and not model)):
            raise ValueError("AI_BASE_URL / AI_MODEL configuration is incomplete")
    parsed = urlsplit(base)
    if not runtime and mode != "rules" and (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid model endpoint")
    if (
        not runtime and mode != "rules"
        and not base.startswith(("https://", "http://127.0.0.1:", "http://localhost:"))
        and os.getenv("AI_ALLOW_INTERNAL_HTTP") != "1"
    ):
        raise ValueError("Use HTTPS/local endpoint, or explicitly enable internal HTTP")
    return {
        "workflow": os.getenv("REVIEW_WORKFLOW", "manual"),
        "mode": mode,
        "base_url": base,
        "model": model,
        **({"api": runtime.api} if runtime else {}),
        **({"model_profile": "assessment"} if dedicated_assessment else {}),
        "stream": os.getenv("AI_STREAM", "1") == "1",
        "timeout_seconds": min(
            240, max(30, int(os.getenv("AI_TIMEOUT_SECONDS", "180")))
        ),
        "max_tokens": min(16384, max(1024, int(os.getenv("AI_MAX_TOKENS", "8192")))),
        "assessment_prompt_version": "annual-source-references-1",
        "prompt_version": PROMPT_VERSION,
        "parser_version": PARSER_VERSION,
        "rule_version": "manual-assist-1",
    }


class ReviewConfigError(ValueError):
    pass


def _validate_http_job(config: Mapping[str, object], active_mode: str) -> None:
    if config.get("mode") not in _HTTP_REVIEW_MODES or active_mode not in REVIEW_MODES:
        raise ReviewConfigError("审核模式无效，请重新发起审核")


def _http_headers(config: Mapping[str, Any], active_mode: str) -> dict[str, str]:
    _validate_http_job(config, active_mode)
    base = os.getenv("AI_BASE_URL", "").rstrip("/")
    if (
        config["mode"] != active_mode
        or not base
        or config["base_url"].rstrip("/") != base
    ):
        return {}
    key = os.getenv("AI_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


def assessment_headers(config: Mapping[str, Any]) -> dict[str, str]:
    active_mode = os.getenv("AI_MODE", "rules")
    if config.get("model_profile") != "assessment":
        return _http_headers(config, active_mode)
    _validate_http_job(config, active_mode)
    base = os.getenv("ASSESSMENT_MODEL_BASE_URL", "").strip().rstrip("/")
    if (
        config["mode"] != "chat"
        or not base
        or config["base_url"].rstrip("/") != base
        or config["model"] != os.getenv("ASSESSMENT_MODEL_NAME", "").strip()
    ):
        return {}
    key = os.getenv("ASSESSMENT_MODEL_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


def review_runtime(config: Mapping[str, object]) -> RuntimeSettings:
    try:
        runtime = runtime_settings()
    except ValueError as exc:
        raise ReviewConfigError("材料审核配置无效") from exc
    if (
        config.get("mode") != runtime.mode
        or config.get("base_url") != runtime.base_url
        or config.get("model") != runtime.model
        or config.get("api", config.get("pi_api")) != runtime.api
    ):
        raise ReviewConfigError("材料审核配置已变更，请重新发起审核")
    return runtime


def request_submission_review(
    config: Mapping[str, Any], instruction: str, payload: Mapping[str, Any],
    *, schema: type[BaseModel] | None = None,
) -> dict[str, Any]:
    active_mode = os.getenv("AI_MODE", "rules")
    if config.get("mode") in RUNTIME_MODES or active_mode in RUNTIME_MODES:
        from ..harness.runtime import review_json

        stage("configuration")
        runtime = review_runtime(config)
        prompt = json.dumps(payload, ensure_ascii=False)
        if schema is not None:
            prompt += (
                "\n只返回一个合法 JSON 对象。请用中文短句，解释中不要引用原文、字段名、英文或任何引号，"
                "所有原文证据只写进 evidence，格式为由 source_id 对象组成的数组。"
            )
        return review_json(runtime, instruction, prompt, config["timeout_seconds"], schema=schema)
    headers = _http_headers(config, active_mode)
    if config["mode"] == "chat":
        url = config["base_url"] + "/chat/completions"
        body = {
            "model": config["model"],
            "temperature": 0,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            "response_format": {"type": "json_object"},
        }
    else:
        url = config["base_url"] + "/review"
        body = {"schema_version": "1.0", "instruction": instruction, "input": payload}
    # Fixed administrator-configured endpoint; no URL from documents or model output is followed.
    for attempt in range(2):
        try:
            with httpx.Client(
                timeout=httpx.Timeout(60, connect=10), follow_redirects=False
            ) as client:
                response = client.post(url, json=body, headers=headers)
                response.raise_for_status()
            if len(response.content) > 1024 * 1024:
                raise ValueError("模型响应超过上限")
            result = response.json()
            break
        except httpx.TransportError:
            # A single retry covers transient gateway disconnects; validation
            # failures are repaired below rather than reported as execution errors.
            if attempt:
                raise
    if config["mode"] == "chat":
        result = json.loads(result["choices"][0]["message"]["content"])
    return result


def material_model_config() -> tuple[str, str, str] | None:
    shared = os.getenv("AI_MODE", "rules") in ("rules", *_HTTP_REVIEW_MODES)
    shared_base = os.getenv("AI_BASE_URL") if shared else None
    base = (
        os.getenv("MATERIAL_MODEL_BASE_URL")
        or os.getenv("MODEL_BASE_URL")
        or shared_base
    )
    model = os.getenv("MATERIAL_MODEL_NAME") or os.getenv("MODEL_NAME")
    if not model and shared:
        model = os.getenv("AI_MODEL")
    if not base or not model:
        return None
    base = base.rstrip("/")
    model_base = (os.getenv("MODEL_BASE_URL") or shared_base or "").rstrip("/")
    key = os.getenv("MATERIAL_MODEL_API_KEY")
    if not key and base == model_base:
        key = os.getenv("MODEL_API_KEY")
    if not key and shared_base and base == shared_base.rstrip("/"):
        key = os.getenv("AI_API_KEY")
    return (base, model, key) if key else None


class MaterialModelEndpointError(ValueError):
    pass


def _model_url(base: str) -> str:
    try:
        parsed = urlsplit(base)
    except ValueError as exc:
        raise MaterialModelEndpointError("模型地址格式无效") from exc
    if not parsed.hostname or (
        parsed.scheme != "https"
        and not (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
        )
    ):
        raise MaterialModelEndpointError("模型地址必须使用 HTTPS，或本机 HTTP")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise MaterialModelEndpointError("模型地址不能包含凭据、查询参数或片段")
    return base + "/chat/completions"


def request_material_organization(config, instruction, source):
    from .transport import material_chat_content

    base, model, key = config
    body = {
        "model": model,
        "temperature": 0,
        "stream": os.getenv("MATERIAL_MODEL_STREAM", "1") == "1",
        "response_format": {"type": "json_object"},
        "max_tokens": 12000,
        "messages": [
            {"role": "system", "content": instruction},
            {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
        ],
    }
    return material_chat_content(_model_url(base), {"Authorization": f"Bearer {key}"}, body)
