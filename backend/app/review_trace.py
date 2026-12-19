"""Allowlisted diagnostics for one review attempt. Never format exception values."""

import hashlib
import json
import logging
import os
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import cast
from uuid import uuid4

from .db import AIJob, now

logger = logging.getLogger(__name__)
_instance = uuid4().hex
_active: ContextVar["ReviewTrace | None"] = ContextVar("review_trace", default=None)


def config_id(config: Mapping[str, object]) -> str:
    identity = [
        config.get("mode"),
        config.get("base_url"),
        config.get("model"),
        config.get("api", config.get("pi_api")),
    ]
    return hashlib.sha256(json.dumps(identity).encode()).hexdigest()[:16]


def stage(name: str) -> None:
    trace = _active.get()
    if trace is not None:
        trace.enter(name)
        if name in ("pi_handshake", "pi_response", "service_retry", "json_retry"):
            trace.log("running")


def unverified_evidence() -> None:
    trace = _active.get()
    if trace is not None:
        trace.fields.update(code="evidence", failed_stage="evidence", retryable=False)


class ReviewTrace:
    def __init__(self, job: AIJob) -> None:
        config = cast(dict[str, object], job.config)
        self.fields: dict[str, object] = {
            "worker": _instance,
            "pid": os.getpid(),
            "job_id": job.id,
            "version_id": job.version_id,
            "submission_id": job.submission_id,
            "attempt": job.attempts,
            "model": config.get("model"),
            "config_id": config_id(config),
            "worker_config_id": config_id(
                {
                    "mode": os.getenv("AI_MODE", "rules"),
                    "base_url": os.getenv("AI_BASE_URL", "").strip().rstrip("/"),
                    "model": os.getenv("AI_MODEL", "").strip(),
                    "api": os.getenv(
                        "AI_API", os.getenv("PI_API", "openai-completions")
                    ).strip(),
                }
            ),
        }
        self.current = "claim"
        self.started = time.monotonic()
        self.timings: dict[str, float] = {}

    @contextmanager
    def active(self) -> Generator[None]:
        token = _active.set(self)
        try:
            yield
        finally:
            _active.reset(token)

    def enter(self, name: str) -> None:
        instant = time.monotonic()
        self.timings[self.current] = round(
            self.timings.get(self.current, 0) + (instant - self.started) * 1000, 2
        )
        self.started = instant
        self.current = name

    def failure(self, exc: Exception, code: str, retryable: bool) -> None:
        cause = exc.__cause__ or exc
        frame = cause.__traceback__
        origin = ""
        while frame:
            location = frame.tb_frame.f_code
            path = Path(location.co_filename)
            if not origin or Path(__file__).parent in path.parents:
                origin = f"{path.name}:{location.co_name}:{frame.tb_lineno}"
            frame = frame.tb_next
        self.fields.update(
            failed_stage=self.current,
            code=code,
            error_type=type(cause).__name__,
            origin=origin,
            retryable=retryable,
        )

    def log(self, outcome: str) -> None:
        self.enter(self.current)
        logger.log(
            logging.WARNING if "code" in self.fields else logging.INFO,
            json.dumps(
                {
                    **self.fields,
                    "stage": self.current,
                    "time": now(),
                    "elapsed_ms": self.timings,
                    "outcome": outcome,
                }
            ),
        )
