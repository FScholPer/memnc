# Per-node worktrees (coder isolation)

node-a and node-b run on the same host, so before this change both coder lanes
wrote into the same `/workspace` (`memnc/workspace`, an untracked copy of the
tree). Two lanes editing one file is a silent data race: the second writer wins,
the first lane's task still reports success.

Now every node owns a branch and a worktree:

| node | worktree | branch | mounted at |
|---|---|---|---|
| node-a | `/home/frank/memnc-work/node-a` | `mesh/node-a` | `/workspace` in `worker-{planner,coder,critic}` |
| node-b | `/home/frank/memnc-work/node-b` | `mesh/node-b` | `/workspace` in `worker-*-b` |
| node-c (180) | `~/memnc` clone | `mesh/node-c` | its own `./workspace` |

`data/` stays shared (one backlog/KV mirror) and `~/ai_models` is still mounted
read-only over `/workspace/ai_models`.

## Day-to-day

```bash
scripts/mesh-worktree.sh list      # worktrees + branches
scripts/mesh-worktree.sh status    # uncommitted work per lane
scripts/mesh-worktree.sh diff      # diffstat per lane
scripts/mesh-worktree.sh merge     # merge mesh/node-a and mesh/node-b into main
scripts/mesh-worktree.sh create node-x
```

The lanes never merge themselves: a coder writes and (optionally) commits on its
own branch, the critic reviews that branch's worktree, and merging into `main`
is an explicit step — conflicts go to the normal resolver, not to a silent
last-writer-wins.

## Rules

- **One lane per worktree.** Never mount the same worktree into two coder
  containers; that reintroduces the race with extra steps.
- **Worktrees start at `HEAD`.** Uncommitted WIP on `main` is not in them; if a
  task must see WIP, commit it on `main` first (or cherry-pick into the lane).
- **`data/` and `secrets/` are shared** — a worktree never isolates state, only
  source files.
- Recreating a worker container while it runs a task kills that task (the E3
  failure mode). Switch mounts between claims, not mid-run.
