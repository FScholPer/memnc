"""meshctl: submit tasks, tail events, inspect state, check connectivity."""

from __future__ import annotations

import argparse
import asyncio
import inspect
import json
import os
import re
import sys
import time
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

import nats

from .backends import make_backend
from .backlog import (
    MAX_ATTEMPTS,
    BacklogStore,
    decompose_plan,
    make_strong_retry,
    should_strong_retry,
)
from .backlog import (
    WATCH_TIMEOUT_S as BACKLOG_WATCH_TIMEOUT_S,
)
from .backup import dump_buckets, restore_buckets
from .bus import Bus
from .config import Settings, get_settings
from .roadmap import missing as missing_roadmap_rows
from .roadmap import open_tasks
from .schema import (
    SUBJECT_CONTROL,
    SUBJECT_EVENTS,
    SUBJECT_LEDGER,
    SUBJECT_SUBMIT_NODE,
    TERMINAL_STATES,
    ControlCommand,
    GrantLevel,
    TaskNeeds,
    TaskSubmission,
    model_pull_allowed,
    resolve_request_id,
)
from .version import code_version, is_stale
from .wol import WolWaker, send_wol


async def _connect(settings: Settings):
    # H4: NKey mode mirrors bus.py — the seed replaces the token and the
    # configured seed path must exist (fail closed, no token fallback).
    if settings.nats_nkeys_seed:
        seed_path = settings.nats_nkeys_seed
        if not os.path.isfile(seed_path):
            raise RuntimeError(
                f"NATS_NKEYS_SEED set to {seed_path!r} but the file does not "
                "exist — refusing to fall back to the shared token (fail closed)."
            )
        return await nats.connect(
            settings.nats_servers,
            nkeys_seed=seed_path,
            name=f"meshctl-{settings.node_name}",
            max_reconnect_attempts=2,
            connect_timeout=5,
        )
    return await nats.connect(
        settings.nats_servers,
        token=settings.nats_token or None,
        name=f"meshctl-{settings.node_name}",
        max_reconnect_attempts=2,
        connect_timeout=5,
    )


async def cmd_submit(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    try:
        submission = TaskSubmission(
            task=args.task,
            context=args.context or "",
            fanout=args.fanout,
            claimable=getattr(args, "claimable", False),
            # T6: optional capability constraints for the claim gate.
            needs=_needs_from_args(args),
            gate=args.gate,  # type: ignore[arg-type]
            harness=getattr(args, "harness", "") or "",
            prefer_node=getattr(args, "prefer", "") or "",
        )
        response = await client.request(
            # M15: owner-routed submission — default to this machine's node
            # name so any node's meshctl submits to its own orchestrator.
            SUBJECT_SUBMIT_NODE.format(node=getattr(args, "node", None) or settings.node_name),
            submission.model_dump_json().encode(),
            timeout=10,
        )
        data = json.loads(response.data)
        if "error" in data:
            print(f"error: {data['error']}", file=sys.stderr)
            return 1
        print(data["task_id"])
        if args.watch:
            await _watch(client, data["task_id"])
        return 0
    finally:
        await client.close()


_TERMINAL_EVENTS = {
    "task.done",
    "task.failed",
    "task.cancelled",
    # state.done is also final: the worker-driven pipeline only RECORDS
    # task.done without emitting it, so a successful debate ends in state.done.
    # state.failed must NOT be terminal -- it fires once per debate attempt
    # while the orchestrator keeps retrying; an exhausted task emits task.failed.
    "state.done",
}


def _needs_from_args(args: argparse.Namespace):
    """Build TaskNeeds from --needs-* flags; None when no flag is set."""
    vram = getattr(args, "needs_vram", 0.0) or 0.0
    model = getattr(args, "needs_model", "") or ""
    roles = getattr(args, "needs_role", None) or []
    if not vram and not model and not roles:
        return None
    return TaskNeeds(vram_gb=vram, model=model, roles=roles)


async def _watch(client, task_id: str) -> None:
    """Follow one task's event stream until a terminal event (submit --watch)."""
    subject = SUBJECT_EVENTS.format(task_id=task_id)
    subscription = await client.subscribe(subject)
    print(f"watching {subject} (ctrl-c to stop)", file=sys.stderr)
    try:
        while True:
            try:
                message = await subscription.next_msg(timeout=1.0)
            except Exception:
                continue
            try:
                envelope = json.loads(message.data)
            except json.JSONDecodeError:
                continue
            payload = envelope.get("payload") or {}
            event = payload.get("event", "")
            detail = payload.get("detail", "")
            print(f"{envelope.get('ts', '')} {event:<24} {detail}".rstrip())
            if event in _TERMINAL_EVENTS:
                return
    except KeyboardInterrupt:
        pass


async def cmd_tail(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    subject = SUBJECT_EVENTS.format(task_id=args.task_id)
    subscription = await client.subscribe(subject)
    print(f"tailing {subject} (ctrl-c to stop)", file=sys.stderr)
    seen = 0
    try:
        while args.limit is None or seen < args.limit:
            try:
                message = await subscription.next_msg(timeout=1.0)
            except Exception:
                continue
            try:
                envelope = json.loads(message.data)
            except json.JSONDecodeError:
                continue
            payload = envelope.get("payload") or {}
            state = payload.get("state") or envelope.get("state") or ""
            event = payload.get("event", "")
            detail = payload.get("detail", "")
            print(f"{envelope.get('ts', '')} {state:<9} {event:<24} {detail}".rstrip())
            seen += 1
    except KeyboardInterrupt:
        pass
    finally:
        await client.close()
    return 0


async def cmd_state(args: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        snapshot = await bus.get_snapshot(args.task_id)
        if snapshot is None:
            print(f"task not found: {args.task_id}", file=sys.stderr)
            return 1
        print(snapshot.model_dump_json(indent=2))
        return 0
    finally:
        await bus.close()


async def cmd_trace(args: argparse.Namespace, settings: Settings) -> int:
    """T5: replay the coder/critic debate from the task snapshot history."""
    from .telegram import format_trace

    bus = Bus(settings)
    await bus.connect()
    try:
        snapshot = await bus.get_snapshot(args.task_id)
        if snapshot is None:
            print(f"task not found: {args.task_id}", file=sys.stderr)
            return 1
        print(format_trace(snapshot.model_dump()))
        return 0
    finally:
        await bus.close()


async def cmd_tasks(args: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        snapshots = await bus.list_tasks()
        if not snapshots:
            print("no tasks")
            return 0
        if getattr(args, "json", False):
            import json as _json

            print(
                _json.dumps(
                    [
                        {
                            "task_id": s.task_id,
                            "state": s.state.value,
                            "revisions": s.revisions,
                            "claimed_by": s.claimed_by,
                            "updated_at": s.updated_at,
                            "parent_task_id": s.parent_task_id,
                            "task": s.task[:200],
                        }
                        for s in sorted(snapshots, key=lambda s: s.created_at)
                    ],
                    indent=2,
                )
            )
            return 0
        for snapshot in sorted(snapshots, key=lambda s: s.created_at):
            terminal = "terminal" if snapshot.state in TERMINAL_STATES else "active"
            print(
                f"{snapshot.task_id}  {snapshot.state.value:<9} "
                f"rev={snapshot.revisions}  {terminal}  {snapshot.task[:60]}"
            )
        return 0
    finally:
        await bus.close()


async def cmd_exp(args: argparse.Namespace, settings: Settings) -> int:
    """15.3 item 5: read the automated experience store (no NATS connection)."""
    from memnc.experience_store import ExperienceStore, format_bullets

    store = ExperienceStore(settings.experience_store_path).load()
    print(format_bullets(store, args.topic, args.limit))
    return 0


async def cmd_dream(args: argparse.Namespace, settings: Settings) -> int:
    """14.13 Step 6 build step 4: run the nightly dreaming pass (dry-run default).

    Delegates to the job wrapper so the CLI verb and ``python -m
    memnc.dreaming`` share one code path (gates, lock, store merge).
    """
    from memnc.dreaming_job import run_job

    return await run_job(settings, apply=args.apply)


async def cmd_obslast(args: argparse.Namespace, settings: Settings) -> int:
    """14.13 step 2: latest deposited observations, optional model filter."""
    from memnc.observations import format_observations

    bus = Bus(settings)
    await bus.connect()
    try:
        observations = await bus.list_observations()
        print(format_observations(observations, args.model, args.limit))
        return 0
    finally:
        await bus.close()


async def cmd_ask(args: argparse.Namespace, settings: Settings) -> int:
    """M11d: one natural-language question, answered via the mesh API agent."""
    from memnc.api_agent import ApiAgent

    bus = Bus(settings)
    await bus.connect()
    try:
        agent = ApiAgent(settings, bus)
        print(await agent.ask(args.question))
        return 0
    finally:
        await bus.close()


async def cmd_pheromone(args: argparse.Namespace, settings: Settings) -> int:
    """14.15.10: pheromone field view (ACO strategy scores per task type)."""
    from memnc.pheromone import format_pheromones

    bus = Bus(settings)
    await bus.connect()
    try:
        entries = await bus.pheromone_entries()
        if getattr(args, "pick", None):
            from memnc.pheromone import choose_edge

            edge = choose_edge(entries, args.task_type)
            print(f"pick {args.task_type} -> {edge}")
        else:
            print(format_pheromones(entries, args.task_type))
        return 0
    finally:
        await bus.close()


async def cmd_similar(args: argparse.Namespace, settings: Settings) -> int:
    """14.13 step 4: ranked attention over deposited observations (read-only)."""
    from memnc.experience import format_ranked, ranked_attention

    bus = Bus(settings)
    await bus.connect()
    try:
        observations = await bus.list_observations()
        if args.task_id:
            source = next(
                (o for o in observations if o.task_id == args.task_id), None
            )
            if source is None:
                print(f"unknown observation task id: {args.task_id}")
                return 1
            observations = [o for o in observations if o.task_id != args.task_id]
            query = source.task
        else:
            query = " ".join(args.query).strip()
            if not query:
                print("provide a query text or --task-id")
                return 1
        results = ranked_attention(
            query,
            observations,
            half_life_days=args.half_life,
        )
        print(format_ranked(results, args.limit))
        return 0
    finally:
        await bus.close()


def _sim_store(settings: Settings):
    """Load the SIM file next to the experience store."""
    from memnc.sim import SimStore, default_path

    return SimStore.load(default_path(settings.experience_store_path))


async def _sim_observations(settings: Settings):
    from memnc.observations import TaskObservation

    bus = Bus(settings)
    await bus.connect()
    try:
        raw = await bus.list_observations()
    finally:
        await bus.close()
    out = []
    for item in raw:
        try:
            out.append(TaskObservation.model_validate(item))
        except Exception:  # noqa: BLE001 - old schema versions are skipped
            continue
    return out


async def cmd_sim_list(args: argparse.Namespace, settings: Settings) -> int:
    """SIM problems: root cause, edit count, observed failures, last verdict."""
    store = _sim_store(settings)
    rows = store.problems()
    if not rows:
        print("SIM: empty - run `meshctl sim sync` and `meshctl sim record ...`")
        return 0
    for r in rows:
        print(
            f"{r['root_cause']:<32} edits={r['edits']:<2} observed={r['observed']:<3} "
            f"verdict={r['last_verdict']:<8} {r['last_edit'][:60]}"
        )
    stats = store.stats()
    print(f"\n{stats['problems']} problems, {stats['edits']} edits, {stats['observed']} observations")
    return 0


async def cmd_sim_show(args: argparse.Namespace, settings: Settings) -> int:
    entry = _sim_store(settings).show(args.root_cause)
    if entry is None:
        print(f"SIM: no entry {args.root_cause!r}")
        return 1
    print(f"# {entry['root_cause']}\n{entry.get('description','')}\n")
    if entry.get("symptom"):
        print(f"symptom: {entry['symptom']}\n")
    for a in entry["attempts"]:
        if a["kind"] == "edit":
            print(f"- {a['at']} EDIT [{a['component']}] {a['change']}")
            print(f"    why:    {a['rationale']}")
            if a.get("prediction"):
                print(f"    expect: {a['prediction']}")
            print(f"    verdict:{a['verdict']}  prov: {json.dumps(a.get('provenance') or {})}")
        else:
            prov = a.get("provenance") or {}
            print(
                f"- {a['at']} OBSERVED {a.get('outcome')} task={a.get('task_id')} "
                f"models={prov.get('models')} :: {a.get('error','')[:100]}"
            )
    return 0


async def cmd_sim_digest(args: argparse.Namespace, settings: Settings) -> int:
    print(_sim_store(settings).digest(args.limit))
    return 0


async def cmd_sim_evidence(args: argparse.Namespace, settings: Settings) -> int:
    """Evidence from the ledger: failures of a root cause before vs after an edit."""
    store = _sim_store(settings)
    if args.root_cause:
        ev = store.evidence(args.root_cause, model=args.model)
        if not ev["observed_total"] and not ev["edits"]:
            print(f"SIM: no entry {args.root_cause!r}")
            return 1
        print(f"# {ev['root_cause']}  failures={ev['observed_total']}")
        for row in ev["edits"]:
            print(
                f"- {row['at']} [{row['component']}] {row['change'][:90]}\n"
                f"    runs since edit={row['runs_after']} "
                f"(before={row['runs_before']}), failures since edit={row['failures_after']} "
                f"(before={row['failures_before']})\n"
                f"    recorded={row['recorded_verdict']} suggested={row['suggested_verdict']}\n"
                f"    prediction: {row['prediction'][:110]}\n"
                f"    before tasks: {', '.join(filter(None, row['before_tasks'])) or '-'}\n"
                f"    after  tasks: {', '.join(filter(None, row['after_tasks'])) or '-'}"
            )
        return 0

    rows = store.evidence_table(model=args.model)
    if not rows:
        print("SIM: no evidence yet")
        return 0
    print(
        f"{'root cause':<34} {'fails':>5} {'edits':>5} {'runs>':>5} {'fails>':>6}  suggested / recorded"
    )
    for r in rows:
        runs_after = "-" if r["runs_after"] is None else str(r["runs_after"])
        fails_after = "-" if r["failures_after"] is None else str(r["failures_after"])
        print(
            f"{r['root_cause']:<34} {r['failures']:>5} {r['edits']:>5} "
            f"{runs_after:>5} {fails_after:>6}  {r['suggested']:<9} / {r['recorded']}"
        )
    rate = store.success_rate(model=args.model)
    if rate["rate"] is not None:
        print(f"\nsuccess rate: {rate['done']}/{rate['runs']} = {rate['rate'] * 100:.0f}%")
    pending = [
        r
        for r in rows
        if r["recorded"] != r["suggested"] and r["suggested"] not in ("-", "unknown")
    ]
    if pending:
        print(f"\n{len(pending)} edit(s) where the ledger disagrees with the recorded verdict:")
        for r in pending:
            print(
                f"  {r['root_cause']}: recorded={r['recorded']} suggested={r['suggested']} "
                f"({r['runs_after']} runs / {r['failures_after']} failures since the edit)"
            )
    return 0


async def cmd_sim_verdicts(args: argparse.Namespace, settings: Settings) -> int:
    """Apply the ledger-derived verdicts (the success rate decides, not a human)."""
    store = _sim_store(settings)
    changes = store.apply_verdicts(dry_run=args.dry_run)
    if not args.dry_run:
        store.save()
    if not changes:
        print("SIM: no verdict changes (no exposure since the edits, or already current)")
        return 0
    for c in changes:
        print(
            f"{c['root_cause']}: {c['from']} -> {c['to']} "
            f"({c['runs_after']} runs, {c['failures_after']} failures since the edit)"
        )
    print("dry run, nothing written" if args.dry_run else f"{len(changes)} verdict(s) written")
    return 0


async def cmd_sim_sync(args: argparse.Namespace, settings: Settings) -> int:
    """Fold the observation ledger into SIM (idempotent per task id)."""
    store = _sim_store(settings)
    observations = await _sim_observations(settings)
    added = store.sync(observations)
    store.save()
    total = sum(added.values())
    print(f"scanned {len(observations)} observations, added {total} records")
    for root, n in sorted(added.items(), key=lambda kv: -kv[1]):
        if n:
            print(f"  {root}: +{n}")
    return 0


async def cmd_sim_record(args: argparse.Namespace, settings: Settings) -> int:
    """Record a harness edit with rationale + prediction (the paper's a_ij / o_ij)."""
    store = _sim_store(settings)
    provenance = {"model": args.model or "", "benchmark": args.benchmark or "", "round": args.round}
    attempt = store.record_edit(
        args.root_cause,
        component=args.component,
        change=args.change,
        rationale=args.rationale,
        prediction=args.prediction or "",
        verdict=args.verdict,
        provenance={k: v for k, v in provenance.items() if v not in ("", None)},
        symptom=args.symptom or "",
    )
    store.save()
    print(f"recorded {args.root_cause} <- {args.component}: {args.change[:70]} ({attempt['verdict']})")
    return 0


async def cmd_synergy(_: argparse.Namespace, settings: Settings) -> int:
    """14.13 step 3: aggregated model-pair synergy (measurement only)."""
    from memnc.synergy import compute_synergy_metrics, format_synergy

    bus = Bus(settings)
    await bus.connect()
    try:
        observations = await bus.list_observations()
        print(format_synergy(compute_synergy_metrics(observations), _.limit))
        return 0
    finally:
        await bus.close()


async def cmd_backup(args: argparse.Namespace, settings: Settings) -> int:
    """Cold-standby backup: dump durable KV buckets to a JSON file."""
    bus = Bus(settings)
    await bus.connect()
    try:
        data = await dump_buckets(bus)
    finally:
        await bus.close()
    # Grants, trust and observations are in the dump: owner-only, never umask-widened.
    fd = os.open(args.out, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
    counts = {k: len(v) for k, v in data["buckets"].items()}
    print(f"backup written to {args.out}: {counts}")
    return 0


async def cmd_restore(args: argparse.Namespace, settings: Settings) -> int:
    """Cold-standby restore: write a backup JSON back into the KV buckets."""
    with open(args.file, encoding="utf-8") as fh:
        data = json.load(fh)
    bus = Bus(settings)
    await bus.connect()
    try:
        counts = await restore_buckets(bus, data, purge=args.purge)
    finally:
        await bus.close()
    print(f"restored: {counts}")
    return 0


async def cmd_update(args: argparse.Namespace, settings: Settings) -> int:
    """Re-poll the newest memnc source on the nodes over NATS (self-update)."""
    from memnc.version import code_version

    bus = Bus(settings)
    await bus.connect()
    try:
        local = code_version()
        if args.check:
            nodes = await bus.list_nodes()
            print(f"source version: {local}")
            stale = []
            for node in sorted(nodes, key=lambda n: n.node_id):
                mark = "ok" if node.version == local else "STALE"
                if mark == "STALE":
                    stale.append(node.node_id)
                print(f"{node.node_id:<20} {node.version:<26} {mark}")
            print(f"\n{len(stale)} stale: {', '.join(stale) or '-'}")
            return 0

        nodes = await bus.list_nodes()
        targets = (
            [t.strip() for t in args.nodes.split(",") if t.strip()]
            if args.nodes
            else [n.node_id for n in nodes]
        )
        payload = {
            "ref": args.ref,
            "force": args.force,
            "dry_run": args.dry_run,
            "drain_timeout": args.drain_timeout,
            "requested_by": "meshctl",
        }
        statuses: dict[str, str] = {}

        async def on_status(msg) -> None:
            try:
                data = json.loads(msg.data)
            except ValueError:
                return
            node, state = data.get("node", "?"), data.get("state", "?")
            statuses[node] = state
            print(f"  {node:<20} {state:<12} {data.get('detail', '')}")

        subscription = None
        if args.wait:
            subscription = await bus.nc.subscribe("mesh.control.update", cb=on_status)

        for target in targets:
            await bus.nc.publish(
                f"mesh.node.{target}.update", json.dumps(payload).encode()
            )
            print(f"update requested: {target} (ref={args.ref}{', dry-run' if args.dry_run else ''})")
        if not subscription:
            return 0

        deadline = asyncio.get_event_loop().time() + args.wait
        while asyncio.get_event_loop().time() < deadline:
            if targets and all(statuses.get(t) in {"done", "error", "busy"} for t in targets):
                break
            await asyncio.sleep(1)
        await subscription.unsubscribe()
        final = {t: statuses.get(t, "timeout") for t in targets}
        print(f"\nresult: {final}")
        return 0 if all(v == "done" for v in final.values()) else 1
    finally:
        await bus.close()


async def cmd_roster(_: argparse.Namespace, settings: Settings) -> int:
    """T6: list live node roster entries (capabilities + presence)."""
    bus = Bus(settings)
    await bus.connect()
    try:
        nodes = await bus.list_nodes()
        if not nodes:
            print("no nodes in roster")
            return 0
        for node in nodes:
            print(
                f"{node.node_id}  roles={','.join(node.roles) or '-'}  "
                f"models={','.join(node.models) or '-'}  "
                f"disk={','.join(node.disk_models) or '-'}  "
                f"vram={node.vram_gb or 0:g}GB  gpu={node.gpu or '-'}  "
                f"updated={node.updated_at}"
            )
        return 0
    finally:
        await bus.close()


async def cmd_mreqs(args: argparse.Namespace, settings: Settings) -> int:
    """T7.5: list model requests (pending first)."""
    bus = Bus(settings)
    await bus.connect()
    try:
        requests = await bus.list_model_requests()
        if not requests:
            print("no model requests")
            return 0
        if getattr(args, "json", False):
            import json as _json

            print(
                _json.dumps(
                    [
                        {
                            "request_id": r.request_id,
                            "status": r.status,
                            "action": r.action,
                            "model": r.model,
                            "reason": r.reason,
                            "created_at": r.created_at,
                            "decided_by": r.decided_by,
                            "nodes_disk": list(r.nodes_disk),
                        }
                        for r in requests
                    ],
                    indent=2,
                )
            )
            return 0
        for r in requests:
            disk = f" disk@{','.join(r.nodes_disk)}" if r.nodes_disk else ""
            print(
                f"{r.request_id}  {r.status}  {r.action}  {r.model}{disk}"
                f"  task={r.task_id or '-'}  decided={r.decided_by or '-'}"
            )
        return 0
    finally:
        await bus.close()


async def cmd_decide(args: argparse.Namespace, settings: Settings) -> int:
    """T7.5: approve or reject a model request (human gate)."""
    bus = Bus(settings)
    await bus.connect()
    try:
        status = "approved" if args.action == "approve" else "rejected"
        requests = await bus.list_model_requests()
        rid, candidates = resolve_request_id(args.request_id, [r.request_id for r in requests])
        if not rid:
            if candidates:
                print(f"ambiguous request id {args.request_id}: {', '.join(candidates[:5])}")
            else:
                print(f"no model request matching {args.request_id}")
            return 1
        request = next(r for r in requests if r.request_id == rid)
        if request.status != "pending":
            print(f"{request.request_id} already {request.status}")
            return 1
        # T7: an approved pull is refused when the model is not whitelisted.
        if (
            status == "approved"
            and request.action == "pull"
            and not model_pull_allowed(request.model, settings.model_pull_whitelist)
        ):
            print(f"refused: {request.model} not in model_pull_whitelist")
            return 1
        request.status = status
        request.decided_by = args.by
        request.decided_at = datetime.now(UTC).isoformat()
        await bus.put_model_request(request)
        await bus.publish_model_decision(request)
        print(f"{request.request_id} {status} ({request.model})")
        return 0
    finally:
        await bus.close()


async def cmd_gate(args: argparse.Namespace, settings: Settings) -> int:
    """T3: approve or reject a task parked at the approval gate."""
    client = await _connect(settings)
    cmd = ControlCommand(
        action="decide",
        agent_id=args.by,
        task_id=args.task_id.lstrip("#"),
        approved=args.action == "approve",
    )
    try:
        response = await client.request(SUBJECT_CONTROL, cmd.model_dump_json().encode(), timeout=15)
        data = json.loads(response.data)
        if "error" in data:
            print(f"error: {data['error']}", file=sys.stderr)
            return 1
        print(f"{data['task_id']} {data['verdict']} -> {data['state']}")
        return 0
    finally:
        await client.close()


async def cmd_answer(args: argparse.Namespace, settings: Settings) -> int:
    """Reply to a task parked in WAIT_INPUT (an agent asked a question)."""
    client = await _connect(settings)
    cmd = ControlCommand(
        action="answer",
        agent_id=args.by,
        task_id=args.task_id.lstrip("#"),
        text=" ".join(args.text),
    )
    try:
        response = await client.request(SUBJECT_CONTROL, cmd.model_dump_json().encode(), timeout=15)
        data = json.loads(response.data)
        if "error" in data:
            print(f"error: {data['error']}", file=sys.stderr)
            return 1
        print(f"{data['task_id']} answered -> {data['state']}")
        return 0
    finally:
        await client.close()


async def cmd_pause(args: argparse.Namespace, settings: Settings) -> int:
    """T4: pause or resume a node's claim loop."""
    client = await _connect(settings)
    cmd = ControlCommand(action=args.verb, agent_id=args.by, node=args.node)
    try:
        response = await client.request(SUBJECT_CONTROL, cmd.model_dump_json().encode(), timeout=15)
        data = json.loads(response.data)
        if "error" in data:
            print(f"error: {data['error']}", file=sys.stderr)
            return 1
        state = "paused" if data["paused"] else "resumed"
        print(f"{data['node']} {state}")
        return 0
    finally:
        await client.close()


async def cmd_registry(_: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        capabilities = await bus.list_capabilities()
        if not capabilities:
            print("no capabilities advertised")
            return 0
        for cap in sorted(capabilities, key=lambda c: (c.agent_id, c.skill)):
            print(
                f"{cap.agent_id}  {cap.skill:<20} node={cap.node or '-'}  "
                f"load={cap.load:.2f}/{cap.capacity}  model={cap.model or '-'}  "
                f"contact={cap.contact or '-'}"
            )
        print(f"{len(capabilities)} capabilities advertised")
        return 0
    finally:
        await bus.close()


async def cmd_ledger(args: argparse.Namespace, settings: Settings) -> int:
    """M10: read the queryable mesh ledger.

    Preferred path is the agent-facing request/reply on mesh.ledger (any
    granted agent can do this); if no orchestrator answers, fall back to
    direct KV reads via the Bus.
    """
    client = await _connect(settings)
    try:
        try:
            response = await client.request(SUBJECT_LEDGER, b"{}", timeout=5)
            data = json.loads(response.data)
        except Exception:
            bus = Bus(settings)
            await bus.connect()
            try:
                data = await bus.read_ledger()
            finally:
                await bus.close()
        print(json.dumps(data, indent=2))
        return 0
    finally:
        await client.close()


async def cmd_grant(args: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        level = GrantLevel(args.level)
        grant = await bus.issue_grant(
            args.agent_id, level=level, granted_by=args.granted_by, ttl_s=args.ttl_s
        )
        print(
            f"granted {grant.level.value} to {grant.agent_id} (by {grant.granted_by},"
            f" ttl={args.ttl_s or 'never'} s)"
        )
        return 0
    finally:
        await bus.close()


async def cmd_grants(_: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        grants = await bus.list_grants()
        if not grants:
            print("no grants issued")
            return 0
        now = time.time()
        for grant in sorted(grants, key=lambda g: g.agent_id):
            expiry = (
                f"expires in {grant.expires_at - now:.0f}s"
                if grant.expires_at > 0
                else "never expires"
            )
            print(f"{grant.agent_id}  {grant.level.value:<5}  by={grant.granted_by}  {expiry}")
        print(f"{len(grants)} grants on file")
        return 0
    finally:
        await bus.close()


async def cmd_revoke_grant(args: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        await bus.revoke_grant(args.agent_id)
        print(f"revoked grant for {args.agent_id}")
        return 0
    finally:
        await bus.close()


async def cmd_revoke_node(args: argparse.Namespace, settings: Settings) -> int:
    """M7: revoke a whole node — roster cut + capability withdrawal + claim gate."""
    bus = Bus(settings)
    await bus.connect()
    try:
        record = await bus.revoke_node(args.node_id, reason=args.reason, by=args.by)
        print(f"revoked node {record.node_id} (reason={record.reason or '-'} by={record.by})")
        return 0
    finally:
        await bus.close()


async def cmd_reinstate_node(args: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        if await bus.reinstate_node(args.node_id):
            print(f"reinstate: tombstone for {args.node_id} removed")
        else:
            print(f"{args.node_id} was not revoked")
        return 0
    finally:
        await bus.close()


async def cmd_revocations(_: argparse.Namespace, settings: Settings) -> int:
    bus = Bus(settings)
    await bus.connect()
    try:
        revocations = await bus.list_revocations()
        if not revocations:
            print("no revoked nodes")
            return 0
        for record in sorted(revocations, key=lambda r: r.node_id):
            print(f"{record.node_id}  by={record.by}  reason={record.reason or '-'}")
        print(f"{len(revocations)} node(s) revoked")
        return 0
    finally:
        await bus.close()


async def cmd_backend(args: argparse.Namespace, settings: Settings) -> int:
    """Backend lifecycle, routed through memnc.control adapters.

    memnc owns the contract; llauncher/ollama only translate. No NATS needed —
    this command must work when the mesh itself is down.
    """
    import json

    from . import control

    adapters = control.controls(settings)
    action = getattr(args, "action", "list")

    if action == "list":
        rows = control.collect(adapters, backend=getattr(args, "backend", ""))
        if getattr(args, "json", False):
            print(json.dumps([row.as_dict() for row in rows], indent=2))
            return 0
        if not rows:
            print("no backends found (no adapter could be queried)")
            return 1
        for row in rows:
            models = ",".join(row.models[:3]) or "-"
            if len(row.models) > 3:
                models += f",+{len(row.models) - 3}"
            print(
                f"{row.name:<14} {row.backend:<10} {row.state:<8} {row.health:<6} "
                f"{row.endpoint or '-':<28} {row.service or '-':<24} {models}"
            )
        return 0

    name = args.name
    found = control.find_control(name, adapters)
    if found is None:
        known = ", ".join(row.name for row in control.collect(adapters)) or "none"
        print(f"unknown backend instance {name!r} (known: {known})")
        return 2
    adapter, svc = found

    if action == "status":
        # Prefer the merged row: lifecycle from one adapter, model inventory
        # from another (e.g. llauncher knows the unit, ollama knows its models).
        merged = next((row for row in control.collect(adapters) if row.name == svc.name), svc)
        print(f"name     {merged.name}")
        print(f"adapter  {adapter.name}")
        print(f"state    {merged.state}")
        print(f"health   {merged.health}")
        print(f"endpoint {merged.endpoint or '-'}")
        print(f"service  {merged.service or '-'}")
        print(f"models   {', '.join(merged.models) or '-'}")
        if merged.detail:
            print(f"detail   {merged.detail}")
        return 0

    if action == "logs":
        try:
            text = adapter.logs(name, getattr(args, "lines", 60))
        except control.BackendError as exc:
            print(f"no logs: {exc}")
            return 1
        print(text.rstrip())
        return 0

    result = getattr(adapter, action)(name)
    print(
        f"{result.action} {result.backend}/{result.name}: "
        f"{'ok' if result.ok else 'FAILED'}"
        + (f" — {result.message}" if result.message else "")
    )
    return 0 if result.ok else 1


async def cmd_doctor(_: argparse.Namespace, settings: Settings) -> int:
    ok = True
    print(f"NATS       {settings.nats_url}")
    bus = Bus(settings)
    try:
        # Wrap so an unresolvable NATS host (e.g. the Docker service name `nats`
        # from .env used from the host shell) degrades to FAILED instead of
        # hanging in the reconnect/DNS loop. Plan §9/§12: warn, don't block.
        await asyncio.wait_for(bus.connect(attempts=3), timeout=8)
        assert bus.js is not None
        info = await bus.js.stream_info(settings.stream_name)
        print(f"stream     {info.config.name}  messages={info.state.messages}")
        print(f"kv         {settings.kv_bucket}  ok")
        # P4 slice 2: report nodes whose roster fingerprint differs from
        # this host's code — the upgrade list for the fleet.
        try:
            nodes = await bus.list_nodes()
            mine = code_version()
            print(f"code       {mine}")
            for node in nodes:
                stale = is_stale(node.version, mine)
                mark = "STALE" if stale else "ok"
                print(f"  node {node.node_id:<20} {node.version}  {mark}")
                if stale:
                    ok = False
        except Exception:  # noqa: BLE001 - roster view is best effort
            print("roster     unavailable", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001
        print(f"stream     FAILED: {exc}", file=sys.stderr)
        ok = False

    backend = make_backend(settings)
    try:
        models = await backend.list_models()
        print(
            f"inference  {settings.inference_provider} @ "
            f"{settings.inference_base_url}  models={len(models)}"
        )
        for role, model in settings.models().items():
            present = _model_present(model, models)
            mark = "ok" if present else "MISSING"
            print(f"  {role.value:<8} {model}  {mark}")
            if not present:
                ok = False
    except Exception as exc:  # noqa: BLE001
        print(f"inference  FAILED: {exc}", file=sys.stderr)
        ok = False
    finally:
        await backend.close()
        await bus.close()

    print("healthy" if ok else "degraded")
    return 0 if ok else 1


def _model_present(model: str, models: list[str]) -> bool:
    if model in models or f"{model}:latest" in models:
        return True
    base = model.split(":")[0]
    return any(candidate.split(":")[0] == base for candidate in models)


async def _backlog_store(client) -> BacklogStore:
    return BacklogStore(client.jetstream())


_HEADING_RE = re.compile(r"^(#{1,6})\s+(.*)$")
_SECTION_RE = re.compile(r"(\d+(?:\.\d+)+[a-z]?)\b")


def _roadmap_context(prompt: str, max_chars: int = 12000) -> str:
    """Resolve section references (§14.15.11) in a backlog prompt to roadmap text.

    The planner used to treat the short evidence excerpt as the whole roadmap and
    answered "section does not exist" for sections that do exist ~3400 lines in.
    Passing the referenced section verbatim removes that failure class.
    """
    from .board import ROADMAP

    try:
        text = ROADMAP.read_text(encoding="utf-8")
    except OSError:
        return ""
    lines = text.splitlines()
    heads: list[tuple[int, int, list[str]]] = []
    for no, line in enumerate(lines):
        m = _HEADING_RE.match(line)
        if m:
            heads.append((no, len(m.group(1)), _SECTION_RE.findall(m.group(2))))
    if not heads:
        return ""
    known = {ref for _, _, refs in heads for ref in refs}
    wanted = [ref for ref in dict.fromkeys(_SECTION_RE.findall(prompt)) if ref in known]
    chunks: list[str] = []
    used = 0
    for ref in wanted:
        for idx, (no, level, refs) in enumerate(heads):
            if ref not in refs:
                continue
            end = len(lines)
            for later_no, later_level, _ in heads[idx + 1 :]:
                if later_level <= level:
                    end = later_no
                    break
            body = "\n".join(lines[no:end]).strip()
            if len(body) > max_chars:
                body = body[:max_chars] + "\n… (gekürzt, Rest per read_file)"
            chunk = f"docs/roadmap.md §{ref} (Zeilen {no + 1}-{end}):\n{body}"
            if used + len(chunk) > max_chars:
                break
            chunks.append(chunk)
            used += len(chunk)
            break
    if not chunks:
        return ""
    return (
        "AUSZUG AUS DER ROADMAP (per Abschnittsnummer aufgeloest). Das ist die "
        "Referenz fuer diese Aufgabe - der Evidence-Text im Task ist nur ein "
        "Auszug, nicht die ganze Datei. Nicht die komplette roadmap.md lesen.\n\n"
        + "\n\n".join(chunks)
    )


async def _backlog_submit(
    client,
    settings: Settings,
    prompt: str,
    prefer_node: str = "",
    harness: str = "",
    context: str = "",
) -> str:
    """Submit one backlog task to the mesh, return the mesh task id."""
    submission = TaskSubmission(
        task=prompt, context=context, fanout=1, claimable=True,
        prefer_node=prefer_node, harness=harness,
    )
    response = await client.request(
        SUBJECT_SUBMIT_NODE.format(node=settings.node_name),
        submission.model_dump_json().encode(),
        timeout=10,
    )
    data = json.loads(response.data)
    if "error" in data:
        raise RuntimeError(data["error"])
    return str(data["task_id"])


async def _backlog_watch(client, task_id: str, settings: Settings | None = None) -> str:
    """Follow a mesh task to a terminal event; return the final event name.

    JetStream ordered consumer (deliver_all): fast tasks can hit a terminal
    event before the core-NATS subscription would be live, so the watcher
    must receive the retained history too.

    The event stream alone is not enough: a task that fails while the watcher
    is (re)connecting leaves the driver blocked for the whole 30 min window.
    Every idle poll therefore also reads the task snapshot and returns as soon
    as the stored state is terminal.
    """
    kv = None
    if settings is not None:
        try:
            kv = await client.jetstream().key_value(settings.kv_bucket)
        except Exception:  # noqa: BLE001 - watching must not die on a KV hiccup
            kv = None
    subject = SUBJECT_EVENTS.format(task_id=task_id)
    subscription = await client.jetstream().subscribe(subject, ordered_consumer=True)
    try:
        while True:
            try:
                message = await subscription.next_msg(timeout=5.0)
            except Exception:
                if kv is not None:
                    try:
                        entry = await kv.get(f"task.{task_id}")
                        state = str(json.loads(entry.value).get("state", "")).upper()
                        if state in {"DONE", "FAILED", "CANCELED", "CANCELLED"}:
                            return f"task.{state.lower()}"
                    except Exception:  # noqa: BLE001 - missing key / decode
                        pass
                continue
            try:
                envelope = json.loads(message.data)
            except json.JSONDecodeError:
                continue
            event = (envelope.get("payload") or {}).get("event", "")
            if event in _TERMINAL_EVENTS:
                return event
    finally:
        await subscription.unsubscribe()


async def cmd_backlog_add(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    try:
        store = await _backlog_store(client)
        task = await store.add(
            title=args.title,
            prompt=args.prompt or args.title,
            plan_id=args.plan_id or "",
            deps=args.dep or [],
            harness=args.harness or "",
        )
        print(task.id)
        return 0
    finally:
        await client.close()


async def cmd_backlog_list(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    try:
        store = await _backlog_store(client)
        tasks = await store.list()
        if args.plan_id:
            tasks = [t for t in tasks if t.plan_id == args.plan_id]
        if getattr(args, "json", False):
            import json as _json

            print(
                _json.dumps(
                    [
                        {
                            "id": t.id,
                            "status": t.status,
                            "plan_id": t.plan_id,
                            "attempts": t.attempts,
                            "mesh_task_id": t.mesh_task_id,
                            "title": t.title,
                        }
                        for t in tasks
                    ],
                    indent=2,
                )
            )
            return 0
        for t in tasks:
            print(
                f"{t.id}  {t.status:<8}  plan={t.plan_id or '-':<12} "
                f"attempts={t.attempts}/{MAX_ATTEMPTS}  "
                f"mesh={t.mesh_task_id or '-':<20}  {t.title}"
            )
        if not tasks:
            print("backlog empty")
        return 0
    finally:
        await client.close()


def _mesh_dep_checker(settings: Settings) -> Callable[[str], Awaitable[bool]]:
    """Resolve deps that reference mesh task ids (not backlog ids).

    Satisfied when the mesh task is in a terminal state (done, failed or
    cancelled): backlog deps injected as mesh ids express ordering, not a
    success gate — a terminal-failed attempt is followed by backlog
    strong-retries, and blocking on it deadlocks the driver forever (see
    docs/roadmap.md). Unknown ids stay blocked.
    """
    snapshots: dict[str, bool] | None = None

    async def check(dep: str) -> bool:
        nonlocal snapshots
        if dep.startswith("b-"):
            return False
        if snapshots is None:
            bus = Bus(settings)
            try:
                await bus.connect()
                snapshot_list = await bus.list_tasks()
            finally:
                await bus.close()
            snapshots = {
                s.task_id: s.state in TERMINAL_STATES for s in snapshot_list
            }
        return snapshots.get(dep, False)

    return check


MESH_NOT_READY_BACKOFF_S = 5.0


def is_mesh_not_ready(exc: BaseException) -> bool:
    """True when a submit failed because nothing answers on the subject yet."""
    text = str(exc).lower()
    return "no responders" in text


async def _release_claim(store, backlog_id: str) -> None:
    """Put a claimed entry back to planned without touching its attempt budget."""
    task = await store.get(backlog_id)
    if task is None:
        return
    task.status = "planned"
    task.claimant = ""
    task.claimed_at = ""
    task.mesh_task_id = ""
    kv = await store._ensure_kv()
    await kv.put(task.id, task.model_dump_json().encode())


async def _driver_cycle(client, settings: Settings, driver: str) -> bool:
    """One claim->submit->watch->mark cycle. Returns True when work was done."""
    store = await _backlog_store(client)
    claimed = await store.next_claimable(driver, dep_checker=_mesh_dep_checker(settings))
    if claimed is None:
        return False
    print(f"{driver}: claimed {claimed.id} ({claimed.title})", flush=True)
    try:
        mesh_task_id = await _backlog_submit(
            client,
            settings,
            claimed.prompt,
            prefer_node=claimed.prefer_node,
            harness=claimed.harness,
            context=_roadmap_context(claimed.prompt),
        )
        await store.mark(claimed.id, "claimed", mesh_task_id=mesh_task_id)
        # A watched task that never reaches a terminal state used to wedge the
        # whole driver: one stuck submission meant every later backlog entry
        # sat at "planned" for hours. Bound the wait and treat the expiry as
        # a failed attempt so the retry budget can move the work along.
        try:
            event = await asyncio.wait_for(
                _backlog_watch(client, mesh_task_id, settings), timeout=BACKLOG_WATCH_TIMEOUT_S
            )
        except TimeoutError:
            event = "watch.timeout"
            print(
                f"{driver}: {claimed.id} watch timed out after "
                f"{BACKLOG_WATCH_TIMEOUT_S}s (mesh {mesh_task_id})",
                file=sys.stderr,
                flush=True,
            )
        final = "done" if event in ("task.done", "state.done") else "failed"
        await store.mark(claimed.id, final, mesh_task_id=mesh_task_id)
        print(f"{driver}: {claimed.id} -> {final} (mesh {mesh_task_id})", flush=True)
    except Exception as exc:  # noqa: BLE001 - failed submission burns one attempt
        if is_mesh_not_ready(exc):
            # "no responders" means nothing is subscribed to the submit subject
            # yet (orchestrator still starting). Burning an attempt here cost 43
            # backlog entries in one second on 2026-11-28: re-plan and wait.
            await _release_claim(store, claimed.id)
            print(f"{driver}: {claimed.id} -> planned again (mesh api not ready: {exc})", flush=True)
            await asyncio.sleep(MESH_NOT_READY_BACKOFF_S)
            return True
        final = "failed"
        await store.mark(claimed.id, "failed")
        print(f"{driver}: {claimed.id} -> failed ({exc})", flush=True)
    # Weak->strong routing: one-shot strong-node retry after the attempts
    # budget is exhausted (mark() flips back to planned while budget lasts).
    if final == "failed":
        task = await store.get(claimed.id)
        if task and should_strong_retry(task, settings.strong_node):
            retry = make_strong_retry(task, settings.strong_node)
            await store.add(
                title=retry.title,
                prompt=retry.prompt,
                plan_id=retry.plan_id,
                deps=retry.deps,
                prefer_node=retry.prefer_node,
                strong_retry=True,
                harness=retry.harness,
            )
            print(
                f"{driver}: strong-retry queued (prefer {retry.prefer_node}) for {claimed.id}",
                flush=True,
            )
    return True


async def _backlog_plan(args: argparse.Namespace, settings: Settings) -> int:
    """Decompose a plan text into backlog entries sharing a plan_id."""
    tasks = decompose_plan(args.plan)
    if not tasks:
        print("error: plan text is empty", file=sys.stderr)
        return 1
    if args.dry_run:
        for i, text in enumerate(tasks, 1):
            print(f"{i}. {text}")
        return 0

    client = await _connect(settings)
    try:
        store = await _backlog_store(client)
        prev_id = ""
        for i, text in enumerate(tasks, 1):
            words = text.split()
            title = " ".join(words[:8]) + ("..." if len(words) > 8 else "")
            deps = [prev_id] if args.chain and prev_id else []
            task = await store.add(
                title=title, prompt=text, plan_id=args.plan_id, deps=deps,
                harness=args.harness or "",
            )
            prev_id = task.id
            print(f"added {task.id} [{i}/{len(tasks)}] deps={deps} {title}")
        return 0
    finally:
        await client.close()


async def cmd_roadmap_sync(args: argparse.Namespace, settings: Settings) -> int:
    """Import the roadmap's open rows into the backlog.

    The roadmap is the map, the backlog is the queue; this is the one-way
    sync that stops every open row from being retyped as a task prompt.
    Idempotent via the ``[T<id>]`` marker in the backlog title.
    """
    from pathlib import Path

    path = Path(args.file).expanduser()
    rows = open_tasks(path.read_text(encoding="utf-8"))
    client = await _connect(settings)
    try:
        store = await _backlog_store(client)
        existing = await store.list()
        pending = missing_roadmap_rows(rows, [t.title for t in existing])
        if args.dry_run:
            for row in pending:
                print(f"{row.status} {row.task_id}  {row.epic}: {row.title}")
            print(f"--dry-run: {len(pending)} of {len(rows)} open rows would be added")
            return 0
        for row in pending:
            task = await store.add(
                title=row.backlog_title(),
                prompt=row.backlog_prompt(),
                plan_id=args.plan_id,
            )
            print(f"{task.id}  {row.task_id}  {row.title}")
        print(
            f"roadmap-sync: {len(pending)} added, "
            f"{len(rows) - len(pending)} already in the backlog"
        )
        return 0
    finally:
        await client.close()


def cmd_backlog_plan(args: argparse.Namespace, settings: Settings):
    return _backlog_plan(args, settings)


async def cmd_steer(args: argparse.Namespace, settings: Settings) -> int:
    """Deterministic steering brief (see memnc.steer)."""
    from .steer import collect, render

    brief = await collect(settings)
    if args.json:
        import json as _json

        print(
            _json.dumps(
                {
                    "mesh_up": brief.mesh_up,
                    "driver": brief.driver,
                    "active": brief.active,
                    "wait_input": brief.wait_input,
                    "stuck": brief.stuck,
                    "backlog_exhausted": brief.exhausted,
                    "needs_attention": brief.needs_attention,
                },
                indent=2,
            )
        )
    else:
        print(render(brief))
    return 0


async def cmd_backlog_reset(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    try:
        store = await _backlog_store(client)
        task = await store.get(args.backlog_id)
        if task is None:
            print("not found")
            return 1
        task.status = "planned"
        task.claimant = ""
        task.claimed_at = ""
        task.mesh_task_id = ""
        if args.reset_attempts:
            # After an outage every entry may sit at MAX_ATTEMPTS; without this
            # a reset lands in `planned` but the next failure re-fails it at once.
            task.attempts = 0
        task.updated_at = datetime.now(UTC).isoformat(timespec="seconds")
        kv = await store._ensure_kv()
        await kv.put(task.id, task.model_dump_json().encode())
        print(f"{task.id} -> planned")
        return 0
    finally:
        await client.close()


async def cmd_backlog_del(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    try:
        store = await _backlog_store(client)
        deleted = await store.delete(args.backlog_id, force=args.force)
        if not deleted:
            print("not found")
            return 1
        print(f"deleted {args.backlog_id}")
        return 0
    except ValueError as exc:
        print(f"refused: {exc}")
        return 1
    finally:
        await client.close()


async def _maybe_wake_idle(
    get_store, settings: Settings, waker: WolWaker
) -> bool:
    """P4 slice 3: planned backlog work + WOL config -> wake the reserve host.

    ``get_store`` is a zero-arg callable returning the BacklogStore (in the
    driver loop: a partial of ``_backlog_store`` over the connected client).
    Throttling lives in the WolWaker, so an idle loop cannot flood the
    sleeping host with packets.
    """
    if not waker.enabled:
        return False
    result = get_store() if callable(get_store) else get_store
    store = await result if inspect.isawaitable(result) else result
    planned = [t for t in await store.list() if t.status == "planned"]
    if not planned:
        return False
    sent = waker.maybe_wake()
    if sent:
        print(f"backlog: {len(planned)} planned -> WOL packet sent", flush=True)
    return sent


async def cmd_backlog_run(args: argparse.Namespace, settings: Settings) -> int:
    client = await _connect(settings)
    waker = WolWaker(settings.wol_mac, settings.wol_min_interval_s)
    try:
        driver = args.driver or f"driver-{settings.node_name}"
        if args.once:
            return 0 if await _driver_cycle(client, settings, driver) else 0
        while True:
            try:
                worked = await _driver_cycle(client, settings, driver)
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                print(f"driver error: {exc}", file=sys.stderr, flush=True)
                worked = False
            if not worked:
                await _maybe_wake_idle(lambda: _backlog_store(client), settings, waker)
                await asyncio.sleep(args.idle_sleep)
    finally:
        await client.close()


async def cmd_board_feed(args: argparse.Namespace, settings: Settings) -> int:
    """Bridge the roadmap board into the mesh pipeline (reconcile + fill)."""
    from pathlib import Path

    from .board_feed import FeedStore, InProcessBoard, MCPBoard

    store = FeedStore(Path(settings.experience_store_path).parent / "board-feed.json")
    roadmap = Path(args.file)
    if args.mcp:
        board = MCPBoard(roadmap, write=not args.dry_run)
        await board.__aenter__()
        try:
            return await _feed_loop(args, settings, board, store)
        finally:
            await board.__aexit__(None, None, None)
    return await _feed_loop(args, settings, InProcessBoard(roadmap, write=not args.dry_run), store)


async def _feed_loop(args, settings: Settings, board, store) -> int:
    from .board_feed import BoardFeeder

    # --dry-run previews the board only; it must not need a reachable mesh.
    bus = None if args.dry_run else Bus(settings)
    if bus is not None:
        await bus.connect()

    async def submit(text: str) -> str:
        if bus is None:
            raise RuntimeError("dry run: no submit")
        submission = TaskSubmission(task=text, claimable=args.mode == "pull")
        response = await bus.nc.request(  # type: ignore[union-attr]
            SUBJECT_SUBMIT_NODE.format(node=settings.node_name),
            submission.model_dump_json().encode(),
            timeout=10,
        )
        data = json.loads(response.data)
        if "error" in data:
            raise RuntimeError(data["error"])
        return str(data["task_id"])

    async def snapshot(task_id: str):
        if bus is None:
            return None
        return await bus.get_snapshot(task_id)

    feeder = BoardFeeder(
        board,
        submit,
        snapshot,
        store,
        capacity=args.capacity,
        mode=args.mode,
        max_attempts=args.max_attempts,
        dry_run=args.dry_run,
    )
    try:
        while True:
            result = await feeder.tick()
            print(json.dumps(result.summary(), indent=2), flush=True)
            if args.once:
                return 0
            await asyncio.sleep(args.interval)
    finally:
        if bus is not None:
            await bus.close()


def cmd_wol(args: argparse.Namespace, settings: Settings) -> int:
    mac = args.mac or settings.wol_mac
    if not mac:
        print("no MAC: pass --mac or set WOL_MAC", file=sys.stderr)
        return 2
    try:
        send_wol(mac)
    except ValueError as exc:
        print(f"invalid MAC: {exc}", file=sys.stderr)
        return 2
    print(f"WOL packet sent to {mac}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="meshctl")
    subparsers = parser.add_subparsers(dest="command", required=True)

    submit = subparsers.add_parser("submit", help="submit a task")
    submit.add_argument("task")
    submit.add_argument("--context", default="")
    submit.add_argument(
        "--watch", action="store_true", help="follow the task's events until it finishes"
    )
    submit.add_argument(
        "--fanout", action="store_true", help="M10: split the plan into independent subtasks"
    )
    submit.add_argument(
        "--claimable", action="store_true", help="M11: leave in RECEIVED for agents to self-claim"
    )
    submit.add_argument(
        "--node", default=None, help="M15: target orchestrator node (default: local node)"
    )
    submit.add_argument(
        "--needs-vram", type=float, default=0.0, help="T6: VRAM (GB) the claiming node must have"
    )
    submit.add_argument(
        "--prefer",
        default="",
        help="Weak->strong routing: node_name prefix the task prefers",
    )
    submit.add_argument(
        "--needs-model", default="", help="T6: model name the claiming node must serve"
    )
    submit.add_argument(
        "--needs-role", action="append", default=None, help="T6: allowed claiming role (repeatable)"
    )
    submit.add_argument(
        "--gate",
        default="never",
        choices=["always", "fail", "never"],
        help="T3: human approval gate at the critique step",
    )
    submit.add_argument(
        "--harness", default="", help="14.14: coder harness for this task (e.g. pi); empty = node default"
    )
    submit.set_defaults(func=cmd_submit)

    gate = subparsers.add_parser(
        "gate", help="T3: approve/reject a task parked at the approval gate"
    )
    gate.add_argument("action", choices=["approve", "reject"])
    gate.add_argument("task_id", help="parked task id (prefix not supported)")
    gate.add_argument("--by", default="meshctl")
    gate.set_defaults(func=cmd_gate)

    answer = subparsers.add_parser(
        "answer", help="reply to a task parked in WAIT_INPUT (agent asked)"
    )
    answer.add_argument("task_id", help="task id (prefix match)")
    answer.add_argument("text", nargs="+", help="the human's reply")
    answer.add_argument("--by", default="meshctl")
    answer.set_defaults(func=cmd_answer)

    pause = subparsers.add_parser("pause", help="T4: stop a node from claiming work")
    pause.add_argument("node")
    pause.add_argument("--by", default="meshctl")
    pause.set_defaults(func=cmd_pause, verb="pause_node")

    resume = subparsers.add_parser("resume", help="T4: let a paused node claim again")
    resume.add_argument("node")
    resume.add_argument("--by", default="meshctl")
    resume.set_defaults(func=cmd_pause, verb="resume_node")

    roster = subparsers.add_parser("roster", help="T6: list live node capabilities")
    roster.set_defaults(func=cmd_roster)

    update = subparsers.add_parser(
        "update", help="re-poll the newest memnc on the nodes over NATS"
    )
    update.add_argument("--check", action="store_true", help="compare roster versions with the host")
    update.add_argument("--nodes", default="", help="comma separated node ids (default: all)")
    update.add_argument("--ref", default="main")
    update.add_argument("--force", action="store_true", help="update even with active tasks")
    update.add_argument("--dry-run", action="store_true")
    update.add_argument("--wait", type=int, default=0, help="seconds to follow status events")
    update.add_argument("--drain-timeout", type=int, default=900, help="seconds to wait for idle")
    update.set_defaults(func=cmd_update)

    exp = subparsers.add_parser(
        "exp", help="15.3 item 5: read the automated experience store"
    )
    exp.add_argument("--topic", default=None, help="only bullets in TOPIC")
    exp.add_argument(
        "--limit", type=int, default=50, help="max bullets to print (default 50)"
    )
    exp.set_defaults(func=cmd_exp)

    dream = subparsers.add_parser(
        "dream", help="14.13 Step 6: nightly dreaming pass (dry-run default)"
    )
    dream_mode = dream.add_mutually_exclusive_group()
    dream_mode.add_argument(
        "--dry-run", action="store_true", help="print bullets only (default)"
    )
    dream_mode.add_argument(
        "--apply", action="store_true", help="merge bullets into the experience store"
    )
    dream.set_defaults(func=cmd_dream)

    obslast = subparsers.add_parser(
        "obslast", help="14.13 step 2: latest deposited task observations"
    )
    obslast.add_argument("--model", default=None, help="only tasks served by MODEL")
    obslast.add_argument("--limit", type=int, default=10)
    obslast.set_defaults(func=cmd_obslast)
    ask = subparsers.add_parser(
        "ask", help="M11d: ask a natural-language question about the mesh"
    )
    ask.add_argument("question", help="the question, in quotes")
    ask.set_defaults(func=cmd_ask)


    pheromone = subparsers.add_parser(
        "pheromone", help="14.15.10: pheromone routing field (ACO scores)"
    )
    pheromone.add_argument("--task-type", default=None, help="filter by task type slug")
    pheromone.add_argument(
        "--pick",
        metavar="TASK_TYPE",
        default=None,
        help="choose the best edge for TASK_TYPE from the live field",
    )
    pheromone.set_defaults(func=cmd_pheromone)

    synergy = subparsers.add_parser(
        "synergy", help="14.13 step 3: aggregated model-pair synergy"
    )
    synergy.add_argument("--limit", type=int, default=10)
    synergy.set_defaults(func=cmd_synergy)

    sim = subparsers.add_parser(
        "sim", help="self-improvement memory (arXiv 2611.18856)"
    )
    sim_sub = sim.add_subparsers(dest="sim_cmd", required=True)

    sim_list = sim_sub.add_parser("list", help="problems, edits, observed failures")
    sim_list.set_defaults(func=cmd_sim_list)

    sim_show = sim_sub.add_parser("show", help="full history of one root cause")
    sim_show.add_argument("root_cause")
    sim_show.set_defaults(func=cmd_sim_show)

    sim_digest = sim_sub.add_parser("digest", help="compact block for prompts")
    sim_digest.add_argument("--limit", type=int, default=12)
    sim_digest.set_defaults(func=cmd_sim_digest)

    sim_evidence = sim_sub.add_parser(
        "evidence", help="failures before vs after each edit (from the ledger)"
    )
    sim_evidence.add_argument("root_cause", nargs="?", default="")
    sim_evidence.add_argument("--model", default="")
    sim_evidence.set_defaults(func=cmd_sim_evidence)

    sim_sync = sim_sub.add_parser("sync", help="fold the observation ledger into SIM")
    sim_sync.set_defaults(func=cmd_sim_sync)

    sim_verdicts = sim_sub.add_parser(
        "verdicts", help="apply ledger-derived verdicts (success rate decides)"
    )
    sim_verdicts.add_argument("--dry-run", action="store_true")
    sim_verdicts.set_defaults(func=cmd_sim_verdicts)

    sim_record = sim_sub.add_parser("record", help="record a harness edit + rationale")
    sim_record.add_argument("root_cause")
    sim_record.add_argument(
        "--component", required=True, help="prompt|limit|gate|model|context|code"
    )
    sim_record.add_argument("--change", required=True)
    sim_record.add_argument("--rationale", required=True)
    sim_record.add_argument("--prediction", default="")
    sim_record.add_argument(
        "--verdict",
        choices=["retain", "revise", "replace", "remove", "unknown"],
        default="unknown",
    )
    sim_record.add_argument("--model", default="")
    sim_record.add_argument("--benchmark", default="")
    sim_record.add_argument("--round", type=int, default=None)
    sim_record.add_argument("--symptom", default="")
    sim_record.set_defaults(func=cmd_sim_record)

    similar = subparsers.add_parser(
        "similar",
        help="14.13 step 4: rank past task observations against a query",
    )
    similar.add_argument("query", nargs="*", help="free-text task query")
    similar.add_argument(
        "--task-id", default=None, help="use this deposited observation's task as query"
    )
    similar.add_argument("--limit", type=int, default=10)
    similar.add_argument("--half-life", type=float, default=14.0, help="days")
    similar.set_defaults(func=cmd_similar)

    tail = subparsers.add_parser("tail", help="follow a task's event stream")
    tail.add_argument("task_id")
    tail.add_argument("--limit", type=int, default=None)
    tail.set_defaults(func=cmd_tail)

    state = subparsers.add_parser("state", help="print a task snapshot")
    state.add_argument("task_id")
    state.set_defaults(func=cmd_state)
    trace = subparsers.add_parser("trace", help="T5: replay a task's coder/critic debate")
    trace.add_argument("task_id")
    trace.set_defaults(func=cmd_trace)

    tasks = subparsers.add_parser("tasks", help="list tasks")
    tasks.add_argument("--json", action="store_true", help="machine-readable output")
    tasks.set_defaults(func=cmd_tasks)

    mreqs = subparsers.add_parser("mreqs", help="T7.5: list model requests (pending first)")
    mreqs.add_argument("--json", action="store_true", help="machine-readable output")
    mreqs.set_defaults(func=cmd_mreqs)

    decide = subparsers.add_parser(
        "decide", help="T7.5: approve/reject a model request (human gate)"
    )
    decide.add_argument("action", choices=["approve", "reject"])
    decide.add_argument("request_id", help="request id (prefix match)")
    decide.add_argument("--by", default="meshctl")
    decide.set_defaults(func=cmd_decide)

    registry = subparsers.add_parser("registry", help="list advertised capability records")
    registry.set_defaults(func=cmd_registry)

    ledger = subparsers.add_parser(
        "ledger", help="M10: query the mesh ledger (registry+grants+trust+tasks)"
    )
    ledger.set_defaults(func=cmd_ledger)

    grant = subparsers.add_parser("grant", help="issue a capability grant (M9 permission chain)")
    grant.add_argument("agent_id")
    grant.add_argument("--level", default="chain", choices=[lv.value for lv in GrantLevel])
    grant.add_argument("--granted-by", default="orchestrator")
    grant.add_argument("--ttl-s", type=float, default=0, help="expiry in seconds (0 = never)")
    grant.set_defaults(func=cmd_grant)

    grants = subparsers.add_parser("grants", help="list issued capability grants")
    grants.set_defaults(func=cmd_grants)

    revoke = subparsers.add_parser("revoke", help="revoke an agent's capability grant")
    revoke.add_argument("agent_id")
    revoke.set_defaults(func=cmd_revoke_grant)
    revoke_node = subparsers.add_parser(
        "revoke-node", help="M7: revoke a whole node (roster cut, caps withdrawn, claims denied)"
    )
    revoke_node.add_argument("node_id")
    revoke_node.add_argument("--reason", default="")
    revoke_node.add_argument("--by", default="meshctl")
    revoke_node.set_defaults(func=cmd_revoke_node)
    reinstate = subparsers.add_parser(
        "reinstate", help="M7: remove a node revocation tombstone (node rejoins on next heartbeat)"
    )
    reinstate.add_argument("node_id")
    reinstate.set_defaults(func=cmd_reinstate_node)
    revocations = subparsers.add_parser("revocations", help="list revoked nodes")
    revocations.set_defaults(func=cmd_revocations)

    backup = subparsers.add_parser(
        "backup", help="cold-standby backup: dump durable KV buckets to JSON"
    )
    backup.add_argument("--out", required=True, help="output JSON file")
    backup.set_defaults(func=cmd_backup)

    restore = subparsers.add_parser(
        "restore", help="cold-standby restore: write a backup JSON back into KV"
    )
    restore.add_argument("file", help="backup JSON file")
    restore.add_argument(
        "--purge",
        action="store_true",
        help="delete live keys missing from the backup (exact mirror)",
    )
    restore.set_defaults(func=cmd_restore)

    doctor = subparsers.add_parser("doctor", help="check connectivity and models")
    doctor.set_defaults(func=cmd_doctor)

    backend_parser = subparsers.add_parser(
        "backend", help="backend lifecycle via adapters (llauncher, ollama, ...)"
    )
    backend_sub = backend_parser.add_subparsers(dest="action", required=True)

    backend_list = backend_sub.add_parser("list", help="every known backend instance")
    backend_list.add_argument("--backend", default="", help="only this adapter")
    backend_list.add_argument("--json", action="store_true", help="machine-readable")
    backend_list.set_defaults(func=cmd_backend, name=None)

    for verb, verb_help in (
        ("status", "one backend instance in detail"),
        ("start", "start a backend instance"),
        ("stop", "stop a backend instance"),
        ("restart", "restart a backend instance"),
        ("logs", "show recent logs"),
    ):
        sub = backend_sub.add_parser(verb, help=verb_help)
        sub.add_argument("name")
        if verb == "logs":
            sub.add_argument("-n", "--lines", type=int, default=60)
        sub.set_defaults(func=cmd_backend)

    backlog_add = subparsers.add_parser(
        "backlog-add", help="add a task to the backlog (optionally under a plan)"
    )
    backlog_add.add_argument("title")
    backlog_add.add_argument("--prompt", default="", help="coder prompt; defaults to title")
    backlog_add.add_argument("--plan-id", default="")
    backlog_add.add_argument("--dep", action="append", help="backlog id this depends on")
    backlog_add.add_argument(
        "--harness", default="",
        help="coder harness for this task (e.g. pi); empty = node default",
    )
    backlog_add.set_defaults(func=cmd_backlog_add)

    backlog_list = subparsers.add_parser("backlog-list", help="list backlog entries")
    backlog_list.add_argument("--plan-id", default="", help="filter by plan")
    backlog_list.add_argument("--json", action="store_true", help="machine-readable output")
    backlog_list.set_defaults(func=cmd_backlog_list)

    plan_parser = subparsers.add_parser(
        "backlog-plan",
        help="decompose a plan text into backlog tasks sharing a plan_id",
    )
    plan_parser.add_argument("plan", help="plan text (numbered/bullet lines or paragraphs)")
    plan_parser.add_argument("--plan-id", required=True)
    plan_parser.add_argument("--chain", action="store_true",
                             help="make each task depend on the previous one (sequential plan)")
    plan_parser.add_argument("--dry-run", action="store_true", help="print the tasks without adding")
    plan_parser.add_argument(
        "--harness", default="",
        help="coder harness for every generated task (e.g. pi); empty = node default",
    )
    plan_parser.set_defaults(func=cmd_backlog_plan)

    backlog_reset = subparsers.add_parser("backlog-reset", help="re-plan a backlog entry")
    backlog_reset.add_argument("backlog_id")
    backlog_reset.add_argument(
        "--reset-attempts", action="store_true", help="also zero the attempt counter"
    )

    steer = subparsers.add_parser("steer", help="deterministic steering brief")
    steer.add_argument("--json", action="store_true", help="machine-readable output")
    steer.set_defaults(func=cmd_steer)
    backlog_reset.set_defaults(func=cmd_backlog_reset)

    backlog_del = subparsers.add_parser(
        "backlog-del", help="delete a backlog entry (tombstone)"
    )
    backlog_del.add_argument("backlog_id")
    backlog_del.add_argument(
        "--force", action="store_true", help="also delete claimed entries"
    )
    backlog_del.set_defaults(func=cmd_backlog_del)

    wol = subparsers.add_parser(
        "wol", help="send one Wake-on-LAN magic packet (P4: wake-on-backlog)"
    )
    wol.add_argument("--mac", default="", help="target MAC (default: WOL_MAC setting)")
    wol.set_defaults(func=cmd_wol)

    backlog_run = subparsers.add_parser(
        "backlog-run", help="driver loop: claim -> submit -> watch -> mark"
    )
    backlog_run.add_argument("--once", action="store_true", help="single cycle then exit")
    backlog_run.add_argument("--driver", default="", help="driver/claimant name")
    backlog_run.add_argument("--node", default="", help="orchestrator node to submit to")
    backlog_run.add_argument("--idle-sleep", type=float, default=10.0)
    backlog_run.set_defaults(func=cmd_backlog_run)

    roadmap_sync = subparsers.add_parser(
        "roadmap-sync",
        help="import the roadmap's open rows (\u2610/\U0001f7e1) into the backlog",
    )
    roadmap_sync.add_argument(
        "--file", default="docs/roadmap.md", help="roadmap document (default: docs/roadmap.md)"
    )
    roadmap_sync.add_argument("--plan-id", default="roadmap", help="plan id for new entries")
    roadmap_sync.add_argument("--dry-run", action="store_true", help="print without adding")
    roadmap_sync.set_defaults(func=cmd_roadmap_sync)

    board_feed = subparsers.add_parser(
        "board-feed", help="bridge the roadmap board into the mesh pipeline"
    )
    board_feed.add_argument(
        "--file", default="docs/roadmap.md", help="roadmap document (default: docs/roadmap.md)"
    )
    board_feed.add_argument("--once", action="store_true", help="one tick then exit")
    board_feed.add_argument("--interval", type=float, default=15.0, help="seconds between ticks")
    board_feed.add_argument(
        "--capacity", type=int, default=1, help="how many board tasks may be in flight"
    )
    board_feed.add_argument(
        "--mode",
        choices=("pull", "push"),
        default="pull",
        help="pull: submit claimable so a worker takes it (default); push: plain submit",
    )
    board_feed.add_argument(
        "--max-attempts", type=int, default=3, help="failures before the row is DEFERRED"
    )
    board_feed.add_argument(
        "--mcp", action="store_true", help="go through the board MCP server instead of the module"
    )
    board_feed.add_argument("--dry-run", action="store_true", help="preview, write nothing")
    board_feed.set_defaults(func=cmd_board_feed)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    settings = get_settings()
    try:
        return asyncio.run(args.func(args, settings))
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # noqa: BLE001
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
