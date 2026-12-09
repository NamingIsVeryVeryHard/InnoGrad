#!/usr/bin/env bash
# Start the current checkout, not the portable demo copy.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
case "${1:-}" in
  --help|-h)
    echo '用法：bash code/start.sh [--setup]'
    echo '首次使用 --setup 创建 Python 环境并安装依赖；之后直接运行即可。'
    exit 0 ;;
  ''|--setup) ;;
  *) echo '未知参数，请使用 --help。' >&2; exit 2 ;;
esac
# The OCR lock is installed with Python 3.12, as on Windows.
PYTHON='' existing_python='' new_env=''
for env_dir in "$ROOT/.venv" "$ROOT/backend/.venv"; do
  if [[ -x "$env_dir/bin/python" ]]; then
    existing_python="${existing_python:-$env_dir/bin/python}"
    if "$env_dir/bin/python" -c 'import sys; sys.exit(sys.version_info[:2] != (3, 12))'; then
      PYTHON="$env_dir/bin/python"
      break
    fi
  elif [[ ! -e "$env_dir" ]]; then
    new_env="${new_env:-$env_dir}"
  fi
done
if [[ "${1:-}" == '--setup' ]]; then
  if [[ -z "$PYTHON" ]]; then
    if ! command -v python3.12 >/dev/null; then
      echo '安装锁定的 OCR 依赖需要 Python 3.12，请先安装 python3.12。' >&2
      exit 1
    fi
    if [[ -z "$new_env" ]]; then
      echo '两个虚拟环境目录均已占用。请先将一个旧环境移走，再执行 --setup。' >&2
      exit 1
    fi
    python3.12 -m venv "$new_env"
    PYTHON="$new_env/bin/python"
  fi
  "$PYTHON" -m pip install -r "$ROOT/backend/requirements.lock.txt"
else
  PYTHON="${PYTHON:-$existing_python}"
fi
if [[ ! -x "$PYTHON" ]]; then
  echo '尚未安装运行环境，请先执行：bash code/start.sh --setup' >&2
  exit 1
fi
if ! "$PYTHON" -c 'import uvicorn, fastapi, sqlalchemy, alembic, pydantic_settings, multipart, httpx, dotenv' 2>/dev/null; then
  echo '依赖不完整，请执行：bash code/start.sh --setup' >&2
  exit 1
fi
cd "$ROOT/frontend"
if [[ ! -x node_modules/.bin/vite || "${1:-}" == '--setup' ]]; then
  npm ci
fi
npm run build
cd "$ROOT/backend"
echo '正在启动当前仓库的前端、API 与 Worker。'
echo '前端：http://127.0.0.1:8000/prototype/'
echo 'API 文档：http://127.0.0.1:8000/docs'
echo '保持终端开启，按 Ctrl+C 停止。启动时自动升级数据库，不创建或重置账号。'
exec "$PYTHON" -m app.run_local
