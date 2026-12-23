#!/usr/bin/env bash
# Start only the isolated SQLite review app. Never migrate the development DB.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
root="$PWD"
review="$root/backend/runtime/portrait-review"
python="$root/backend/.venv/bin/python"
if [[ ! -x "$python" ]]; then python="$root/.venv/bin/python"; fi
if [[ ! -x "$python" ]]; then
  python3.12 -m venv "$root/backend/.venv"
  python="$root/backend/.venv/bin/python"
  "$python" -m pip install -r backend/requirements.lock.txt
fi
cd frontend
if [[ ! -x node_modules/.bin/vite ]]; then npm ci; fi
npm run build
cd ../backend
export PYTHON_DOTENV_DISABLED=1 AI_MODE=rules REVIEW_WORKFLOW=manual
export DATABASE_URL="sqlite:///$review/review.db" FILE_ROOT="$review/files"
if [[ ! -e "$review" ]]; then "$python" -m app.seed_portrait_review; fi
if [[ ! -s "$review/review.db" || ! -s "$review/accounts.json" || ! -d "$FILE_ROOT" ]]; then
  echo "审阅目录不完整，请将其移至安全位置后重试。$review" >&2
  exit 1
fi
echo "审阅入口 http://127.0.0.1:8766/prototype/#portraits"
echo "登录 teacher 查看全组，密码见 $review/accounts.json"
exec "$python" -m uvicorn app.main:app --host 127.0.0.1 --port 8766
