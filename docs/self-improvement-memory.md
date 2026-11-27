# Self-Improvement Memory (SIM)

Implementation of the memory proposed in **arXiv 2611.18856**, *Self-Improvement
Memory Enables Continual Recursive Self-Improvement* (Yu et al., Google Cloud AI /
DeepMind / Penn State), adapted to this mesh.

## Why we need it

The mesh is continuously tuned: prompts, tool limits, gates, context injection,
model choice. Every one of those is a **harness edit**, and the harness alone
does not say *why* an edit exists or whether it still helps. When the policy
model or the task set changes (A3B -> gemma4, backlog -> routed tasks, reboot),
the same problems get re-diagnosed from scratch and earlier fixes get reverted
by accident.

The paper's finding: carrying a structured record of *problem -> edit ->
rationale -> predicted vs observed outcome -> context* across such changes beats
carrying the harness alone (coding: +2.36 points, 9/10 runs, p=0.003).

## What we already had (and why SIM is a layer, not a new system)

`TaskObservation` (§14.12) plus the pheromone/synergy scores (§14.13) already
record *what happened*: outcome, route (`role -> node:model`), revisions,
critic verdict, error. That is the stigmergic substrate.

SIM adds the missing axis — the **harness problem and the edit history** — and
folds the ledger in rather than duplicating it:

```
observation ledger (NATS KV mesh_observations)
        │  meshctl sim sync   (idempotent per task id)
        ▼
SIM (data/sim.json)  entry = (root cause, attempts[])
        ▲   attempts: {kind: edit,     component, change, rationale, prediction, verdict, provenance}
        │             {kind: observed, outcome, error, provenance{route, models, task}}
        │  meshctl sim record ...
        └─ harness engineer / proposer reads `meshctl sim digest`
```

## Commands

```bash
meshctl sim list                 # problems: edits, observed failures, last verdict
meshctl sim show <root-cause>    # full history: every edit with rationale + prediction
meshctl sim digest               # compact block for a proposer prompt
meshctl sim sync                 # fold new observations in (safe to re-run)
meshctl sim record <root-cause> \
  --component prompt --change "..." --rationale "..." \
  --prediction "..." --verdict retain --model qwen36-a3b-32k
```

## The protocol (what makes it SIM and not a changelog)

1. **Cite a root cause before editing.** New problem -> new entry; recurring
   problem -> append to the existing one. Identical root-cause text merges and
   keeps its history.
2. **Write the prediction first.** `--prediction` is recorded *before* the
   evaluation, then checked afterwards. A prediction that never gets checked is
   useless; checking it is what turns an edit into evidence.
3. **Record the observed outcome even when the edit regresses.** A failed edit
   is the most valuable entry: it stops the next round from repeating it.
4. **Verdicts are explicit**: `retain`, `revise`, `replace`, `remove`,
   `unknown`. Replacing an edit does not delete the earlier attempt — the paper
   keeps it visible precisely so the rationale survives.
5. **Provenance is mandatory**: model, benchmark, node, round, task ids. An edit
   that helped on A3B may hurt on a dense 27B; without provenance the memory
   silently lies.

## Baseline (2026-11-27, 182 observations synced)

| root cause | observed failures |
|---|---|
| inference-unreachable | 24 |
| coder-timeout | 18 |
| agent-overexploration | 9 |
| coder-invalid-json | 9 |
| acceptance-mismatch | 9 |
| routing-model-mismatch | 9 |
| critic-rejection-loop | 9 |
| inference-http-error | 5 |
| worker-timeout | 5 |
| planner-invalid-json | 3 |
| output-truncation | 2 |

Ten edits are recorded with rationale + prediction (see `meshctl sim list` and
`meshctl sim show <root>`), including the ones from the 2026-11-27 GPU-CTF
recovery: truncation limit, planner over-exploration, forced final answer,
synergy-gate deadlock, roadmap context injection, stale worker image, driver
watch stall.

## What is still open

- **Verdict inference**: verdicts are set by hand today. The next slice derives
  them from observations that arrive *after* an edit (`retain` when the root
  cause stops appearing for that model, `revise` when the rate only drops).
- **Cross-model comparison**: the paper's cross-model CRSI needs matched runs
  (same tasks, same round budget) on `qwen36-a3b-32k` vs `gemma4-26b-a4b`.
  SIM already stores the model per attempt, so the comparison is a query away.
- **Retrieval**: the paper reads the whole SIM in the proposer prompt. Our
  `digest` is capped for context budget; if the file outgrows a prompt we need
  the same ranked attention we use for observations.
- **Held-out evaluation**: we score on the live backlog, which is the evolve
  set. A frozen task subset would make the numbers comparable across rounds.
