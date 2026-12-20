"""隔离的 Chromium 验收服务，使用真实应用、Worker 和合成账号。"""

import json
import os
from pathlib import Path
import secrets
import socket
import sys
import tempfile
import threading


sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "backend"))


def main():
    with tempfile.TemporaryDirectory(prefix="innograd-annual-browser-") as directory:
        root = Path(directory)
        os.environ.update(
            DATABASE_URL=f"sqlite:///{root / 'test.db'}",
            FILE_ROOT=str(root / "files"),
            AI_MODE="pi" if "--native" in sys.argv[2:] else "agent",
            AI_BASE_URL=sys.argv[1],
            REVIEW_WORKFLOW="agent",
        )
        if "--native" not in sys.argv[2:]:
            os.environ["AI_API_KEY"] = ""
        import uvicorn
        from sqlalchemy import select
        from app.access import password_hash
        from app.db import Base, Supervision, User, WorkerHeartbeat, now
        from app.main import app
        from app.seed import seed
        from app.worker import drain, process_exports, run_ai

        factory = app.state.sessions
        Base.metadata.create_all(app.state.engine)
        credentials = seed(factory)
        with factory.begin() as session:
            student = session.scalar(select(User).where(User.username == "student1"))
            password = secrets.token_urlsafe(12)
            observer = User(
                username="observer", name="合成协同导师", role="teacher",
                password_hash=password_hash(password),
            )
            session.add(observer)
            session.flush()
            session.add(Supervision(teacher_id=observer.id, student_id=student.id, valid_from=now()))
            credentials[observer.username] = password

        stopping = threading.Event()

        def worker():
            while not stopping.wait(0.5):
                with factory.begin() as session:
                    session.merge(WorkerHeartbeat(id="main", last_seen=now()))
                run_ai(factory, app.state.file_root)
                drain(factory)
                process_exports(factory)

        thread = threading.Thread(target=worker, daemon=True)
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            sock.listen(128)
            server = uvicorn.Server(uvicorn.Config(app, log_level="error", access_log=False))
            thread.start()
            print(json.dumps({"port": sock.getsockname()[1], "credentials": credentials}), flush=True)
            try:
                server.run(sockets=[sock])
            finally:
                stopping.set()
                thread.join(5)


if __name__ == "__main__":
    main()
