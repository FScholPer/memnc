#!/usr/bin/env bash
# Controlled shutdown of the mesh: no new claims, drain what is running, then
# stop workers, backends and timers. Board state lives in JetStream and stays.
#
# Usage:  scripts/mesh-sleep.sh [drain-seconds]   (default 600)
# Wake:   scripts/mesh-wake.sh
set -euo pipefail
cd "$(dirname "$0")/.."

DRAIN="${1:-600}"
export NATS_URL="nats://127.0.0.1:4222"
export NATS_NKEYS_SEED="$PWD/secrets/operator.nk"
unset NATS_TOKEN

active() {
    PYTHONPATH= .venv/bin/meshctl tasks 2>/dev/null |
        awk '$2=="CODING"||$2=="PLANNING"||$2=="CRITIQUE"||$2=="RECEIVED"||$2=="VERIFYING"{c++} END{print c+0}'
}

echo "1/6 pause nodes + stop driver"
for node in node-a node-b node-c; do
    PYTHONPATH= .venv/bin/meshctl pause "$node" --by sleep >/dev/null 2>&1 || true
done
systemctl --user stop memnc-backlog-driver 2>/dev/null || true

echo "2/6 draining (max ${DRAIN}s)"
deadline=$(( $(date +%s) + DRAIN ))
while [ "$(active)" -gt 0 ] && [ "$(date +%s)" -lt "$deadline" ]; do
    printf '   active: %s\r' "$(active)"
    sleep 15
done
remaining=$(active)
echo "   active now: $remaining"

echo "3/6 stop worker containers (this host + node-c)"
env -u NATS_URL -u NATS_TOKEN -u NATS_NKEYS_SEED docker compose stop \
    worker-planner worker-coder worker-critic \
    worker-planner-b worker-coder-b worker-critic-b 2>&1 | tail -1 || true
ssh -o BatchMode=yes -o ConnectTimeout=8 192.168.8.180 \
    'cd ~/memnc && env -u NATS_URL -u NATS_TOKEN -u NATS_NKEYS_SEED docker compose stop worker-planner worker-coder worker-critic' \
    2>&1 | tail -1 || echo "   node-c unreachable (its workers keep running)"

if [ "$remaining" -gt 0 ]; then
    echo "4/6 releasing $remaining claims back to planned"
    PYTHONPATH= .venv/bin/python - <<'PY'
import asyncio
from memnc.backlog import BacklogStore
from memnc.bus import Bus
from memnc.config import get_settings

ACTIVE = {"claimed", "running", "dispatched"}

async def main() -> None:
    settings = get_settings()
    bus = Bus(settings)
    await bus.connect()
    try:
        store = BacklogStore(bus.js)
        kv = await store._ensure_kv()
        released = 0
        for task in await store.list():
            if task.status in ACTIVE:
                task.status = "planned"
                task.claimant = ""
                task.mesh_task_id = ""
                await kv.put(task.id, task.model_dump_json().encode())
                released += 1
        print(f"   released: {released}")
    finally:
        await bus.close()

asyncio.run(main())
PY
else
    echo "4/6 nothing to release"
fi

echo "5/6 capture evidence (sim sync + verdicts)"
PYTHONPATH= .venv/bin/meshctl sim sync 2>&1 | tail -1 || true
PYTHONPATH= .venv/bin/meshctl sim verdicts 2>&1 | tail -1 || true

echo "6/6 stop inference backends + timers"
docker stop ollama_power ollama_gpu1 >/dev/null 2>&1 || true
systemctl --user stop memnc-updater 2>/dev/null || true
systemctl --user stop memnc-sim-sync.timer 2>/dev/null || true

echo
echo "mesh asleep. board state: JetStream volume memnc_nats-data (untouched)"
echo "containers still up: $(docker ps --format '{{.Names}}' | tr '\n' ' ')"
