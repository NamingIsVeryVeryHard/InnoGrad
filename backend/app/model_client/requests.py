"""Outbound model requests and execution configuration."""

import json
import os
from urllib.parse import urlsplit

import httpx

from .settings import RUNTIME_MODES, runtime_settings

PROMPT_VERSION = "review-assistant-2"
PARSER_VERSION = "mineru-local-ocr-4"
NATIVE_REVIEW_MODES = ("innoagent", *RUNTIME_MODES)
SEMANTIC_REVIEW_MODES = ("agent", "chat", *NATIVE_REVIEW_MODES)


def job_config(*, ordinary=True):
    mode = os.getenv("AI_MODE", "rules")
    if mode not in ("rules", *SEMANTIC_REVIEW_MODES):
        raise ValueError("AI_MODE 必须为 rules、chat、agent、innoagent、pi 或 dsh")
    dedicated_assessment = mode in NATIVE_REVIEW_MODES and not ordinary
    runtime = runtime_settings() if mode in RUNTIME_MODES and ordinary else None
    if runtime:
        base, model = runtime.base_url, runtime.model
    elif dedicated_assessment:
        mode = "chat"
        base = os.getenv("ASSESSMENT_MODEL_BASE_URL", "").rstrip("/")
        model = os.getenv("ASSESSMENT_MODEL_NAME", "")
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
    timeout_default, timeout_limit = (360, 450) if mode == "innoagent" else (180, 240)
    return {
        "workflow": os.getenv("REVIEW_WORKFLOW", "manual"),
        "mode": mode,
        "base_url": base,
        "model": model,
        **({"api": runtime.api} if runtime else {}),
        **({"model_profile": "assessment"} if dedicated_assessment else {}),
        "stream": os.getenv("AI_STREAM", "1") == "1",
        "timeout_seconds": min(
            timeout_limit,
            max(30, int(os.getenv("AI_TIMEOUT_SECONDS", str(timeout_default)))),
        ),
        "max_tokens": min(16384, max(1024, int(os.getenv("AI_MAX_TOKENS", "8192")))),
        "assessment_prompt_version": "annual-source-references-1",
        "prompt_version": PROMPT_VERSION,
        "parser_version": PARSER_VERSION,
        "rule_version": "manual-assist-1",
    }


def assessment_headers(config):
    dedicated = config.get("model_profile") == "assessment"
    if dedicated or os.getenv("AI_MODE") in NATIVE_REVIEW_MODES:
        base = os.getenv("ASSESSMENT_MODEL_BASE_URL", "").rstrip("/")
        key = (
            os.getenv("ASSESSMENT_MODEL_API_KEY")
            if config["mode"] == "chat" and config["base_url"].rstrip("/") == base
            else None
        )
    else:
        key = os.getenv("AI_API_KEY")
    return {"Authorization": f"Bearer {key}"} if key else {}


def request_submission_review(config, instruction, payload):
    if config["mode"] in RUNTIME_MODES or os.getenv("AI_MODE") in RUNTIME_MODES:
        from ..harness.runtime import review_json

        runtime = runtime_settings()
        if (config["mode"] != runtime.mode or config["base_url"] != runtime.base_url
                or config["model"] != runtime.model or config.get("api", config.get("pi_api")) != runtime.api):
            raise ValueError("材料审核配置已变更，请重新发起审核")
        return review_json(runtime, instruction, json.dumps(payload, ensure_ascii=False), int(config["timeout_seconds"]))
    key = os.getenv("AI_API_KEY", "")
    if "innoagent" in (config["mode"], os.getenv("AI_MODE")) and (
        config["mode"] != os.getenv("AI_MODE")
        or config["base_url"].rstrip("/") != os.getenv("AI_BASE_URL", "").rstrip("/")
    ):
        key = ""
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    if config["mode"] == "innoagent":
        from .innoagent import request_review

        return request_review(config, instruction, payload, headers)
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
    native_review = os.getenv("AI_MODE") in NATIVE_REVIEW_MODES
    shared_base = os.getenv("AI_BASE_URL") if not native_review else None
    base = (
        os.getenv("MATERIAL_MODEL_BASE_URL")
        or os.getenv("MODEL_BASE_URL")
        or shared_base
    )
    model = os.getenv("MATERIAL_MODEL_NAME") or os.getenv("MODEL_NAME")
    if not model and not native_review:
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
