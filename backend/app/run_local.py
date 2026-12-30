"""Start API + worker together; never seed or overwrite accounts."""

import json
import os
from datetime import datetime, timezone
import signal
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path


def main() -> None:
    from .model_client import settings

    settings.load_model_settings()
    services = {"main": "app.worker"}
    if os.getenv("HARNESS_RUNNER") == "1":
        services["harness"] = "app.harness.runner"
    children: list[subprocess.Popen[bytes]] = []
    root = Path(__file__).resolve().parents[1]
    workbench = root.parent / "frontend" / "dist" / "prototype" / "index.html"
    if not workbench.is_file():
        raise SystemExit("缺少工作台构建产物。请在仓库根目录执行 bash code/start.sh。")

    url = "http://127.0.0.1:8000/prototype/"
    try:
        with urllib.request.urlopen(
            "http://127.0.0.1:8000/health", timeout=2
        ) as response:
            if response.status != 200 or json.load(response).get("status") != "ok":
                raise SystemExit("端口 8000 的服务未通过健康检查。")
            try:
                with urllib.request.urlopen(url, timeout=2) as workbench_response:
                    workbench_ready = workbench_response.status == 200
            except OSError:
                workbench_ready = False
            if not workbench_ready:
                raise SystemExit(
                    "端口 8000 上的 API 无法提供 /prototype/。"
                    "请在原终端停止该 API，再从仓库根目录执行 bash code/start.sh。"
                )
            from .db import connect, WorkerHeartbeat

            engine, factory = connect()
            with factory() as session:
                for name in list(services):
                    pulse = session.get(WorkerHeartbeat, name)
                    if (
                        pulse
                        and (
                            datetime.now(timezone.utc)
                            - datetime.fromisoformat(pulse.last_seen)
                        ).total_seconds()
                        < 30
                    ):
                        del services[name]
            engine.dispose()
            if not services:
                webbrowser.open(url)
                print("业务服务与后台进程已运行。")
                return
    except OSError:
        subprocess.run(
            [sys.executable, "-m", "alembic", "upgrade", "head"], cwd=root, check=True
        )
        children.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "app.main:app",
                    "--host",
                    "127.0.0.1",
                    "--port",
                    "8000",
                ],
                cwd=root,
            )
        )

    def stop(*_: object, status: int = 0) -> None:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
        raise SystemExit(status)

    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)
    if children:
        for _ in range(30):
            if children[0].poll() is not None:
                stop(status=1)
            try:
                urllib.request.urlopen(url, timeout=1).close()
                break
            except OSError:
                time.sleep(0.3)
        else:
            stop(status=1)
    try:
        for module in services.values():
            children.append(subprocess.Popen([sys.executable, "-m", module], cwd=root))
    except OSError:
        stop(status=1)
    webbrowser.open(url)
    print("API 与后台进程已启动。保持终端开启；Ctrl+C 安全退出。")
    while all(child.poll() is None for child in children):
        time.sleep(1)
    stop(status=1)


if __name__ == "__main__":
    main()
