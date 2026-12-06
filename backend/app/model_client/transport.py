"""Bounded streaming Chat Completions adapter; never logs credentials or bodies."""
import json
import os
import re
import time
import asyncio
import httpx

MAX_RESPONSE = 1024 * 1024


class ModelTimeout(httpx.ReadTimeout):
    def __init__(self, stage):
        super().__init__("模型请求超过总时限")
        self.stage = stage


def parse_object(content):
    text = content.strip()
    fenced = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", text, flags=re.I | re.S)
    if fenced:
        text = fenced.group(1)
    result = json.loads(text)
    if not isinstance(result, dict):
        raise ValueError("模型必须返回JSON对象")
    return result


def chat_json(config, payload, instruction):
    return asyncio.run(_chat_json(config, payload, instruction))


def report_progress(config, stage, **details):
    callback = config.get("_progress")
    if callback:
        callback(stage, **details)


async def _chat_json(config, payload, instruction):
    headers = {"Authorization": "Bearer " + os.environ["AI_API_KEY"]} if os.getenv("AI_API_KEY") else {}
    stream = config.get("stream", True)
    body = {"model": config["model"], "temperature": 0, "stream": stream,
            "max_tokens": config.get("max_tokens", 8192),
            "messages": [{"role": "system", "content": instruction},
                         {"role": "user", "content": json.dumps(payload, ensure_ascii=False)}]}
    deadline = config.get("_deadline", time.monotonic() + min(240, max(30, config.get("timeout_seconds", 180))))
    for attempt in range(2):
        received = False
        stage = "connecting"
        try:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise httpx.ReadTimeout("模型请求超过总时限")
            report_progress(config, stage, transport_attempt=attempt + 1)
            async with asyncio.timeout(remaining), httpx.AsyncClient(timeout=httpx.Timeout(remaining, connect=min(10, remaining)), follow_redirects=False) as client:
                async with client.stream("POST", config["base_url"].rstrip("/") + "/chat/completions", headers=headers, json=body) as response:
                    response.raise_for_status()
                    stage = "waiting_output"
                    report_progress(config, stage)
                    content, size, finished = [], 0, False
                    if stream and "text/event-stream" in response.headers.get("content-type", ""):
                        async for line in response.aiter_lines():
                            size += len(line.encode("utf-8"))
                            if size > MAX_RESPONSE:
                                raise ValueError("模型响应超出大小限制")
                            if time.monotonic() > deadline:
                                raise httpx.ReadTimeout("模型请求超过总时限")
                            if not line.startswith("data:"):
                                continue
                            event = line[5:].strip()
                            if event == "[DONE]":
                                finished = True
                                break
                            data = json.loads(event)
                            if data.get("error"):
                                raise ValueError("模型流返回错误事件")
                            choices = data.get("choices", [])
                            if not choices:
                                continue
                            choice = choices[0]
                            reason = choice.get("finish_reason")
                            if reason in ("length", "content_filter"):
                                raise ValueError("模型响应被截断或过滤")
                            finished = finished or reason == "stop"
                            chunk = choice.get("delta", {}).get("content")
                            if chunk:
                                if not received:
                                    stage = "generating"
                                    report_progress(config, stage)
                                received = True
                                content.append(chunk)
                        if not finished:
                            raise httpx.RemoteProtocolError("模型响应流提前中断")
                        report_progress(config, "validating")
                        return parse_object("".join(content))
                    chunks = []
                    async for chunk in response.aiter_bytes():
                        received = True
                        size += len(chunk)
                        if size > MAX_RESPONSE:
                            raise ValueError("模型响应超出大小限制")
                        if time.monotonic() > deadline:
                            raise httpx.ReadTimeout("模型请求超过总时限")
                        chunks.append(chunk)
                    result = json.loads(b"".join(chunks))
                    choice = result["choices"][0]
                    if choice.get("finish_reason") in ("length", "content_filter"):
                        raise ValueError("模型响应被截断或过滤")
                    report_progress(config, "validating")
                    return parse_object(choice["message"]["content"])
        except (TimeoutError, httpx.TimeoutException) as exc:
            report_progress(config, "model_timeout", failed_stage=stage)
            raise ModelTimeout(stage) from exc
        except (httpx.TransportError, httpx.HTTPStatusError) as exc:
            retryable = not isinstance(exc, httpx.HTTPStatusError) or exc.response.status_code in (408, 429, 500, 502, 503, 504)
            if attempt or received or not retryable or deadline - time.monotonic() < 10:
                raise
            report_progress(config, "network_retry")
            await asyncio.sleep(1)
