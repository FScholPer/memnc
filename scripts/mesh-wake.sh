#!/usr/bin/env bash
# Bring the mesh back after scripts/mesh-sleep.sh.
#
# Order matters: backends before workers (a worker that starts against a dead
# backend claims a task and fails it), NATS before the driver, resume after the
# workers are actually claiming again.
set -euo pipefail
cd "$(dirname "$0")/.."

export NATS_URL="nats://127.0.0.1:4222"
export NATS_NKEYS_SEED="$PWD/secrets/operator.nk"
unset NATS_TOKEN

echo "1/6 inference backends"
docker start ollama_power ollama_gpu1 >/dev/null 2>&1 || true
for _ in $(seq 1 30); do
    if curl -fsS http://127.0.0.1:11434/v1/models >/dev/null 2>&1 &&
       curl -fsS http://127.0.0.1:11435/v1/models >/dev/null 2>&1; then
        echo "   both ollama endpoints up"
        break
    fi
    sleep 2
done

echo "2/6 nats + orchestrator + workers (this host)"
env -u NATS_URL -u NATS_TOKEN -u NATS_NKEYS_SEED docker compose up -d \
    nats orchestrator telegram \
    worker-planner worker-coder worker-critic \
    worker-planner-b worker-coder-b worker-critic-b 2>&1 | tail -2

echo "3/6 node-c workers"
ssh -o BatchMode=yes -o ConnectTimeout=8 192.168.8.180 \
    'cd ~/memnc && env -u NATS_URL -u NATS_TOKEN -u NATS_NKEYS_SEED docker compose up -d worker-planner worker-coder worker-critic' \
    2>&1 | tail -1 || echo "   node-c unreachable - run the same command there by hand"

echo "3b/6 wait for the orchestrator subscription"
for _ in $(seq 1 30); do
    if docker logs memnc-orchestrator-1 2>&1 | grep -q "orchestrator ready"; then
        echo "   orchestrator ready"
        break
    fi
    sleep 1
done
# A driver started before the submit subject has a responder burns one attempt
# per claim ("no responders"); the 2026-11-28 wake failed all 43 entries that way.

sleep 5
echo "4/6 resume nodes"
for role in planner coder critic; do
    for suffix in a b c; do
        node="node-$suffix-$role"
        PYTHONPATH= .venv/bin/meshctl resume "$node" >/dev/null 2>&1 && echo "   resumed $node" || true
    done
done

echo "5/6 timers + driver"
systemctl --user start memnc-sim-sync.timer 2>/dev/null || true
systemctl --user start memnc-updater 2>/dev/null || true
systemctl --user start memnc-backlog-driver 2>/dev/null || true

echo "6/6 verify"
PYTHONPATH= .venv/bin/meshctl roster 2>&1 | tail -4 || true
echo
echo -n "ready workers: "; docker ps --format '{{.Names}} {{.Status}}' | grep -c "worker" || true
echo -n "active tasks: "; PYTHONPATH= .venv/bin/meshctl tasks 2>/dev/null |
    awk '$2=="CODING"||$2=="PLANNING"||$2=="CRITIQUE"||$2=="RECEIVED"||$2=="VERIFYING"{c++} END{print c+0}'
