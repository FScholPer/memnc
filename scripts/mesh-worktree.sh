#!/usr/bin/env bash
# Per-node git worktrees for the mesh coder lanes.
#
# node-a and node-b run on the same host but must not write the same files:
# each node's planner/coder/critic mount its own worktree at /workspace, on its
# own branch `mesh/<node>`. node-c (the 180) keeps its own clone on the same
# branch name.
#
# usage: mesh-worktree.sh [list|status|diff|merge|create <node>]
set -euo pipefail

REPO=${REPO:-/home/frank/memnc}
ROOT=${ROOT:-/home/frank/memnc-work}
NODES=${NODES:-"node-a node-b"}

cmd=${1:-list}

case "$cmd" in
  list)
    git -C "$REPO" worktree list
    ;;
  status)
    for n in $NODES; do
      echo "== $n ($(git -C "$ROOT/$n" branch --show-current 2>/dev/null || echo '?'))"
      git -C "$ROOT/$n" status --short | head -10
    done
    ;;
  diff)
    for n in $NODES; do
      echo "== $n"
      git -C "$ROOT/$n" diff --stat HEAD | tail -5
    done
    ;;
  merge)
    # Merge each lane back into main; conflicts are left to the resolver.
    for n in $NODES; do
      echo "== merging mesh/$n"
      git -C "$REPO" merge --no-ff "mesh/$n" -m "merge mesh/$n into main" || {
        echo "conflict on mesh/$n — resolve in $REPO, then: git merge --continue" >&2
        exit 1
      }
    done
    ;;
  create)
    n=${2:?usage: mesh-worktree.sh create <node>}
    git -C "$REPO" worktree add -B "mesh/$n" "$ROOT/$n" HEAD
    ;;
  *)
    echo "usage: $0 [list|status|diff|merge|create <node>]" >&2
    exit 2
    ;;
esac
