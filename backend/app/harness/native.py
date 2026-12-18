import json
import os
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Self
from uuid import UUID

from ..model_client.settings import RuntimeSettings
from .contracts import PlannerInvalidOutputError


MAX_LOG = 64 * 1024 * 1024


def _digest(*values):
    return sha256(json.dumps(values, ensure_ascii=False).encode()).hexdigest()


def _bucket(root, role, owner, conversation, scope):
    return Path(root).absolute() / _digest(role, owner, conversation, scope)


def _identity(runtime):
    return _digest(runtime.mode, runtime.api, runtime.base_url, runtime.model)


def _question(data, mode):
    messages = []
    for line in data.splitlines():
        entry = json.loads(line)
        if mode == "pi" and entry.get("type") == "message" and entry["message"].get("role") == "user":
            content = entry["message"]["content"]
        elif mode == "dsh" and entry.get("type") == "user/message" and entry["data"]["source"]["kind"] == "user":
            content = entry["data"]["content"]
        else:
            continue
        text = "".join(block["text"] for block in content if block["type"] == "text")
        if not messages:
            text = json.loads(text.rsplit("\n", 1)[-1])["user_message"]
        messages.append(text)
    return "\n".join(messages)


def _assistant(data, mode):
    for line in reversed(data.splitlines()):
        entry = json.loads(line)
        if mode == "pi" and entry.get("type") == "message":
            message = entry["message"]
        elif mode == "dsh" and entry.get("type") == "assistant/message":
            message = entry["data"]["message"]
        else:
            continue
        if message.get("role") == "assistant":
            return "".join(block["text"] for block in message["content"] if block["type"] == "text").strip()
    raise ValueError("missing assistant message")


def _log(bucket, marker):
    path = bucket / f'{UUID(marker["id"])}.jsonl'
    if (bucket.parent.is_symlink() or bucket.is_symlink() or path.is_symlink()
            or not 0 <= marker["start"] < marker["end"] <= MAX_LOG):
        raise ValueError("invalid session checkpoint")
    return path


def read_turn(
    root: str | Path, role: str, owner: str, conversation: str, scope: str, marker: Mapping[str, object] | None,
) -> tuple[str | None, str] | None:
    if not marker or "revision" in marker or marker.get("invalid"):
        return None
    bucket = _bucket(root, role, owner, conversation, scope)
    try:
        if marker["bucket"] != bucket.name:
            return None
        start = int(str(marker["start"]))
        end = int(str(marker["end"]))
        mode = str(marker["mode"])
        with _log(bucket, marker).open("rb") as stream:
            stream.seek(start)
            data = stream.read(end - start)
        if sha256(data).hexdigest() != marker["segment"]:
            return None
        raw_qb = marker.get("question_bytes")
        question_bytes: int | None = None
        if raw_qb is not None:
            if type(raw_qb) is not int or not 0 < raw_qb <= len(data):
                return None
            question_bytes = raw_qb
        question = _question(data[:question_bytes], mode) if marker.get("user_message") else None
        return question, _assistant(data, mode)
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        return None


class NativeSession:
    def __init__(
        self, root: str | Path, role: str, owner: str, conversation: str, scope: str,
        prior: dict[str, object] | None,
    ) -> None:
        self.bucket = _bucket(root, role, owner, conversation, scope)
        self.prior: dict[str, object] | None = prior
        self.tmp: TemporaryDirectory[str] | None = None
        self.previous_id: str | None = None
        self.marker: dict[str, object] | None = None
        self.mode: str = ""
        self.provider: str = ""

    def __enter__(self) -> Self:
        self.tmp = None
        self.previous_id = None
        self.marker = None
        return self

    def reset(self) -> None:
        if self.tmp:
            self.tmp.cleanup()
        self.tmp = None
        self.previous_id = None
        self.marker = None

    def __exit__(self, *exc: object) -> None:
        self.reset()

    def same_authority(self, runtime: RuntimeSettings) -> bool:
        return bool(self.prior and self.prior.get("bucket") == self.bucket.name
                    and self.prior.get("provider") == _identity(runtime))

    def matches(self, runtime: RuntimeSettings) -> bool:
        return bool(self.prior and self.same_authority(runtime) and "revision" not in self.prior
                    and not self.prior.get("invalid") and self.prior.get("location") == _digest(str(self.bucket)))

    def prepare(self, runtime: RuntimeSettings) -> Path:
        self.reset()
        self.mode = runtime.mode
        self.provider = _identity(runtime)
        try:
            if self.bucket.parent.is_symlink():
                raise ValueError("unsafe session root")
            self.bucket.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self.bucket.mkdir(mode=0o700, exist_ok=True)
            work = self.bucket / "work"
            if self.bucket.is_symlink() or work.is_symlink() or self.bucket.stat().st_mode & 0o077:
                raise ValueError("unsafe session directory")
            work.mkdir(mode=0o700, exist_ok=True)
            self.tmp = TemporaryDirectory(dir=self.bucket)
            self.directory = Path(self.tmp.name)
            if self.matches(runtime):
                self._restore()
            return self.directory
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            raise PlannerInvalidOutputError("原生会话无法恢复，请新建对话") from exc

    def _restore(self) -> None:
        marker = self.prior
        if marker is None:
            raise ValueError("missing prior session")
        end = int(str(marker["end"]))
        with _log(self.bucket, marker).open("rb") as stream:
            data = stream.read(end)
        if sha256(data).hexdigest() != marker["sha256"]:
            raise ValueError("session changed")
        path = self.directory / "session.jsonl"
        if self.mode == "dsh":
            project = str(marker["project"])
            if not project or Path(project).name != project or project == "..":
                raise ValueError("invalid project")
            path = self.directory / "sessions" / project / str(UUID(str(marker["id"]))) / "session.v4.jsonl"
            path.parent.mkdir(parents=True)
        path.write_bytes(data)
        self.previous_id = str(marker["id"])

    def capture(self, text: str, question: str | None = None) -> dict[str, object] | None:
        if not self.tmp:
            return None
        try:
            pattern = "session.jsonl" if self.mode == "pi" else "sessions/*/*/session.v4.jsonl"
            self.path, = self.directory.glob(pattern)
            if self.path.resolve() != self.path or self.path.stat().st_size > MAX_LOG:
                raise ValueError("invalid session file")
            data = self.path.read_bytes()
            header = json.loads(data.partition(b"\n")[0])
            sid = str(UUID(header["id"]))
            if header["type"] != "session" or header["version"] != (3 if self.mode == "pi" else 4):
                raise ValueError("unexpected session format")
            start = int(str(self.prior["end"])) if self.previous_id and self.prior else 0
            if self.previous_id and self.prior and (
                self.previous_id != sid or sha256(data[:start]).hexdigest() != self.prior["sha256"]
            ):
                raise ValueError("history was replaced")
            draft = self.marker
            if draft:
                boundary = int(str(draft["end"]))
                if draft["id"] != sid or sha256(data[:boundary]).hexdigest() != draft["sha256"]:
                    raise ValueError("draft was replaced")
            else:
                boundary = start
            if _assistant(data[boundary:], self.mode) != text.strip():
                raise ValueError("answer mismatch")
            self.marker = {"id": sid, "mode": self.mode, "provider": self.provider, "bucket": self.bucket.name,
                           "location": _digest(str(self.bucket)),
                           "start": start, "end": len(data), "sha256": sha256(data).hexdigest(),
                           "segment": sha256(data[start:]).hexdigest()}
            if draft:
                if draft.get("user_message"):
                    qb = int(str(draft["question_bytes"])) if "question_bytes" in draft else boundary - start
                    if question is None or _question(data[start:start + qb], self.mode) == question:
                        self.marker["question_bytes"] = qb
                        self.marker["user_message"] = True
            elif question and _question(data[start:], self.mode) == question:
                self.marker["user_message"] = True
            if self.mode == "dsh":
                if self.path.parent.name != sid:
                    raise ValueError("session path mismatch")
                self.marker["project"] = self.path.parent.parent.name
            return self.marker
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError) as exc:
            raise PlannerInvalidOutputError("原生会话与本轮回答不一致，未保存本轮记录") from exc

    def resume_draft(self, runtime: RuntimeSettings) -> tuple[Path, str]:
        if not self.tmp or not self.marker or self.provider != _identity(runtime):
            raise PlannerInvalidOutputError("当前会话没有可重试的回答")
        return self.directory, str(self.marker["id"])

    def publish(self):
        if self.marker:
            target = _log(self.bucket, self.marker)
            if not self.previous_id and target.exists():
                raise PlannerInvalidOutputError("原生会话标识重复")
            self.path.chmod(0o600)
            os.replace(self.path, target)
