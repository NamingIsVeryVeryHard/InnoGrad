import json
import os
from pathlib import Path
import shutil
import signal
import socket
import subprocess
import sys
import time
from urllib.request import urlopen


SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = Path(os.getenv("UAT_DATA_DIR", SCRIPT_DIR)).resolve()
REPO = SCRIPT_DIR.parents[1]
BACKEND = REPO / "backend"
RUNTIME = Path.home() / "Development/inno-agent-audit-20261015"
NATIVE = RUNTIME / "apps/inno-agent"
SOURCE = REPO / "runtime/innoagent/config/config.json"
PORT_SHIFT = int(os.getenv("UAT_PORT_SHIFT", "0"))
PORTS = {"api": 18080 + PORT_SHIFT, "review": 18107 + PORT_SHIFT, "teacher": 18108 + PORT_SHIFT}
URL = "http://127.0.0.1"
MODEL = os.getenv("UAT_MODEL", "ecnu/ecnu-qwen-flash")


def private_json(path, data):
    with os.fdopen(
        os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w"
    ) as output:
        json.dump(data, output, ensure_ascii=False, indent=2)


def ready(url):
    for attempt in range(100):
        try:
            with urlopen(url, timeout=1) as response:
                if response.status == 200:
                    return
        except OSError:
            time.sleep(0.2)
    raise RuntimeError(f"Service unavailable at {url}")


def native_config(name, provider_name, provider):
    home = ROOT / name
    config = home / "config"
    (config / "extensions").mkdir(parents=True, exist_ok=True)
    (home / "workspace").mkdir(exist_ok=True)
    settings = {
        "defaultProvider": provider_name,
        "defaultModel": MODEL,
        "providers": {provider_name: provider},
        "memory": {f"l{level}Enabled": False for level in (1, 2, 3)},
        "subagents": {"enabled": False},
        "mcp": {"enabled": name == "teacher"},
        "plugins": {
            plugin: {"enabled": False}
            for plugin in ("webAccess", "codemode", "todo", "computerUse")
        },
    }
    skill = "teacher-query-planner" if name == "teacher" else "submission-review"
    shutil.copytree(BACKEND / "skills" / skill, home / "skills" / skill, dirs_exist_ok=True)
    private_json(config / "config.json", settings)
    if name == "teacher":
        shutil.copy(
            BACKEND / "skills" / skill / "extensions/teacher-query-planner.ts",
            config / "extensions",
        )
        private_json(config / "settings.json", {"defaultTools": []})
        private_json(config / "mcp-adapter.json", {
            "mcpServers": {},
            "settings": {"allowInstall": False, "namespaceProxyTools": False},
        })
    if not (home / "node_modules").exists():
        (home / "node_modules").symlink_to(RUNTIME / "node_modules", target_is_directory=True)
    return home


def app_env(provider):
    return {
        **os.environ,
        "DATABASE_URL": f"sqlite:///{ROOT / 'acceptance.db'}",
        "FILE_ROOT": str(ROOT / "files"),
        "REVIEW_WORKFLOW": "agent",
        "AI_MODE": "innoagent",
        "AI_MODEL": MODEL,
        "AI_BASE_URL": f"{URL}:{PORTS['review']}",
        "AI_API_KEY": "",
        "AI_TIMEOUT_SECONDS": "240",
        "AI_ALLOW_INTERNAL_HTTP": "1",
        "ASSESSMENT_MODEL_BASE_URL": provider["baseUrl"],
        "ASSESSMENT_MODEL_NAME": MODEL,
        "ASSESSMENT_MODEL_API_KEY": provider["apiKey"],
        "MATERIAL_MODEL_BASE_URL": provider["baseUrl"],
        "MATERIAL_MODEL_NAME": MODEL,
        "MATERIAL_MODEL_API_KEY": provider["apiKey"],
        "TEACHER_AGENT_MODE": "innoagent",
        "TEACHER_AGENT_BASE_URL": f"{URL}:{PORTS['teacher']}",
        "TEACHER_AGENT_MODEL": MODEL,
        "TEACHER_AGENT_GRANT_DIR": str(ROOT / "teacher/grants"),
        "TEACHER_AGENT_API_KEY": "",
        "PYTHONUNBUFFERED": "1",
    }


def main():
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    source = json.loads(SOURCE.read_text())
    provider_name = source["defaultProvider"]
    provider = source["providers"][provider_name]
    env = app_env(provider)
    python = str(BACKEND / ".venv/bin/python")
    if sys.argv[1:] == ["--worker"]:
        os.chdir(BACKEND)
        os.execve(python, [python, "-m", "app.worker"], env)
    for port in PORTS.values():
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", port))
    if MODEL not in [entry["id"] for entry in provider["models"]]:
        model_shape = next(entry for entry in provider["models"] if entry["id"] == source["defaultModel"])
        provider["models"].append({**model_shape, "id": MODEL, "name": MODEL})
    homes = {name: native_config(name, provider_name, provider) for name in ("review", "teacher")}
    grants = homes["teacher"] / "grants"
    grants.mkdir(exist_ok=True)
    app_url = f"{URL}:{PORTS['api']}"
    with (ROOT / "migrations.log").open("a") as output:
        subprocess.run([python, "-m", "alembic", "upgrade", "head"], cwd=BACKEND,
                       env=env, stdout=output, stderr=subprocess.STDOUT, check=True)
    if not (ROOT / "accounts.txt").exists():
        with (ROOT / "accounts.txt").open("x") as output:
            subprocess.run([python, "-m", "app.seed"], cwd=BACKEND, env=env, stdout=output, check=True)

    processes = {}

    def start(name, command, cwd, process_env):
        with (ROOT / f"{name}.log").open("a") as output:
            processes[name] = subprocess.Popen(
                command, cwd=cwd, env=process_env, stdout=output, stderr=subprocess.STDOUT
            )

    def stop(*_):
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
        for process in processes.values():
            process.wait(timeout=10)

    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    signal.signal(signal.SIGINT, lambda *_: sys.exit(0))
    try:
        forwarded = os.getenv("UAT_REVIEW_TARGET")
        if forwarded:
            start("fault-proxy", [python, str(SCRIPT_DIR / "fault_proxy.py"),
                                  str(PORTS["review"]), forwarded, str(ROOT)],
                  ROOT, env)
            ready(f"{URL}:{PORTS['review']}/api/settings")
        for name, home in ((name, home) for name, home in homes.items() if name != "review" or not forwarded):
            start(name, ["node", "--require", str(SCRIPT_DIR / "loopback.cjs"),
                         str(NATIVE / "dist/server.js"), "--home", str(home),
                         "--workspace", str(home / "workspace"), "--port", str(PORTS[name])],
                  home, {**os.environ, "PI_OFFLINE": "1", "UAT_LOOPBACK_PORT": str(PORTS[name]),
                         "TEACHER_AGENT_GRANT_DIR": str(grants),
                         "TEACHER_AGENT_MCP_URL": app_url + "/api/v1/teacher-agent/mcp",
                         "TEACHER_AGENT_MCP_ADAPTER": str(NATIVE / "node_modules/pi-mcp-adapter/index.ts")})
            ready(f"{URL}:{PORTS[name]}/api/settings")
        start("api", [python, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1",
                      "--port", str(PORTS["api"])], BACKEND, env)
        ready(app_url + "/health")
        start("worker-1", [python, "-m", "app.worker"], BACKEND, env)
        private_json(ROOT / "services.json", {
            "url": app_url, "model": MODEL, "supervisor": os.getpid(),
            "pids": {name: process.pid for name, process in processes.items()},
        })
        print(f"Ready {app_url} via {MODEL}", flush=True)
        while all(process.poll() is None for process in processes.values()):
            time.sleep(1)
        raise RuntimeError(f"Unexpected service exit: {[(name, p.poll()) for name, p in processes.items()]}")
    finally:
        stop()


if __name__ == "__main__":
    main()
