#!/usr/bin/env bash
# Server-side daily collection, validation, local /kb/ publish, and GitHub sync.
# Managed by systemd timer (ai-knowledge-base.timer) on Aliyun.
set -euo pipefail

PROJECT_DIR="${AI_KB_PROJECT_DIR:-/opt/ai-knowledge-base}"
WEB_DIR="${AI_KB_WEB_DIR:-/var/www/ai-knowledge-base}"
PYTHON_BIN="${AI_KB_PYTHON:-$PROJECT_DIR/.venv/bin/python}"
LOCK_FILE="${AI_KB_LOCK_FILE:-/tmp/ai-knowledge-base-collect.lock}"
SECRETS_FILE="${AI_KB_SECRETS_FILE:-/etc/ai-knowledge-base/secrets.env}"
EVENT_NAME="${EVENT_NAME:-schedule}"
LIMIT="${AI_KB_LIMIT:-10}"
ANALYSIS_DEPTH="${AI_KB_ANALYSIS_DEPTH:-normal}"

mkdir -p "$(dirname "$LOCK_FILE")"
exec 9>"$LOCK_FILE"
if ! flock -n 9; then
  echo "[ai-kb] Another run is already active; exiting."
  exit 0
fi

cd "$PROJECT_DIR"

if [[ -f "$SECRETS_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$SECRETS_FILE"
  set +a
fi

sync_web() {
  mkdir -p "$WEB_DIR"
  rsync -a --delete \
    --exclude="generate_dashboard.py" \
    --exclude="__pycache__/" \
    --exclude="*.pyc" \
    "$PROJECT_DIR/reports/" "$WEB_DIR/"
  if id -u www-data >/dev/null 2>&1; then
    chown -R www-data:www-data "$WEB_DIR"
  fi
  find "$WEB_DIR" -type d -exec chmod 755 {} +
  find "$WEB_DIR" -type f -exec chmod 644 {} +
  echo "[ai-kb] Synced static dashboard to $WEB_DIR"
}

echo "==== $(date '+%Y-%m-%dT%H:%M:%S%z') server collect start (event=$EVENT_NAME) ===="

# 1. Keep local checkout aligned with origin/main
git fetch origin main
git pull --rebase --autostash origin main

# 2. Check today's guard (schedule mode skips once today has >=10 Shanghai raw items)
GUARD_OUT="$(mktemp)"
trap 'rm -f "$GUARD_OUT"' EXIT
EVENT_NAME="$EVENT_NAME" GITHUB_OUTPUT="$GUARD_OUT" "$PYTHON_BIN" scripts/workflow_guard.py
if grep -q "^skipped=true$" "$GUARD_OUT"; then
  sync_web
  echo "==== $(date '+%Y-%m-%dT%H:%M:%S%z') skipped by guard ===="
  exit 0
fi

# 3. Verify MiniMax LLM quota before spending / mutating state
"$PYTHON_BIN" - <<'PY'
import json, os, sys, urllib.request, urllib.error

key = os.environ.get("MINIMAX_API_KEY", "").strip()
if not key:
    print("MINIMAX_API_KEY is missing", file=sys.stderr)
    sys.exit(1)

base_url = os.environ.get("MINIMAX_BASE_URL", "https://api.minimax.cn/v1").rstrip("/")
model = os.environ.get("MINIMAX_MODEL", "DeepSeek-Flash")
body = json.dumps({
    "model": model,
    "messages": [{"role": "user", "content": "reply ok"}],
    "max_tokens": 10,
    "thinking": {"type": "disabled"},
}).encode()
req = urllib.request.Request(
    f"{base_url}/chat/completions",
    data=body,
    headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
)
try:
    with urllib.request.urlopen(req, timeout=30) as r:
        data = json.loads(r.read().decode())
        print("[ai-kb] LLM quota OK, model:", data.get("model"))
except urllib.error.HTTPError as e:
    msg = e.read().decode("utf-8", "replace")[:300]
    print(f"[ai-kb] LLM unavailable HTTP {e.code}: {msg}", file=sys.stderr)
    sys.exit(1)
PY

# 4. Run LangGraph collection & review workflow
export LLM_PROVIDER="${LLM_PROVIDER:-minimax}"
export MINIMAX_BASE_URL="${MINIMAX_BASE_URL:-https://api.minimax.cn/v1}"
export MINIMAX_MODEL="${MINIMAX_MODEL:-DeepSeek-Flash}"
export AI_KB_DAILY_BUDGET_USD="${AI_KB_DAILY_BUDGET_USD:-0.13}"
export AI_KB_ANALYSIS_DEPTH="$ANALYSIS_DEPTH"
export AI_KB_ANALYSIS_MODEL="${AI_KB_ANALYSIS_MODEL:-$MINIMAX_MODEL}"
export AI_KB_DEEP_ANALYSIS_MODEL="${AI_KB_DEEP_ANALYSIS_MODEL:-$MINIMAX_MODEL}"

"$PYTHON_BIN" -m pipeline.workflow_runner \
  --sources github \
  --limit "$LIMIT" \
  --analysis-depth "$ANALYSIS_DEPTH" \
  --allow-empty

# 5. Validate corpus & regenerate dashboard
"$PYTHON_BIN" hooks/validate_json.py knowledge/articles/*.json
"$PYTHON_BIN" hooks/audit_corpus.py knowledge/articles/*.json --fail-on-duplicate-id
"$PYTHON_BIN" hooks/check_quality.py knowledge/articles/*.json >/dev/null
"$PYTHON_BIN" reports/generate_dashboard.py

# 6. Publish immediately to Aliyun /var/www/ai-knowledge-base (/kb/)
sync_web

# 7. Commit and push to GitHub (auto-triggers deploy-dashboard.yml -> GitHub Pages)
git add -- ':(glob)knowledge/*/*.json' reports/index.html reports/dashboard.html
article_count=$(git diff --cached --name-only --diff-filter=A -- ':(glob)knowledge/articles/*.json' | awk 'END {print NR}')
pending_count=$(git diff --cached --name-only --diff-filter=A -- ':(glob)knowledge/pending_review/*.json' | awk 'END {print NR}')

if ! git diff --staged --quiet; then
  git commit -m "chore: daily collection - $article_count new articles, $pending_count pending review records [$(date -u +%Y-%m-%d)]"
  git pull --rebase origin main
  if ! git push origin main; then
    echo "[ai-kb] git push failed once; retrying in 5s..."
    sleep 5
    git pull --rebase origin main
    git push origin main
  fi
  echo "[ai-kb] Pushed to GitHub: $article_count new articles, $pending_count pending review records"
else
  echo "[ai-kb] No staged changes to commit."
fi

echo "==== $(date '+%Y-%m-%dT%H:%M:%S%z') server collect done ===="
