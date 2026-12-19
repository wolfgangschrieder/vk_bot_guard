#!/usr/bin/env bash
set -Eeuo pipefail

APP_DIR="${APP_DIR:-/opt/vk_bot_guard}"
SERVICE="${SERVICE:-vk-bot-guard}"
BRANCH="${BRANCH:-feature/weekly-lottery-20261208}"
cd "$APP_DIR"

if [[ -n "$(git status --porcelain)" ]]; then
  echo "ERROR: working tree is not clean; refusing to deploy over local changes." >&2
  exit 1
fi
if [[ ! -f .env ]]; then
  echo "ERROR: .env is missing; refusing to deploy." >&2
  exit 1
fi

if [[ -x .venv/bin/python ]]; then
  PYTHON=".venv/bin/python"
else
  PYTHON="python3"
fi

STAMP="$(date +%Y%m%d_%H%M%S)"
BACKUP_DIR="backups/astra-predeploy-${STAMP}"
mkdir -p "$BACKUP_DIR"

PREVIOUS_REF="$(git rev-parse HEAD)"
DEPLOY_SUCCEEDED=0
rollback_on_failure() {
  if [[ "$DEPLOY_SUCCEEDED" != "1" ]]; then
    echo "Deployment failed; restoring previous code revision $PREVIOUS_REF" >&2
    git checkout --detach "$PREVIOUS_REF" || true
    systemctl start "$SERVICE" || true
  fi
}
trap rollback_on_failure EXIT

echo "[1/7] Stopping ${SERVICE}"
systemctl stop "$SERVICE"

echo "[2/7] Backing up SQLite databases (including committed WAL data)"
"$PYTHON" - "$BACKUP_DIR" <<'PY'
import sqlite3
import sys
from pathlib import Path

backup_dir = Path(sys.argv[1])
candidates = ("moderator.db", "poker.db", "poker/poker.db")
backed_up = []
for name in candidates:
    source_path = Path(name)
    if not source_path.exists():
        continue
    backup_name = source_path.name if source_path.parent == Path(".") else f"{source_path.parent.name}_{source_path.name}"
    target_path = backup_dir / backup_name
    with sqlite3.connect(str(source_path)) as source, sqlite3.connect(str(target_path)) as target:
        source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"Backup integrity check failed for {source_path}: {result}")
    backed_up.append(str(source_path))
if "moderator.db" not in backed_up:
    raise RuntimeError("moderator.db not found; no deploy performed.")
print("Backed up:", ", ".join(backed_up))
PY

echo "[3/7] Fetching ${BRANCH}"
git fetch origin "$BRANCH"
git checkout -B "$BRANCH" "origin/$BRANCH"

echo "[4/7] Installing dependencies"
"$PYTHON" -m pip install -r requirements.txt

echo "[5/7] Compiling ASTRA modules"
"$PYTHON" -m py_compile bot.py database.py astra_memory.py astra_ai.py astra_stt.py

echo "[6/7] Running ASTRA tests"
VK_TOKEN="${VK_TOKEN:-test-token-no-network}" \
GROUP_ID="${GROUP_ID:-1}" \
CHAT_PEER_ID="${CHAT_PEER_ID:-2000000002}" \
MODERATION_CHAT_PEER_ID="${MODERATION_CHAT_PEER_ID:-2000000001}" \
CHAT_TIMEZONE="${CHAT_TIMEZONE:-Europe/Moscow}" \
"$PYTHON" -m unittest discover -s tests -p "test_astra*.py" -v

if ! grep -Eq '^DEEPSEEK_API_KEY=.+$' .env; then
  echo "WARNING: DEEPSEEK_API_KEY is not set in .env; archive will work, ASTRA AI requests will report missing key."
fi
if ! grep -Eq '^ASTRA_STT_ENABLED=(1|true|yes|on)$' .env; then
  echo "Voice transcription via OpenAI remains disabled (safe default)."
fi

echo "[7/7] Starting and checking ${SERVICE}"
systemctl start "$SERVICE"
systemctl is-active --quiet "$SERVICE"
journalctl -u "$SERVICE" -n 30 --no-pager
DEPLOY_SUCCEEDED=1
trap - EXIT

echo "ASTRA deployment completed. Database backups: $BACKUP_DIR"
