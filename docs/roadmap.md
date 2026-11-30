# memnc Roadmap

One document, one part. This file is the **plan**: chapters are epics, each
epic owns tasks. The `Log` column points into `docs/log/roadmap-log.md`
(`§19.2`, `§14.15.10`, …) — the chronological log (evidence, measurements,
design notes) lives there, split out of this file on 2026-11-28 to keep the
plan readable. The full pre-split file is archived at
`docs/log/_archive/roadmap-full-20261128.md`.

Status: `✅` built and verified · `🟡` partial / running · `☐` open · `⏸` deferred · `🗑` dropped

<!-- board:start -->

## Board

Generated from the Part I tables by `scripts/board.py`. Edit the rows, not this block.

- `SUBMITTED` planned · `WORKING` in progress · `COMPLETED` done and verified
- `CANCELED` dropped · `DEFERRED` kept, not scheduled (no A2A equivalent)

### P0 — now (11)

| ID | Task | State |
|---|---|---|
| T1.4 | node-c (192.168.8.180) back on the bus and on mesh HEAD | WORKING |
| T3.8 | Swarm-vs-single benchmark | WORKING |
| T3.11 | Benchmark rerun with one judge model for arms B and C, and a task set that is not at ce... | SUBMITTED |
| T11.1 | Node users cannot write mesh_grants / mesh_revocations or reshape streams (deny list in... | WORKING |
| T11.2 | Heartbeat grants take the node from the subject; revoked nodes skipped | WORKING |
| T11.3 | Trust credit on claim only for ids that hold a grant | WORKING |
| T11.4 | Done-gate decides the outcome before observations and pheromones are deposited | WORKING |
| T11.5 | Commands for finished or cancelled tasks are acknowledged, not run | WORKING |
| T11.6 | Experience store writes hold an advisory lock per load-modify-save | WORKING |
| T11.7 | VRAM reservation released when the task is terminal | WORKING |
| T11.20 | Live verification of #47 on both nodes (T11.1–T11.7) and the history rewrite (owner for... | SUBMITTED |

### P1 — next (21)

| ID | Task | State |
|---|---|---|
| T1.7 | Complexity hotspots: split the largest functions so each change is testable. Done: fsm.... | WORKING |
| T2.6 | Foreign-harness tool/approval routing over NATS | SUBMITTED |
| T4.1 | Lease by liveness: heartbeat-age reap, explicit requeue event, DLQ | SUBMITTED |
| T4.2 | Mid-turn suspension: AWAITING_HUMAN + continuation cursor | SUBMITTED |
| T4.3 | Pre-act guard: per-role tool allowlists, destructive-command cards | SUBMITTED |
| T4.4 | Blinded critic JSON gate, duplicate-diff escalation | SUBMITTED |
| T4.5 | Confidence-triggered ask (deterministic triggers only in v1) | SUBMITTED |
| T4.7 | Typed budget failures: turn limit, step limit, timeout and empty answer are distinct fa... | SUBMITTED |
| T4.8 | Stuck work escalates through the existing ask/consult path and the review ladder (plan ... | SUBMITTED |
| T6.7 | Capacity profile per node:model: candidate probation (20 tasks), Wilson-bound promotion... | WORKING |
| T6.8 | Roster and budgets read the profile: Thompson selection over proven routes, 5 % candida... | SUBMITTED |
| T11.12 | Token-mode branch removed from compose (NATS_CONF:? only) — plan §21.4 item 1 | SUBMITTED |
| T11.13 | NATS bind address: plan §21.2 says loopback by default, compose publishes 4222 and 6222... | WORKING |
| T11.17 | SSH broker: workers never hold keys; each use needs human approval (Telegram or CLI). A... | SUBMITTED |
| T11.18 | Zero trust: signed messages checked against roster keys; per-node subject scopes; no sh... | SUBMITTED |
| T11.19 | Snapshot and backlog compare-and-swap with a defined retry rule; command matching again... | SUBMITTED |
| T11.21 | Watch timeout must not start a second run while the first is still alive: cancel the me... | SUBMITTED |
| T11.24 | Presence and discovery use the NATS micro-service API ($SRV, service endpoints). NATS i... | SUBMITTED |
| T11.25 | Workload identity: short-lived, attestable SPIFFE-compatible identities issued at enrol... | SUBMITTED |
| T11.26 | Cross-vendor agent handoff through an A2A v1.0 gateway at the edge. A2A is hosted by th... | SUBMITTED |
| T11.27 | Observability follows the OpenTelemetry GenAI semantic conventions (agent spans, token ... | SUBMITTED |

### P2 — later (17)

| ID | Task | State |
|---|---|---|
| T1.5 | Durable tasks instead of one-shot (retry, error-aware) | WORKING |
| T1.6 | VRAM as a schedulable resource on the admission path | SUBMITTED |
| T3.9 | Pheromone routing: init, selection, worker honouring, decay | WORKING |
| T6.1 | Experience graph: deposit wiring, trace query, synergy aggregation | WORKING |
| T8.8 | Hermes plugin as second approval surface | SUBMITTED |
| T9.4 | Model/server index (host file, not in the repo) | WORKING |
| T9.5 | node-c: update to HEAD + Inkling-2-Mini iGPU evaluation | WORKING |
| T9.6 | LAN model sharing and demand planning | SUBMITTED |
| T9.7 | Model-management twin: health announce and capability matrix (MM1) | WORKING |
| T9.8 | Twin collected by the orchestrator; mesh.resources.view request/reply endpoint (MM2) | WORKING |
| T9.9 | Planner allocation as structured output, executed by the orchestrator (MM3) | WORKING |
| T9.10 | Serving and control adapters: llauncher, Ollama, docker, llama-server (MM4, memnc.control) | WORKING |
| T10.2 | Distribution and deployment | SUBMITTED |
| T11.14 | Image pins by digest (nats, python) and pip-audit / trivy in CI — plan §21.4 item 2 | SUBMITTED |
| T11.15 | Container hardening profile as an opt-in override — plan §21.4 item 3 | SUBMITTED |
| T11.22 | Pin the opencode installer by version and checksum in the worker image (review F10) | SUBMITTED |
| T11.23 | Pheromone slug migration: entries keyed before the _SLUG_BAD change are orphaned (revie... | SUBMITTED |

### Unranked (0)

None.

### Deferred (17)

| ID | Task | State |
|---|---|---|
| T3.10 | Swarm-to-human legibility (discussion first) | DEFERRED |
| T5.1 | meshctl evolve + evolution ledger (m_t) | DEFERRED |
| T5.2 | Worktree sandboxing, one tree per hypothesis | DEFERRED |
| T5.3 | Deterministic gates G_exp / G_acc (zero LLM calls) | DEFERRED |
| T5.4 | Synthesis prompt: classify children, reimplement Δ_int | DEFERRED |
| T5.5 | Per-generation observability, /approve_promote before hot-reload | DEFERRED |
| T5.6 | First real run: 10 generations, width 7, idle window | DEFERRED |
| T6.2 | Heterogeneous observation graph + link predictor (RGCN/GraphSAGE) | DEFERRED |
| T6.3 | Cold start W_proj from frozen LLM hidden states | DEFERRED |
| T6.4 | MODEL_WORLD role (Qwen-AgentWorld-35B-A3B), surprise signal | DEFERRED |
| T6.5 | Probes: THEORIZE → PROBE → VERIFY, <2 s, no side effects | DEFERRED |
| T6.6 | Role LoRAs: trajectory export, training, Fisher-Merge, pinning | DEFERRED |
| T7.4 | Parametric memory: LoRA + EWC, trajectory export per role | DEFERRED |
| T7.5 | Parametric-memory counter-position (MAAI C2 critique) | DEFERRED |
| T9.11 | Cost model from measured load times (MM5) | DEFERRED |
| T10.4 | AutoSwarm outlook (heterogeneous harnesses under one roof) | DEFERRED |
| T11.16 | Per-task subject isolation (NATS accounts) — plan §21.4 item 4 | DEFERRED |

### Completed (38)

T1.1, T1.2, T1.3, T2.1, T2.2, T2.3, T2.4, T2.5, T3.1, T3.2, T3.3, T3.4, T3.5, T3.6, T3.7, T4.6, T7.1, T7.3, T8.1, T8.2, T8.3, T8.4, T8.5, T8.6, T8.7, T8.9, T9.1, T9.2, T9.3, T10.1, T10.3, T10.6, T10.7, T11.8, T11.9, T11.10, T11.11, T11.28

### Canceled (2)

T7.2, T10.5

<!-- board:end -->

## Contents

**Part I — Plan**

| Epic | Title | Tasks | Open |
|---|---|---|---|
| [E1](#e1-substrate-and-mesh-core) | Substrate and mesh core | T1.1–T1.7 | 4 |
| [E2](#e2-harness-layer) | Harness layer | T2.1–T2.6 | 1 |
| [E3](#e3-backlog-and-scheduling) | Backlog and scheduling | T3.1–T3.11 | 3 |
| [E4](#e4-task-safety-and-human-in-the-loop) | Task safety and human-in-the-loop (P5) | T4.1–T4.8 | 7 |
| [E5](#e5-elite-evolution) | ELITE evolution (P6) | T5.1–T5.6 | 0 |
| [E6](#e6-routing-and-learning) | Routing and learning (P7) | T6.1–T6.8 | 3 |
| [E7](#e7-model-intelligence) | Model intelligence | T7.1–T7.5 | 0 |
| [E8](#e8-operator-surfaces) | Operator surfaces | T8.1–T8.8 | 1 |
| [E9](#e9-fleet-and-model-serving) | Fleet and model serving | T9.1–T9.11 | 7 |
| [E10](#e10-distribution-and-docs) | Distribution and docs | T10.1–T10.7 | 1 |
| [E11](#e11-security-and-trust) | Security and trust, and standards alignment (release review, plan §21) | T11.1–T11.28 | 22 |

**Log** — live in `docs/log/roadmap-log.md` (split out 2026-11-28; the plan
references its section numbers, e.g. `§19.2`, `§14.15.10`). The pre-split
single file is archived at `docs/log/_archive/roadmap-full-20261128.md`.

- Built · 14. Milestones · 14.2–14.15 · 15. Research evidence · 16. Docs cleanup
- 17. M11d · 18. Throughput · 19. Issue intake (19.0–19.6) · 20. Research-informed
  priorities · 21. Reconciliation · 22. Architect assessment

**Ordering rule (binding, §19.0):** P5/E4 before E5, E5 before E6. Nothing in
E5/E6 starts until the #35 acceptance criteria 1–3 pass on the live two-node
mesh. Deterministic checks run before model judgement everywhere.

**Next up (P0):** T3.8 benchmark and the T11.20 live checks. Then E4 (T4.1 → T4.4) and the standards rows T11.24–T11.25. See [Sequencing](#sequencing) and [§22](#22-architect-assessment-and-reprioritization-2026-11-26).

---

## Plan (Epics E1–E11)

## E1 Substrate and mesh core

Bus, FSM, attribution, node membership.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T1.1 | JetStream task subjects, snapshots, terminal events | ✅ | M8 clearance, §P0 |
| T1.2 | Attribution entries and grants (single-writer `mesh.control`). Entries are recorded, not signed; signatures are T11.18 | ✅ | §14.4, §14.14 |
| T1.3 | M14/M15/M16 live tests on both nodes | ✅ | §P2a |
| T1.4 | node-c (192.168.8.180) back on the bus and on mesh HEAD | 🟡 | **P0** · §15.4.2; mesh task `1a212915d13e…` |
| T1.5 | Durable tasks instead of one-shot (retry, error-aware) | 🟡 | **P2** · §15.4.3 — slice 1 shipped |
| T1.6 | VRAM as a schedulable resource on the admission path | ☐ | **P2** · §15.4.6 (design note) |
| T1.7 | Complexity hotspots: split the largest functions so each change is testable. Done: `fsm.transition`, result intake (`results.py`), `_apply` actions. Open: `agent.run_agent`, worker run path, `orchestrator._on_control` | 🟡 | **P1** · log §24, §25; each step checked by a differential run against HEAD |

## E2 Harness layer

One worker, several harnesses; per-task selection.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T2.1 | Harness abstraction, pi as first harness | ✅ | §14.14 |
| T2.2 | `ToolLoopHarness` (in-proc reference implementation) | ✅ | §14.14 |
| T2.3 | Per-task harness selection (slice 3) | ✅ | §14.14 |
| T2.4 | OpenCode harness, also inside the worker container | ✅ | §15.4, §15.4.1 |
| T2.5 | Discuss harness with tests | ✅ | §16.5 |
| T2.6 | Foreign-harness tool/approval routing over NATS | ☐ | P5.5 (§19.2) · **P1**: foreign agents join through the standards in T11.24 and T11.26 |

## E3 Backlog and scheduling

Plan-level queue, claims, routing by evidence.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T3.1 | Backlog queue with atomic claim | ✅ | §14.15 |
| T3.2 | Plan-decomposition helper `backlog-plan` | ✅ | §14.15.1 |
| T3.3 | Weak→strong routing via backlog attempts | ✅ | §14.15.3 |
| T3.4 | Failed-chain semantics | ✅ | §14.15.5 |
| T3.5 | Daemonized backlog driver | ✅ | §14.15.4 |
| T3.6 | Wake-on-backlog / WOL | ✅ | §14.15.8 |
| T3.7 | Cross-task dependency resolution | ✅ | §14.15.12 |
| T3.8 | Swarm-vs-single benchmark | 🟡 | §14.15.9 · **P0**: decides whether E5 and E6 go ahead (§22). Partial: arm A hard tier 31/32 over 32 runs, paused; arms B and C not run; judges differ between arms (see T3.11) |
| T3.11 | Benchmark rerun with one judge model for arms B and C, and a task set that is not at ceiling | ☐ | **P0** · needed before T3.8 can conclude; resume the saved results (same run ids) |
| T3.9 | Pheromone routing: init, selection, worker honouring, decay | 🟡 | **P2** · §14.15.10 — consolidation open |
| T3.10 | Swarm-to-human legibility (discussion first) | ⏸ | §14.15.11 · deferred, roadmap §22 |

## E4 Task safety and human-in-the-loop

Phase 1. The safety valve for everything after it (issue #35, #37 Phase 1B).

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T4.1 | Lease by liveness: heartbeat-age reap, explicit requeue event, DLQ | ☐ | **P1** · P5.1 (§19.2) |
| T4.2 | Mid-turn suspension: `AWAITING_HUMAN` + continuation cursor | ☐ | **P1** · P5.2 (§19.2) |
| T4.3 | Pre-act guard: per-role tool allowlists, destructive-command cards | ☐ | **P1** · P5.3 (§19.2) |
| T4.4 | Blinded critic JSON gate, duplicate-diff escalation | ☐ | **P1** · P5.4 (§19.2) |
| T4.5 | Confidence-triggered ask (deterministic triggers only in v1) | ☐ | **P1** · P5.6 (§19.2) |
| T4.6 | `WAIT_INPUT` ask/answer, clarify-before-human, `meshctl answer` | ✅ | §19.1 (built, but slot-parking) |
| T4.7 | Typed budget failures: turn limit, step limit, timeout and empty answer are distinct failure kinds, and a retry gets one bounded budget extension | ☐ | **P1** · extends `failclass.py`; the extension comes from the route profile (T6.7, T6.8) |
| T4.8 | Stuck work escalates through the existing ask/consult path and the review ladder (plan §6.4), not a silent retry; the critic-coder deadlock streak uses the same path | ☐ | **P1** · reuses `clarify.py` (M16) and `critic_streak`; cloud only at the last step of the ladder |

**Exit criteria:** kill -9 a coder mid-task → exactly one `claim.reaped`, one
completion, no duplicate DONE; park mid-tool-loop, answer 30 min later, no
repeated side effects; no destructive shell command without a human approval
event in the ledger.

## E5 ELITE evolution

*Proposal (issue #36), not specification. The plan does not describe it.*

Issue #36, on the existing planner→coder→critic pools. No new roles.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T5.1 | `meshctl evolve` + evolution ledger (`m_t`) | ⏸ | P6.1 (§19.3) · deferred, roadmap §22 |
| T5.2 | Worktree sandboxing, one tree per hypothesis | ⏸ | P6.2 · deferred, roadmap §22 |
| T5.3 | Deterministic gates `G_exp` / `G_acc` (zero LLM calls) | ⏸ | P6.3 · deferred, roadmap §22 |
| T5.4 | Synthesis prompt: classify children, reimplement `Δ_int` | ⏸ | P6.4 · deferred, roadmap §22 |
| T5.5 | Per-generation observability, `/approve_promote` before hot-reload | ⏸ | P6.5 · deferred, roadmap §22 |
| T5.6 | First real run: 10 generations, width 7, idle window | ⏸ | P6.6 · deferred, roadmap §22 |

## E6 Routing and learning

Issue #37 Phase 2. Start with deterministic pheromone thresholds; the GNN only
once the ledger holds enough tasks to train on.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T6.1 | Experience graph: deposit wiring, trace query, synergy aggregation | 🟡 | **P2** · §14.12, §14.13 Steps 1–3; substrate exists (`observations`, `experience`, `synergy`) |
| T6.2 | Heterogeneous observation graph + link predictor (RGCN/GraphSAGE) | ⏸ | P7.1 (§19.4) · deferred, roadmap §22 |
| T6.3 | Cold start `W_proj` from frozen LLM hidden states | ⏸ | P7.2 · deferred, roadmap §22 |
| T6.4 | `MODEL_WORLD` role (`Qwen-AgentWorld-35B-A3B`), surprise signal | ⏸ | P7.3 — only item allowed to add hardware · deferred, roadmap §22 |
| T6.5 | Probes: `THEORIZE → PROBE → VERIFY`, `<2 s`, no side effects | ⏸ | P7.4 · deferred, roadmap §22 |
| T6.6 | Role LoRAs: trajectory export, training, Fisher-Merge, pinning | ⏸ | P7.5 · deferred, roadmap §22 |
| T6.7 | Capacity profile per node:model: candidate probation (20 tasks), Wilson-bound promotion, half-life decay | 🟡 | **P1** · plan §6.5; `capacity.py` and 7 tests; not yet read by the roster (T6.8) |
| T6.8 | Roster and budgets read the profile: Thompson selection over proven routes, 5 % candidate share, per-route step and timeout budgets; per-role budgets become the prior | ☐ | **P1** · plan §6.5 and §6.4; replaces the unwired `adaptive.py` learner |

## E7 Model intelligence

Prompt- and weight-level learning that is already measured.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T7.1 | GEPA prompt evolution (mutation + Pareto crossover, live driver) | ✅ | §15.3 item 4 — frontier covers 3/3 seed failures; multi-rep validation open |
| T7.2 | Arm D adversarial refinement mesh | 🗑 | §15.3 item 3 — 33/40 @ ~4800 tok, fails the cost gate; mesh stays supervisor-of-one |
| T7.3 | ACE experience store (append-only bullets, guarded merge) | ✅ | §15.3 item 5 |
| T7.4 | Parametric memory: LoRA + EWC, trajectory export per role | ⏸ | §19.1, P2b — external training repository · deferred, roadmap §22 |
| T7.5 | Parametric-memory counter-position (MAAI C2 critique) | ⏸ | §P2b counter-position |

## E8 Operator surfaces

Telegram, console, Hermes plugin.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T8.1 | Inline keyboards for gates and control actions | ✅ | §14.11 P0.1 |
| T8.2 | Short task IDs (unambiguous prefixes) | ✅ | §14.11 P0.2 |
| T8.3 | `/status` one-shot digest | ✅ | §14.11 P0.3 |
| T8.4 | Failure-first notifications with cause + retry buttons | ✅ | §14.11 P0.4 |
| T8.5 | Quiet event stream, verbose override | ✅ | §14.11 P1.8 |
| T8.6 | Model-suggestion flow on failure | ✅ | §14.11 P2.9 |
| T8.7 | Console v2: live view + problem surface | ✅ | **P2** · §14.10 (shipped 2026-11-27) |
| T8.8 | Hermes plugin as second approval surface | ☐ | §14.9 · **P2**: first check the Hermes agent that already exists in the Synadia agents project (T11.24) |
| T8.9 | Telegram write commands need an allow-listed sender (`TELEGRAM_ALLOW_USERS`) | ✅ | PR #42 merged; unit tests in CI; live check: set your user id, confirm a non-listed member is refused |

## E9 Fleet and model serving

Per-node llauncher, monitors, the model index.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T9.1 | Per-node llauncher instead of Ollama-in-Docker | ✅ | §15.4.4, §18.3 |
| T9.2 | Monitor MCP tools | ✅ | §18.1 |
| T9.3 | Throughput verdict | ✅ | §18.2 |
| T9.4 | Model/server index (host file, not in the repo) | 🟡 | **P2** · created; node-c entry open (mesh task `1a212916ac96…`) |
| T9.5 | node-c: update to HEAD + Inkling-2-Mini iGPU evaluation | 🟡 | **P2** · mesh tasks `1a212915d13e…`, `1a2129169b3b…` |
| T9.6 | LAN model sharing and demand planning | ☐ | **P2** · §14.7 |
| T9.7 | Model-management twin: health announce and capability matrix (MM1) | 🟡 | **P2** · `mesh.node.health` is published by workers; the full matrix fields are partial (docs/model-management.md) |
| T9.8 | Twin collected by the orchestrator; `mesh.resources.view` request/reply endpoint (MM2) | 🟡 | **P2** · collection is built (`_on_health`); the endpoint does not exist |
| T9.9 | Planner allocation as structured output, executed by the orchestrator (MM3) | 🟡 | **P2** · allocation path and alloc gate exist; planners have no view permission, so the planner cannot read the twin |
| T9.10 | Serving and control adapters: llauncher, Ollama, docker, llama-server (MM4, `memnc.control`) | 🟡 | **P2** · adapters and tests exist; not verified on the fleet; drain intents are in the code |
| T9.11 | Cost model from measured load times (MM5) | ⏸ | not built · deferred, roadmap §22 |

## E10 Distribution and docs

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T10.1 | Ship-gate V2 | ✅ | §16.2 |
| T10.2 | Distribution and deployment | ☐ | **P2** · §14.8 |
| T10.3 | Docs cleanup, design notes absorbed | ✅ | §16 |
| T10.4 | AutoSwarm outlook (heterogeneous harnesses under one roof) | ⏸ | §14.5 |
| T10.5 | Not-pursuing list | 🗑 | §"Not pursuing" |
| T10.6 | Release workflow: read-only default, tag-to-version check, publish after build | ✅ | PR #40 merged; actionlint in CI |
| T10.7 | Docs and tracked content: English, no personal names or dates, existing links | ✅ | PRs #40, #43 merged; decisions in §16 log |

## E11 Security and trust

Release-review findings and the open items of plan §21. Plan §21 holds the
reasoning; this table is the tracker. Status `🟡` on the #47 rows means: built,
covered by CI, **not yet run on the live two-node mesh**.

| ID | Task | Status | Evidence / log |
|---|---|---|---|
| T11.1 | Node users cannot write `mesh_grants` / `mesh_revocations` or reshape streams (deny list in `gen_nkeys`) | 🟡 | **P0** · PR #47; live check: a node-user `put` to `mesh_grants` is refused, orchestrator unaffected |
| T11.2 | Heartbeat grants take the node from the subject; revoked nodes skipped | 🟡 | **P0** · PR #47; live check: a forged `node` in a heartbeat payload grants nothing |
| T11.3 | Trust credit on claim only for ids that hold a grant | 🟡 | **P0** · PR #47; CI tests the claim path with stand-ins |
| T11.4 | Done-gate decides the outcome before observations and pheromones are deposited | 🟡 | **P0** · PR #47 |
| T11.5 | Commands for finished or cancelled tasks are acknowledged, not run | 🟡 | **P0** · PR #47 |
| T11.6 | Experience store writes hold an advisory lock per load-modify-save | 🟡 | **P0** · PR #47; per-host lock, not cross-host |
| T11.7 | VRAM reservation released when the task is terminal | 🟡 | **P0** · PR #47 |
| T11.8 | Model-transport names are one safe path component | ✅ | PR #41 merged; unit test in CI |
| T11.9 | Approve/reject model requests: exact id or unique prefix of 6+ characters | ✅ | PR #41 merged; unit test in CI |
| T11.10 | Bounded submission size, depth and revisions; submit failures reported | ✅ | PR #46 merged; unit tests in CI |
| T11.11 | Harness children get the allow-listed environment (`OPENCODE_ENV_PASS`, `PI_ENV_PASS`) | ✅ | PR #41 merged |
| T11.12 | Token-mode branch removed from compose (`NATS_CONF:?` only) — plan §21.4 item 1 | ☐ | **P1** · still open: compose keeps the `NATS_TOKEN` branch; needs all nodes on seeds first |
| T11.13 | NATS bind address: plan §21.2 says loopback by default, compose publishes 4222 and 6222 on all interfaces | 🟡 | **P1** · `NATS_BIND` defaults to 127.0.0.1 (commit d65aebd); a multi-host hub must set it; live check on the owner's hub open |
| T11.14 | Image pins by digest (`nats`, `python`) and `pip-audit` / `trivy` in CI — plan §21.4 item 2 | ☐ | **P2** · Actions are SHA-pinned (PR #45); images and audit are not |
| T11.15 | Container hardening profile as an opt-in override — plan §21.4 item 3 | ☐ | **P2** · base compose stays simple by design |
| T11.16 | Per-task subject isolation (NATS accounts) — plan §21.4 item 4 | ⏸ | only if untrusted nodes ever join |
| T11.17 | SSH broker: workers never hold keys; each use needs human approval (Telegram or CLI). Also drops the `~/.ssh` and opencode-config mounts from worker containers (review F4) | ☐ | **P1** · new component, design agreed in principle, not built; mounts still present in compose |
| T11.18 | Zero trust: signed messages checked against roster keys; per-node subject scopes; no shared token in the trust model | ☐ | **P1** · not built; workers still need the wide `$JS.>` and `$KV.*.>` permissions |
| T11.19 | Snapshot and backlog compare-and-swap with a defined retry rule; command matching against the current attempt; `workflow_state` pruning | ☐ | **P1** · not built; `put_snapshot` is unconditional at 33 call sites |
| T11.20 | Live verification of #47 on both nodes (T11.1–T11.7) and the history rewrite (owner force-push of `main`) | ☐ | **P0** · needs a real two-node run and the owner's force-push |
| T11.21 | Watch timeout must not start a second run while the first is still alive: cancel the mesh task or wait for its terminal state (review F6) | ☐ | **P1** · the timeout itself is fixed; the cancel subject needs a decision |
| T11.22 | Pin the opencode installer by version and checksum in the worker image (review F10) | ☐ | **P2** · the base image is still unpinned too (T11.14) |
| T11.24 | Presence and discovery use the NATS micro-service API (`$SRV`, service endpoints). NATS is CNCF graduated and runs NVIDIA's AI-factory event bus (DSX Exchange). The Synadia Agent Protocol draft is an optional interop profile, not a dependency. The roster KV stays as the cache | ☐ | **P1**, standard (NATS; plan D2, D7) |
| T11.25 | Workload identity: short-lived, attestable SPIFFE-compatible identities issued at enrollment. NATS credentials stay NKey-based. Replaces the "no CA" rule (plan §21.1 rule 3, D4, D7) | ☐ | **P1**, standard. Enrollment stays one command |
| T11.26 | Cross-vendor agent handoff through an A2A v1.0 gateway at the edge. A2A is hosted by the Agentic AI Foundation, which AWS, Google, Microsoft, OpenAI and Anthropic belong to. MCP stays the tool surface (plan D6, D7) | ☐ | **P1**, standard; after the P0 live checks |
| T11.27 | Observability follows the OpenTelemetry GenAI semantic conventions (agent spans, token and cost metrics). Adopted by Google Cloud, AWS, Azure and Datadog. Telemetry is logs and monitoring tools today | ☐ | **P1**, standard (CNCF; plan D7) |
| T11.28 | Per-role tool scope: planner and critic get read-only tools, coder keeps write and shell. Enforced in the list offered to the model and at dispatch (AGENTS.md: tool scope is per role) | ✅ | **P0** · PR #49 merged (33a1ad9); CI green; tests in `tests/test_tool_scope.py` |
| T11.23 | Pheromone slug migration: entries keyed before the `_SLUG_BAD` change are orphaned (review F11) | ☐ | **P2** · needs an owner decision: re-key, or drop the old bucket on upgrade |

**Exit criteria:** every 🟡 row above has a live check recorded in
`docs/log/roadmap-log.md`; T11.12 and T11.13 have a decision recorded in plan
§21; no open security item lives only in the plan.

## Sequencing

**Priorities** (a status change, not a removal; every row stays in its table):

- **P0 — decides the direction:** T3.8 benchmark (single agent vs pipeline on our own tasks);
  T11.20 live checks of PR #47 on two nodes; T1.4 node-c back on the bus.
- **P1 — next:** E4 (T4.1–T4.8, safety); E6 T6.7–T6.8 (capacity profile and probation, plan §6.5); standards T11.24 (presence) and T11.25 (workload
  identity); T11.17 SSH broker; T11.18 signed messages; T2.6 foreign-agent routing through the standards; T11.26 A2A gateway and T11.27 OpenTelemetry (both raised from P2).
- **P2 — later:** T8.7 console, T8.8 Hermes through the standards, T9.4–T9.10 fleet work,
  T10.2 distribution, T11.14 digest pins, T11.15 hardening profile.
- **⏸ deferred (kept, not removed):** E5 (ELITE), E6 except T6.1, T6.7, T6.8, T7.4 (LoRA memory),
  T9.11 (cost model), T3.10 (swarm-to-human legibility). They resume after P0 gives evidence.

The earlier ordering is kept below for reference.

1. **E4** — T4.1, T4.2, T4.3, T4.4 in that order; each ships ledger event +
   Telegram card + console rendering + one kill-surviving test (§19.5).
2. **E5** — only after #35 criteria 1–3 pass live. T5.1 and T5.2 first; T5.6 is
   the acceptance run.
3. **E6** — T6.1 close-out, then T6.2 only when the ledger holds enough tasks;
   T6.4 decides node placement before any timeline is promised.
4. **Parallel, cheap:** T9.4/T9.5 (fleet bookkeeping), T8.7, T1.6.
5. **E11 live checks first:** T11.1–T11.7 need a two-node run before the next
   security change. T11.17 and T11.18 each start as their own design note.

---
