# Update over NATS (self-update)

An update is a **message, not a shell session**: `meshctl update` publishes
`mesh.node.<node>.update`, the host-side `memnc-updater` daemon picks it up,
re-polls the newest memnc source, rebuilds the worker image and recreates that
node's workers.

## Check first

```bash
meshctl update --check
```

Compares the host's source fingerprint (`0.1.0+<content hash>`) with the
`version` every worker advertises in its roster entry:

```
source version: 0.1.0+97b43c5793c7
node-a-coder         0.1.0+7788930af3f6         STALE
node-b-planner       0.1.0+7788930af3f6         STALE
node-c-coder         0.1.0+020661590c5c         STALE
```

The version is a hash of the installed `memnc` package, not a git SHA — two
builds of the same source match even without a `.git` directory in the image.

## Fire it

```bash
meshctl update --nodes node-a,node-b --wait 900
meshctl update --dry-run --wait 20        # what would happen, no changes
meshctl update --nodes node-a --force     # skip the drain wait
```

Status events arrive on `mesh.control.update`:

```
started -> draining -> pulled -> building -> recreating -> done
                                        \-> busy | error
```

`busy` means the node still had active tasks after the drain timeout (900 s
default) and the update was **refused** — nothing was touched.

## Safety rules (implemented, not just documented)

1. **Drain, never kill.** Active tasks (`CODING/PLANNING/CRITIQUE/RECEIVED`)
   are counted over the bus; the daemon waits for zero before recreating.
2. **Bus failure is not idleness.** If the task lookup itself fails, the daemon
   assumes the mesh is busy (`active=1000000`) and refuses instead of updating
   over live work.
3. **The backlog driver is paused** for the recreate window and restarted
   afterwards, so no claim lands in a container that is about to disappear.
4. **Idempotent-ish:** rebuild + recreate always happens on request; the
   reported `version` tells you whether it actually moved.

## Daemon

`memnc-updater.service` (user unit) runs
`scripts/mesh-updater.py --nodes node-a,node-b` on the host that owns those
nodes. It authenticates with `secrets/updater.nk`, which may only

- subscribe `mesh.node.*.update`
- publish `mesh.control.update`
- read the task KV (`$JS.>`, `$KV.>`) — required for the drain check

node-c lives on another host and needs its own copy of this daemon (same unit,
`--nodes node-c`); its repo clone pulls independently.

## Limits

- Only `memnc:latest` is rebuilt; a node whose compose uses a different image
  tag is recreated onto the wrong image.
- Worktrees are **not** pulled by this daemon: `git merge --ff-only` runs in
  `/home/frank/memnc`, and the lane worktrees need `git merge main` (or the
  merge-back direction) separately — see `docs/mesh-worktrees.md`.
- The daemon does not merge lanes back into `main`; that stays an explicit
  decision.
