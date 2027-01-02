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

export PYTHONDONTWRITEBYTECODE=1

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
  rsync -a --delete --delete-excluded \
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

push_if_ahead() {
  local ahead
  ahead="$(git rev-list --count origin/main..HEAD 2>/dev/null || echo 0)"
  if [[ "$ahead" -le 0 ]]; then
    return 0
  fi
  echo "[ai-kb] Pushing $ahead commit(s) to origin/main..."
  if ! git push origin main; then
    echo "[ai-kb] git push failed once; retrying in 5s..."
    sleep 5
    git pull --rebase origin main
    git push origin main
  fi
}

probe_minimax_quota() {
  "$PYTHON_BIN" - <<'PY'
import json, os, sys, urllib.request, urllib.error

key = os.environ.get("MINIMAX_API_KEY", "").strip()
if not key:
    print("[ai-kb] MINIMAX_API_KEY is missing", file=sys.stderr)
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
        print("[ai-kb] MiniMax quota OK, model:", data.get("model"))
except Exception as e:
    print(f"[ai-kb] MiniMax unavailable: {e}", file=sys.stderr)
    sys.exit(1)
PY
}

select_llm_provider() {
  if probe_minimax_quota; then
    export LLM_PROVIDER="minimax"
    if [[ -n "${CODEBUDDY_API_KEY:-}" ]]; then
      export LLM_FALLBACK_PROVIDER="codebuddy"
      echo "[ai-kb] Using minimax (with codebuddy mid-run fallback)"
    fi
    return 0
  fi

  if [[ -n "${CODEBUDDY_API_KEY:-}" ]]; then
    echo "[ai-kb] MiniMax unavailable; switching directly to CodeBuddy unlimited fallback"
    export LLM_PROVIDER="codebuddy"
    unset LLM_FALLBACK_PROVIDER || true
    return 0
  fi

  echo "[ai-kb] Neither MiniMax nor CodeBuddy is available; aborting" >&2
  return 1
}

echo "==== $(date '+%Y-%m-%dT%H:%M:%S%z') server collect start (event=$EVENT_NAME) ===="

# 1. Align local repo with origin/main
git fetch origin main
git pull --rebase --autostash origin main

# 2. Guard check (in schedule mode, skip once today has >=10 Shanghai raw items,
#    but still ensure web dir and any previously unpushed commits are synced)
GUARD_OUT="$(mktemp)"
trap 'rm -f "$GUARD_OUT"' EXIT
EVENT_NAME="$EVENT_NAME" GITHUB_OUTPUT="$GUARD_OUT" "$PYTHON_BIN" scripts/workflow_guard.py
if grep -q "^skipped=true$" "$GUARD_OUT"; then
  sync_web
  push_if_ahead
  echo "==== $(date '+%Y-%m-%dT%H:%M:%S%z') skipped by guard ===="
  exit 0
fi

# 3. Choose available LLM provider (MiniMax primary, CodeBuddy automatic fallback)
select_llm_provider

# 4. Run LangGraph collection & review workflow
export MINIMAX_BASE_URL="${MINIMAX_BASE_URL:-https://api.minimax.cn/v1}"
export MINIMAX_MODEL="${MINIMAX_MODEL:-DeepSeek-Flash}"
export CODEBUDDY_MODEL="${CODEBUDDY_MODEL:-deepseek-v4.1-flash}"
export CODEBUDDY_FALLBACK_MODEL="${CODEBUDDY_FALLBACK_MODEL:-deepseek-v4.1-flash-paid}"
export AI_KB_DAILY_BUDGET_USD="${AI_KB_DAILY_BUDGET_USD:-5.0}"
export AI_KB_ANALYSIS_DEPTH="$ANALYSIS_DEPTH"

"$PYTHON_BIN" -m pipeline.workflow_runner \
  --sources github \
  --provider "$LLM_PROVIDER" \
  --limit "$LIMIT" \
  --analysis-depth "$ANALYSIS_DEPTH" \
  --allow-empty

# 5. Strict structural & ID checks; advisory quality summary (does not wedge publish)
"$PYTHON_BIN" hooks/validate_json.py knowledge/articles/*.json >/dev/null
"$PYTHON_BIN" hooks/audit_corpus.py knowledge/articles/*.json --fail-on-duplicate-id
if quality_out="$("$PYTHON_BIN" hooks/check_quality.py knowledge/articles/*.json 2>&1)"; then
  echo "[ai-kb] Quality check OK: $(printf '%s\n' "$quality_out" | tail -n 2 | tr '\n' ' ')"
else
  echo "[ai-kb] Quality warning (non-blocking): $(printf '%s\n' "$quality_out" | tail -n 2 | tr '\n' ' ')"
fi

# 6. Rebuild dashboard & publish immediately to Aliyun /var/www/ai-knowledge-base (/kb/)
"$PYTHON_BIN" reports/generate_dashboard.py
sync_web

# 7. Commit and push to GitHub (auto-triggers deploy-dashboard.yml -> GitHub Pages)
git add -- ':(glob)knowledge/*/*.json' reports/index.html reports/dashboard.html
article_count=$(git diff --cached --name-only --diff-filter=A -- ':(glob)knowledge/articles/*.json' | awk 'END {print NR}')
pending_count=$(git diff --cached --name-only --diff-filter=A -- ':(glob)knowledge/pending_review/*.json' | awk 'END {print NR}')

if ! git diff --staged --quiet; then
  git commit -m "chore: daily collection - $article_count new articles, $pending_count pending review records [$(date -u +%Y-%m-%d)]"
  git pull --rebase origin main
  push_if_ahead
  echo "[ai-kb] Synced to GitHub: $article_count new articles, $pending_count pending review records"
else
  push_if_ahead
  echo "[ai-kb] No staged changes to commit."
fi

echo "==== $(date '+%Y-%m-%dT%H:%M:%S%z') server collect done ===="
