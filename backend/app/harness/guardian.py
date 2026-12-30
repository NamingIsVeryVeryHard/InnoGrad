"""Own one engine process group even if the Runner is killed or the engine freezes."""

import os
import select
import signal
import subprocess
import sys


def supervise(owner: int, command: list[str]) -> None:
    # Only the Runner holds the write end. The engine inherits the protocol pipes.
    with subprocess.Popen(command, start_new_session=True, umask=0o077) as engine:
        os.close(0)
        os.close(1)
        poll = select.poll()
        poll.register(owner, select.POLLIN)
        try:
            while engine.poll() is None and not poll.poll(250):
                pass
        finally:
            try:
                os.killpg(engine.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


if __name__ == "__main__":
    supervise(int(sys.argv[1]), sys.argv[2:])
