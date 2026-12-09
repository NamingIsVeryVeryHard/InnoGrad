"""Load local configuration without copying legacy credentials into this repo."""
import os
from pathlib import Path
from dotenv import dotenv_values, load_dotenv


def load_model_settings(env_file=None):
    env_file = Path(env_file or Path(__file__).resolve().parents[2] / ".env")
    load_dotenv(env_file)
    source = os.getenv("AI_CONFIG_FILE", "")
    if source and os.getenv("AI_MODE", "rules") != "rules":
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
