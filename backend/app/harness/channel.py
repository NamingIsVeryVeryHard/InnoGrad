"""Local engine lifetime and exclusive handoff between committed turns."""

import atexit
import os
import select
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock, Timer, current_thread
from typing import Protocol
from uuid import uuid4


class Channel(Protocol):
    def send(self, packet: dict[str, object]) -> None: ...
    def read(
        self, on_wait: "Callable[[], None] | None" = None
    ) -> dict[str, object]: ...
    @property
    def buffered(self) -> bool: ...


class LocalProcess:
    def __init__(
        self, command: Sequence[str | Path], env: dict[str, str], cwd: Path
    ) -> None:
        reader, self.owner = os.pipe()
        try:
            self.process = subprocess.Popen(
                [
                    sys.executable,
                    "-IS",
                    Path(__file__).with_name("guardian.py"),
                    str(reader),
                    *command,
                ],
                env=env,
                cwd=cwd,
                pass_fds=(reader,),
                start_new_session=True,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            )
        except BaseException:
            os.close(self.owner)
            raise
        finally:
            os.close(reader)

    def ready(self) -> bool:
        pipe = self.process.stdout
        if pipe is None or self.process.poll() is not None:
            return False
        poll = select.poll()
        poll.register(pipe, select.POLLIN)
        return not poll.poll(0)

    def close(self) -> None:
        if self.owner >= 0:
            os.close(self.owner)
            self.owner = -1
            self.process.wait()
            if self.process.stdin:
                self.process.stdin.close()
            if self.process.stdout:
                self.process.stdout.close()


class Workspace:
    def __init__(self, bucket: Path) -> None:
        self.tmp = TemporaryDirectory(dir=bucket)
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(mode=0o700)
        self.grant_file = f"{uuid4()}.jsonl"
        self.engine: LocalProcess | None = None
        self.config = ""
        self.sequence = 0

    def stop(self) -> None:
        self.sequence = 0
        if self.engine:
            self.engine.close()
            self.engine = None

    def close(self) -> None:
        self.stop()
        self.tmp.cleanup()


_IDLE_SECONDS = 60
_MAX_IDLE = 8
_lock = Lock()
_idle: dict[Path, tuple[dict[str, object], Workspace, Timer]] = {}


def _expire(bucket: Path, workspace: Workspace) -> None:
    with _lock:
        entry = _idle.get(bucket)
        if not entry or entry[2] is not current_thread():
            return
        del _idle[bucket]
    workspace.close()


def checkout(bucket: Path, prior: dict[str, object] | None) -> Workspace:
    with _lock:
        entry = _idle.pop(bucket, None)
    if entry:
        marker, workspace, timer = entry
        timer.cancel()
        if marker == prior and workspace.engine and workspace.engine.ready():
            return workspace
        workspace.close()
    return Workspace(bucket)


def release(bucket: Path, marker: dict[str, object], workspace: Workspace) -> None:
    timer = Timer(_IDLE_SECONDS, _expire, (bucket, workspace))
    timer.daemon = True
    with _lock:
        old = _idle.pop(bucket, None)
        evicted = _idle.pop(next(iter(_idle))) if len(_idle) >= _MAX_IDLE else None
        _idle[bucket] = (marker.copy(), workspace, timer)
        timer.start()
    for entry in (old, evicted):
        if entry:
            entry[2].cancel()
            entry[1].close()


@atexit.register
def close_idle() -> None:
    with _lock:
        entries = list(_idle.values())
        _idle.clear()
    for _, workspace, timer in entries:
        timer.cancel()
        workspace.close()
