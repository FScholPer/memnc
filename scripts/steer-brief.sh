#!/usr/bin/env bash
# Steering brief for the cron monitor (see memnc.steer and plugins/hermes-mesh).
#
# Tracked here on purpose: the home directory holds only a symlink to this file,
# so there is one implementation and it is versioned with the mesh.
#
# Deterministic output: the cron job uses it as a change detector, so a healthy
# mesh prints the same lines every tick and the agent stays silent.
# The home copy is a symlink, so resolve it before deriving the repo root.
here="$(dirname "$(readlink -f "$0")")"
cd "$here/.." || exit 1
export NATS_URL="nats://127.0.0.1:4222"
export NATS_NKEYS_SEED="$PWD/secrets/operator.nk"
export PYTHONPATH=""
unset NATS_TOKEN
exec .venv/bin/meshctl steer
