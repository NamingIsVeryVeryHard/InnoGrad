"""Outbound model requests and execution configuration."""

import json
import os
from urllib.parse import urlsplit

import httpx

PROMPT_VERSION = "review-assistant-2"
PARSER_VERSION = "native-text-local-ocr-3"


def job_config():
    mode = os.getenv("AI_MODE", "rules")
    if mode not in ("rules", "chat", "agent"):
        raise ValueError("AI_MODE must be rules, chat or agent")
    base = os.getenv("AI_BASE_URL", "").rstrip("/")
    model = os.getenv("AI_MODEL", "")
    if mode != "rules" and (not base or (mode == "chat" and not model)):
        # Do not silently claim semantic analysis when configuration is absent.
        raise ValueError("AI_BASE_URL / AI_MODEL configuration is incomplete")
    parsed = urlsplit(base)
    if mode != "rules" and (
        parsed.scheme not in ("http", "https")
        or not parsed.hostname
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise ValueError("Invalid model endpoint")
    if (
        mode != "rules"
        and not base.startswith(("https://", "http://127.0.0.1:", "http://localhost:"))
        and os.getenv("AI_ALLOW_INTERNAL_HTTP") != "1"
    ):
        raise ValueError("Use HTTPS/local endpoint, or explicitly enable internal HTTP")
    return {
        "workflow": os.getenv("REVIEW_WORKFLOW", "manual"),
        "mode": mode,
        "base_url": base,
        "model": model,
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


def request_submission_review(config, instruction, payload):
    key = os.getenv("AI_API_KEY", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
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
    # Reuse the existing backend model configuration by default.  The
    # MATERIAL_MODEL_* names remain available when this pipeline needs a
    # separate provider, but duplicating a secret in .env is unnecessary.
    base = (
        os.getenv("MATERIAL_MODEL_BASE_URL")
        or os.getenv("MODEL_BASE_URL")
        or os.getenv("AI_BASE_URL")
    )
    model = (
        os.getenv("MATERIAL_MODEL_NAME")
        or os.getenv("MODEL_NAME")
        or os.getenv("AI_MODEL")
    )
    key = (
        os.getenv("MATERIAL_MODEL_API_KEY")
        or os.getenv("MODEL_API_KEY")
        or os.getenv("AI_API_KEY")
    )
    if not base or not model or not key:
        return None
    return base.rstrip("/"), model, key


def _model_url(base: str) -> str:
    parsed = urlsplit(base)
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and parsed.hostname in {"127.0.0.1", "localhost", "::1"}
    ):
        raise ValueError("模型地址必须使用 HTTPS，或本机 HTTP")
    if parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("模型地址不能包含凭据、查询参数或片段")
    return base + "/chat/completions"


def request_material_organization(config, instruction, source, *, fetch=None):
    base, model, key = config
    request = fetch or httpx.post
    return request(
        _model_url(base),
        headers={
            "content-type": "application/json",
            "authorization": f"Bearer {key}",
        },
        json={
            "model": model,
            "temperature": 0,
            "response_format": {"type": "json_object"},
            "max_tokens": 12000,
            "messages": [
                {"role": "system", "content": instruction},
                {"role": "user", "content": json.dumps(source, ensure_ascii=False)},
            ],
        },
        timeout=120,
        follow_redirects=False,
    )
