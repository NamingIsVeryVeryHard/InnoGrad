"""Disposable server for real-browser integration tests; synthetic accounts only."""
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ.update(MINERU_BASE_URL="", AI_MODE="rules", REVIEW_WORKFLOW="manual")
for key in ("AI_API_KEY", "AI_BASE_URL", "AI_MODEL"):
    os.environ.pop(key, None)


def main():
    import uvicorn
    from app.main import create_app
    from app.db import Base
    from app.seed import seed
    from app.worker import drain
    from app.submissions.attachment_analysis import run_analysis

    with tempfile.TemporaryDirectory(prefix="innograd-assessment-browser-") as directory:
        root = Path(directory)
        app = create_app(f"sqlite:///{root / 'test.db'}", root / "files")
        Base.metadata.create_all(app.state.engine)
        credentials = seed(app.state.sessions)
        sock = socket.socket()
        sock.bind(("127.0.0.1", 0))
        sock.listen(128)
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
        stopping = threading.Event()

        def worker():
            while not stopping.wait(.2):
                drain(app.state.sessions)
                run_analysis(app.state.sessions, app.state.file_root)

        thread = threading.Thread(target=worker, daemon=True)
        thread.start()
        # Captured privately by the test runner, never saved to the repository.
        print(json.dumps({"port": sock.getsockname()[1], "credentials": credentials}), flush=True)
        try:
            server.run(sockets=[sock])
        finally:
            stopping.set()
            thread.join(5)
            app.state.engine.dispose()


if __name__ == "__main__":
    main()
