"""Launch one isolated acceptance service and record native review traffic."""
import base64
import importlib.util
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import sqlite3
import threading
from urllib.request import Request, build_opener, ProxyHandler
from urllib.error import HTTPError


def main():
    previous = Path(__file__).resolve().parents[1] / "uat-annual-20261206-cc95c7c/start.py"
    spec = importlib.util.spec_from_file_location("acceptance_service", previous)
    service = importlib.util.module_from_spec(spec)
    if not os.environ.get("UAT_DATA_DIR"):
        raise ValueError("Set UAT_DATA_DIR to a new isolated directory")
    spec.loader.exec_module(service)
    root = service.ROOT
    if root == previous.parent or previous.parent in root.parents:
        raise ValueError("Choose a directory outside the original audit")
    os.umask(0o077)
    root.mkdir(parents=True, exist_ok=True)
    native = f"http://127.0.0.1:{service.PORTS['review']}"
    by_workspace, by_session = {}, {}

    class Recorder(BaseHTTPRequestHandler):
        def forward(self):
            body = self.rfile.read(int(self.headers.get("content-length", 0)))
            request = Request(native + self.path, data=body or None, method=self.command,
                              headers={"Content-Type": self.headers.get("Content-Type", "application/json")})
            try:
                response = build_opener(ProxyHandler({})).open(request, timeout=245)
            except HTTPError as exc:
                response = exc
            with response:
                data = response.read()
                status = response.status
                media = response.headers.get("content-type", "application/octet-stream")
            if self.path == "/api/workspace/upload":
                upload = json.loads(body)
                inputs = {item["path"]: json.loads(base64.b64decode(item["dataBase64"]))
                          for item in upload["files"]}
                version = inputs["review-input.json"]["version_id"]
                with sqlite3.connect(f"file:{root}/acceptance.db?mode=ro", uri=True) as db:
                    job, attempt = db.execute(
                        "SELECT id, attempts FROM ai_jobs WHERE version_id=? AND status='running'", (version,)
                    ).fetchone()
                folder = root / "native-wire" / job / f"{attempt}-{upload['workspaceId']}"
                folder.mkdir(parents=True)
                by_workspace[upload["workspaceId"]] = folder
                for name in ("review-input.json", "review-output-schema.json"):
                    (folder / name).write_text(json.dumps(inputs[name], ensure_ascii=False, indent=2))
            elif self.path == "/api/sessions" and status < 300:
                session = json.loads(data)
                by_session[session["id"]] = by_workspace[json.loads(body)["workspaceId"]]
            elif self.path == "/api/chat/stream":
                chat = json.loads(body)
                folder = by_session[chat["sessionId"]]
                (folder / "chat.json").write_bytes(body)
                (folder / "response.sse").write_bytes(data)
                (folder / "http-status.txt").write_text(str(status))
            self.send_response(status)
            self.send_header("Content-Type", media)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_GET = do_POST = do_DELETE = forward

        def log_message(self, *_):
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Recorder) as proxy:
        app_env = service.app_env
        service.app_env = lambda provider: {
            **app_env(provider), "AI_BASE_URL": f"http://127.0.0.1:{proxy.server_port}",
        }
        threading.Thread(target=proxy.serve_forever, daemon=True).start()
        try:
            service.main()
        finally:
            proxy.shutdown()


if __name__ == "__main__":
    main()
