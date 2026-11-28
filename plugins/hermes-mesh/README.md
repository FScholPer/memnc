# hermes-mesh

memnc control and steering as Hermes tools. No loose scripts: the plugin lives in
the mesh repo and is linked into the Hermes profile by `install.sh`.

| tool | does |
| --- | --- |
| `mesh_brief` | deterministic state digest (driver, waiting, stuck, exhausted) |
| `mesh_task` | state/route/steps/error of one task |
| `mesh_backlog_reset` | back to `planned`, optionally zeroing the retry budget |
| `mesh_driver` | status / start / stop / restart of the backlog driver |

Every tool shells out to `.venv/bin/meshctl`, so behaviour cannot drift from the
mesh CLI. `MEMNC_HOME` overrides the checkout (default `~/memnc`).

The steering **brief** is also the change detector of the `memnc-steering` cron:
`scripts/steer-brief.sh` (tracked) is symlinked from `~/.hermes/scripts/`.
