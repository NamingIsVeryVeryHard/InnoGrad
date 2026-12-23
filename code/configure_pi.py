"""Enable the local Pi teacher assistant using an existing Chat Completions connection."""
import os
from pathlib import Path
import shutil
import sys
import tempfile

from dotenv import dotenv_values, set_key

BACKEND = Path(__file__).resolve().parents[1] / "backend"
sys.path.insert(0, str(BACKEND))

from app.model_client.settings import validate_endpoint_url


def configure(path: Path, default_pi: Path) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError("请使用本地 backend/.env 普通文件")
    config = dotenv_values(path)
    if config.get("AI_MODE") not in ("chat", "pi"):
        raise ValueError("仅支持已有的 chat 或 pi 配置，不更改其他运行模式")
    protocol = config.get("AI_API", config.get("PI_API", "openai-completions"))
    if protocol != "openai-completions":
        raise ValueError("请按现有模型协议手动配置 Pi")
    validate_endpoint_url(config.get("AI_BASE_URL") or "")
    if not all((config.get(k) or "").strip() for k in ("AI_MODEL", "AI_API_KEY")):
        raise ValueError("请先配置 AI_MODEL 和 AI_API_KEY")
    pi = shutil.which(config.get("PI_BIN") or str(default_pi))
    if not pi or not shutil.which("node"):
        raise ValueError("请先安装 Node 和 Pi，或检查 PI_BIN")
    callback = config.get("TEACHER_AGENT_MCP_URL") or (
        "http://127.0.0.1:8000/api/v1/teacher-agent/mcp"
    )
    validate_endpoint_url(callback)
    updates = {
        "AI_MODE": "pi",
        "PI_BIN": str(Path(pi).absolute()),
        "AI_API": "openai-completions",
        "TEACHER_AGENT_MCP_URL": callback,
    }
    # Native review does not implicitly share its connection with material organization.
    material = [
        config.get("MATERIAL_MODEL_" + field) or config.get("MODEL_" + field)
        for field in ("BASE_URL", "NAME", "API_KEY")
    ]
    if config["AI_MODE"] == "chat" and any(material) and not all(material):
        raise ValueError("切换前请补齐独立材料整理服务的地址、模型名和密钥")
    if config["AI_MODE"] == "chat" and not any(material):
        updates.update(
            MATERIAL_MODEL_BASE_URL="${AI_BASE_URL}",
            MATERIAL_MODEL_NAME="${AI_MODEL}",
            MATERIAL_MODEL_API_KEY="${AI_API_KEY}",
        )
    with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / ".env"
        shutil.copyfile(path, candidate)
        candidate.chmod(0o600)
        for key, value in updates.items():
            set_key(candidate, key, value)
        result = dotenv_values(candidate)
        for key in ("AI_BASE_URL", "AI_MODEL", "AI_API_KEY", "REVIEW_WORKFLOW"):
            if result.get(key) != config.get(key):
                raise ValueError("模型连接或审核流程发生意外变化，未写入配置")
        candidate.chmod(0o600)
        os.replace(candidate, path)


if __name__ == "__main__":
    try:
        configure(
            BACKEND / ".env",
            Path.home() / ".local/share/innograd-agent/node_modules/.bin/pi",
        )
    except (ValueError, OSError) as exc:
        raise SystemExit(str(exc)) from None
    print("Pi 配置已更新，请重启 API 和 Worker。")
