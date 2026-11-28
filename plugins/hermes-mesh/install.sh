#!/usr/bin/env bash
# Link the mesh plugin into the Hermes profile (same pattern as hermes-llauncher).
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
target="${HERMES_HOME:-$HOME/.hermes}/plugins/hermes-mesh"
mkdir -p "$(dirname "$target")"
ln -sfn "$here" "$target"
echo "linked $target -> $here"
echo "start a new session to load it (a running gateway keeps its loaded plugins)"
