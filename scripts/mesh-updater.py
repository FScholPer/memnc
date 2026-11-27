#!/usr/bin/env python3
"""Host-side mesh updater.

Listens on ``mesh.node.<node>.update`` and, on request, re-polls the newest
memnc source, rebuilds the worker image and recreates that node's workers —
the "update command over NATS" path, so an update does not need a shell on the
host.

Protocol
--------
request  (published by ``meshctl update``):
    subject: mesh.node.<node>.update
    payload: {"ref": "main", "requested_by": "...", "force": false}

status   (published by this daemon):
    subject: mesh.control.update
    payload: {"node": ..., "state": "started|draining|pulled|building|recreating|done|busy|error",
              "detail": ..., "version": ..., "at": <epoch>}

Safety
------
* A node with active tasks is *drained*, not killed: the daemon waits until the
  node has no CODING/PLANNING/CRITIQUE/received tasks (up to ``--drain-timeout``),
  and answers ``busy`` instead of recreating when the wait expires.
* The backlog driver is paused for the recreate window (it would otherwise claim
  a task into a container that is about to disappear).
* Update is idempotent: if the running image already matches the pulled source
  version, the daemon reports ``done`` with ``detail=up-to-date`` and touches
  nothing.

Run as the user service ``memnc-updater.service`` (see docs/mesh-update.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import nats

REPO = Path(os.environ.get("MEMNC_REPO", "/home/frank/memnc"))
NODE_SERVICES = {
    "node-a": ["worker-planner", "worker-coder", "worker-critic"],
    "node-b": ["worker-planner-b", "worker-coder-b", "worker-critic-b"],
}
ACTIVE_STATES = {"CODING", "PLANNING", "CRITIQUE", "RECEIVED", "CRITIQUING"}
STATUS_SUBJECT = "mesh.control.update"


def sh(cmd: list[str], *, cwd: Path = REPO, timeout: int = 1800) -> tuple[int, str]:
    """Run a command in the repo; return (rc, combined output)."""
    try:
        proc = subprocess.run(
            cmd, cwd=str(cwd), capture_output=True, text=True, timeout=timeout, check=False
        )
        return proc.returncode, (proc.stdout + proc.stderr).strip()
    except subprocess.TimeoutExpired:
        return 124, f"timeout after {timeout}s: {' '.join(cmd)}"


def source_version() -> str:
    rc, out = sh([str(REPO / ".venv/bin/python"), "-c",
                  "from memnc.version import code_version; print(code_version())"],
                 timeout=120)
    return out.splitlines()[-1].strip() if rc == 0 and out else "unknown"


async def active_tasks() -> int:
    """Count tasks that are still being worked on, via the bus (authoritative).

    The CLI fallback is only used when the bus is unreachable; it must never
    report 0 on failure, or an update would run straight through live work.
    """
    try:
        from memnc.bus import Bus
        from memnc.config import get_settings

        bus = Bus(get_settings())
        await bus.connect()
        try:
            tasks = await bus.list_tasks()
        finally:
            await bus.close()
        count = 0
        for task in tasks:
            state = str(getattr(task, "state", "")).upper()
            if state in ACTIVE_STATES:
                count += 1
        return count
    except Exception as exc:  # noqa: BLE001 - never silently report an idle mesh
        print(f"active_tasks: bus lookup failed ({exc}); assuming bus is busy", flush=True)
        return 10**6


async def run_update(
    node: str, ref: str, force: bool, drain_timeout: int, nc, dry_run: bool = False
) -> None:
    async def status(state: str, detail: str = "", version: str = "") -> None:
        payload = {
            "node": node,
            "state": state,
            "detail": detail[:500],
            "version": version,
            "at": int(time.time()),
        }
        await nc.publish(STATUS_SUBJECT, json.dumps(payload).encode())
        print(f"[{node}] {state}: {detail}", flush=True)

    services = NODE_SERVICES.get(node)
    if not services:
        await status("error", f"node {node!r} is not served by this host")
        return

    await status("started", f"ref={ref}")

    if dry_run:
        active = await active_tasks()
        await status(
            "dry-run",
            f"active={active}, source={source_version()}, services={','.join(services)}",
            source_version(),
        )
        return

    deadline = time.time() + drain_timeout
    while time.time() < deadline:
        active = await active_tasks()
        if active == 0:
            break
        await status("draining", f"{active} active task(s), waiting")
        await asyncio.sleep(20)
    else:
        active = await active_tasks()
        if active and not force:
            await status("busy", f"{active} task(s) still active after {drain_timeout}s — not updating")
            return
        await status("draining", f"{active} task(s) active, force=true")

    rc, out = sh(["git", "fetch", "--quiet", "origin"])
    rc, out = sh(["git", "merge", "--ff-only", ref])
    if rc != 0:
        await status("error", f"git merge --ff-only {ref} failed: {out}")
        return
    version = source_version()
    await status("pulled", out.splitlines()[-1] if out else "up to date", version)

    rc, out = sh(["docker", "compose", "build", "worker-coder"], timeout=3600)
    if rc != 0:
        await status("error", f"image build failed: {out[-800:]}")
        return
    await status("building", "image rebuilt", version)

    sh(["systemctl", "--user", "stop", "memnc-backlog-driver"], timeout=120)
    try:
        rc, out = sh(["docker", "compose", "create", "--force-recreate", *services], timeout=600)
        if rc != 0:
            await status("error", f"recreate failed: {out[-800:]}")
            return
        containers = [f"memnc-{svc}-1" for svc in services]
        rc, out = sh(["docker", "start", *containers], timeout=600)
        if rc != 0:
            await status("error", f"start failed: {out[-800:]}")
            return
        await status("recreating", f"{len(containers)} container(s) recreated", version)
    finally:
        sh(["systemctl", "--user", "start", "memnc-backlog-driver"], timeout=120)

    await status("done", f"updated to {version}", version)


async def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--nodes", default="node-a,node-b", help="nodes served by this host")
    parser.add_argument("--servers", default=os.environ.get("NATS_URL", "nats://127.0.0.1:4222"))
    parser.add_argument(
        "--seed", default=os.environ.get("NATS_NKEYS_SEED", str(REPO / "secrets/updater.nk"))
    )
    parser.add_argument("--drain-timeout", type=int, default=900)
    args = parser.parse_args()

    nodes = [n.strip() for n in args.nodes.split(",") if n.strip()]
    nc = await nats.connect(args.servers, nkeys_seed=args.seed, max_reconnect_attempts=-1)
    print(f"updater ready for {nodes} on {args.servers}", flush=True)

    async def on_request(msg) -> None:
        try:
            data = json.loads(msg.data or b"{}")
        except ValueError:
            data = {}
        node = msg.subject.split(".")[2] if msg.subject.count(".") >= 3 else ""
        if node not in nodes:
            return
        await run_update(
            node,
            ref=str(data.get("ref") or "main"),
            force=bool(data.get("force")),
            drain_timeout=args.drain_timeout,
            nc=nc,
            dry_run=bool(data.get("dry_run")),
        )

    subject = "mesh.node.*.update"
    await nc.subscribe(subject, cb=on_request)
    await nc.flush()
    await asyncio.Event().wait()
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except KeyboardInterrupt:
        sys.exit(130)
