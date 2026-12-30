"""Load local configuration without copying legacy credentials into this repo."""
import os
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

from dotenv import dotenv_values, load_dotenv


def validate_endpoint_url(base_url: str, *, allow_internal_http: bool = False) -> str:
    url = base_url.strip().rstrip("/")
    try:
        parsed = urlsplit(url)
        port = parsed.port
        if (parsed.scheme not in ("https", "http") or not parsed.hostname or port == 0
                or parsed.username is not None or parsed.password is not None
                or any(char in url for char in "?#\\") or any(char.isspace() for char in url)):
            raise ValueError
        if parsed.scheme == "http" and parsed.hostname not in ("localhost", "::1", "127.0.0.1") and not allow_internal_http:
            raise ValueError
    except ValueError:
        raise ValueError("服务地址无效或未启用安全传输") from None
    return url


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    mode: str
    executable: str
    api: str
    allow_internal_http: bool


RUNTIME_MODES = ("pi", "dsh")


def runtime_settings() -> RuntimeSettings:
    mode = os.getenv("AI_MODE", "pi")
    if mode not in RUNTIME_MODES:
        raise ValueError("请在部署前设置 AI_MODE=pi 或 dsh")
    allow_http = os.getenv("AI_ALLOW_INTERNAL_HTTP") == "1"
    base = validate_endpoint_url(os.getenv("AI_BASE_URL", ""), allow_internal_http=allow_http)
    model = os.getenv("AI_MODEL", "").strip()
    key = os.getenv("AI_API_KEY", "").strip()
    if not model or not key:
        raise ValueError("运行引擎需要配置 AI_MODEL 和 AI_API_KEY")
    api = os.getenv("AI_API", os.getenv("PI_API", "openai-completions")).strip()
    if api not in ("openai-completions", "openai-responses", "anthropic-messages"):
        raise ValueError("AI_API 模型协议无效")
    executable = os.getenv(f"{mode.upper()}_BIN", mode).strip()
    if not executable:
        raise ValueError("运行引擎路径不能为空")
    return RuntimeSettings(base, model, key, mode, executable, api, allow_http)


def load_model_settings(env_file: str | Path | None = None) -> None:
    env_file = Path(env_file or Path(__file__).resolve().parents[2] / ".env")
    load_dotenv(env_file)
    source = os.getenv("AI_CONFIG_FILE", "")
    if source and os.getenv("AI_MODE", "pi") != "rules":
        path = Path(source)
        if not path.is_absolute():
            path = env_file.parent / path
        if not path.is_file():
            raise ValueError("AI_CONFIG_FILE指定的本机配置文件不存在")
        # Only the model connection is shared, never database paths or other providers.
        values = dotenv_values(path, interpolate=False)
        for name in ("AI_BASE_URL", "AI_MODEL", "AI_API_KEY"):
            if values.get(name):
                os.environ.setdefault(name, values[name])
