#!/usr/bin/env bash
# NATS health alert (T1 gate): checks the real mesh NATS container health and
# raises a Telegram alert when it is down/unhealthy. Deduplicates via a state
# file so cron (ed. every 15 min) does not spam: it alerts on every
# *transition* healthy -> down, then stays silent until it recovers.
#
# Only the primary mesh NATS container is considered. Test containers
# (name suffix -test) are ignored. If docker/nats is unreachable we treat that
# as an alert condition but still write the state so a flapping network does
# not produce a storm.
#
# Usage: scripts/nats-health-alert.sh [--dry-run]
# Exit codes: 0 = ok / no transition; 2 = alert fired; 3 = misconfig.

set -u

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
STATE="${TMPDIR:-/tmp}/memnc-nats-health.state"
CONTAINER="${MEMNC_NATS_CONTAINER:-memnc-nats-1}"
DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

# --- config (mirrors mesh_subscribe load_config semantics) -------------------
SUB_CFG="${SUBSCRIBE_JSON:-$HOME/.config/memnc/subscribe.json}"
TOKEN_FILE="$(python3 - "$SUB_CFG" <<'PY'
import json,sys,os
try:
    d=json.load(open(sys.argv[1]))
    print(d.get("token_file", os.path.expanduser("~/.hermes/.env")))
except Exception:
    print(os.path.expanduser("~/.hermes/.env"))
PY
)"
TOKEN_KEY="$(python3 - "$SUB_CFG" <<'PY'
import json,sys,os
try:
    d=json.load(open(sys.argv[1]))
    print(d.get("token_key", "TELEGRAM_BOT_TOKEN"))
except Exception:
    print("TELEGRAM_BOT_TOKEN")
PY
)"
CHAT_ID="$(python3 - "$SUB_CFG" <<'PY'
import json,sys,os
try:
    d=json.load(open(sys.argv[1]))
    print(d.get("chat_id",""))
except Exception:
    print("")
PY
)"

if [[ -z "$CHAT_ID" ]]; then
  echo "FATAL: no chat_id in $SUB_CFG" >&2
  exit 3
fi
if [[ ! -f "$TOKEN_FILE" ]]; then
  echo "FATAL: token file $TOKEN_FILE missing" >&2
  exit 3
fi
# resolve token value
TOKEN="$(grep -E "^${TOKEN_KEY}=" "$TOKEN_FILE" | head -1 | cut -d= -f2- | tr -d '"' | tr -d "'")"
if [[ -z "$TOKEN" ]]; then
  echo "FATAL: ${TOKEN_KEY} not in $TOKEN_FILE" >&2
  exit 3
fi

# --- probe ---------------------------------------------------------------------
now="$(date -u +%Y-%m-%dT%H:%M:%SZ)"
status=""
reason=""
if docker inspect -f '{{.State.Health.Status}}' "$CONTAINER" >/dev/null 2>&1; then
  status="$(docker inspect -f '{{.State.Health.Status}}' "$CONTAINER" 2>/dev/null)"
  running="$(docker inspect -f '{{.State.Running}}' "$CONTAINER" 2>/dev/null)"
  if [[ "$running" != "true" ]]; then
    status="down"; reason="container ${CONTAINER} not running"
  elif [[ "$status" == "healthy" ]]; then
    status="healthy"
  elif [[ "$status" == "unhealthy" ]]; then
    reason="container ${CONTAINER} unhealthy"
  else
    # starting / no healthcheck result yet -> not an alert
    status="ok"
  fi
else
  # container does not exist
  if docker inspect "$CONTAINER" >/dev/null 2>&1; then
    status="down"; reason="container ${CONTAINER} does not exist (compose down?)"
  else
    status="down"; reason="container ${CONTAINER} not found by docker; NATS down?"
  fi
fi

# --- state machine: alert only on transition healthy -> down -------------------
prev="unknown"
if [[ -f "$STATE" ]]; then
  prev="$(cat "$STATE" 2>/dev/null)"
fi

down="0"
[[ "$status" == "down" || "$status" == "unhealthy" ]] && down=1
prev_down="0"
[[ "$prev" == "down" || "$prev" == "unhealthy" ]] && prev_down=1

# write current status
printf '%s' "$status" > "$STATE"

if [[ "$down" == "1" && "$prev_down" == "1" ]]; then
  # already down, already alerted: silent
  echo "$now NATS still down ($status): $reason (silent)" >&2
  exit 0
fi

if [[ "$down" == "1" ]]; then
  # transition to down: fire alert
  txt="⚠️ *NATS DOWN* on $(hostname) @ $now\nStatus: \`$status\`\n${reason:-} \nContainer: \`$CONTAINER\`\nMesh agents cannot publish/claim tasks until it recovers."
  if [[ "$DRY_RUN" == "1" ]]; then
    echo "DRY-RUN alert:\n$txt" >&2
  else
    curl -sS --max-time 15 \
      -d "chat_id=${CHAT_ID}" \
      --data-urlencode "text=$txt" \
      --data-urlencode "parse_mode=Markdown" \
      "https://api.telegram.org/bot${TOKEN}/sendMessage" >/dev/null || echo "$now telegram send failed" >&2
  fi
  echo "$now NATS went down: $reason" >&2
  exit 2
fi

# recovered / healthy
if [[ "$down" == "0" && "$prev_down" == "1" ]]; then
  echo "$now NATS recovered ($status)" >&2
fi
exit 0