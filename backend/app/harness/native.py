import json
import os
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from ..teacher_agent.contract import PlannerInvalidOutputError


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


def read_turn(root, role, owner, conversation, scope, marker):
    bucket = _bucket(root, role, owner, conversation, scope)
    try:
        if marker["bucket"] != bucket.name:
            return None
        with _log(bucket, marker).open("rb") as stream:
            stream.seek(marker["start"])
            data = stream.read(marker["end"] - marker["start"])
        if sha256(data).hexdigest() != marker["segment"]:
            return None
        question = _question(data, marker["mode"]) if marker.get("user_message") else None
        if "revision" in marker:
            path = bucket / f'{marker["segment"]}.answer'
            if path.is_symlink() or path.stat().st_size > 4 * 65536:
                return None
            revised = path.read_bytes()
            if sha256(revised).hexdigest() != marker["revision"]:
                return None
            return question, revised.decode()
        return question, _assistant(data, marker["mode"])
    except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError):
        return None


class NativeSession:
    def __init__(self, root, role, owner, conversation, scope, prior):
        self.bucket = _bucket(root, role, owner, conversation, scope)
        self.prior = prior

    def __enter__(self):
        self.tmp = None
        self.previous_id = None
        self.marker = None
        return self

    def __exit__(self, *exc):
        if self.tmp:
            self.tmp.cleanup()

    def same_authority(self, runtime):
        return bool(self.prior and self.prior.get("bucket") == self.bucket.name
                    and self.prior.get("provider") == _identity(runtime))

    def matches(self, runtime):
        return (self.same_authority(runtime) and not self.prior.get("revision")
                and not self.prior.get("invalid") and self.prior.get("location") == _digest(str(self.bucket)))

    def prepare(self, runtime):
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

    def _restore(self):
        marker = self.prior
        with _log(self.bucket, marker).open("rb") as stream:
            data = stream.read(marker["end"])
        if sha256(data).hexdigest() != marker["sha256"]:
            raise ValueError("session changed")
        path = self.directory / "session.jsonl"
        if self.mode == "dsh":
            project = marker["project"]
            if not project or Path(project).name != project or project == "..":
                raise ValueError("invalid project")
            path = self.directory / "sessions" / project / str(UUID(marker["id"])) / "session.v4.jsonl"
            path.parent.mkdir(parents=True)
        path.write_bytes(data)
        self.previous_id = marker["id"]

    def capture(self, text, question=None):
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
            start = self.prior["end"] if self.previous_id else 0
            if self.previous_id and (self.previous_id != sid or sha256(data[:start]).hexdigest() != self.prior["sha256"]):
                raise ValueError("history was replaced")
            if _assistant(data[start:], self.mode) != text.strip():
                raise ValueError("answer mismatch")
            self.marker = {"id": sid, "mode": self.mode, "provider": self.provider, "bucket": self.bucket.name,
                           "location": _digest(str(self.bucket)),
                           "start": start, "end": len(data), "sha256": sha256(data).hexdigest(),
                           "segment": sha256(data[start:]).hexdigest()}
            if question and _question(data[start:], self.mode) == question:
                self.marker["user_message"] = True
            if self.mode == "dsh":
                if self.path.parent.name != sid:
                    raise ValueError("session path mismatch")
                self.marker["project"] = self.path.parent.parent.name
            return self.marker
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError, RecursionError) as exc:
            raise PlannerInvalidOutputError("原生会话与本轮回答不一致，未保存本轮记录") from exc

    def save_revision(self, text):
        corrected = self.directory / "revision"
        corrected.write_bytes(text.encode())
        corrected.chmod(0o600)
        self.marker["revision"] = sha256(text.encode()).hexdigest()

    def publish(self):
        if self.marker:
            target = _log(self.bucket, self.marker)
            if not self.previous_id and target.exists():
                raise PlannerInvalidOutputError("原生会话标识重复")
            if "revision" in self.marker:
                os.replace(self.directory / "revision", self.bucket / f'{self.marker["segment"]}.answer')
            self.path.chmod(0o600)
            os.replace(self.path, target)
