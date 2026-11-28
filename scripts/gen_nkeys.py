#!/usr/bin/env python3
"""Generate per-node NKey identities and the NATS server config (H4).

Creates, for every user (orchestrator + one per node):
  secrets/<user>.nk        -- the NKey seed (mode 0600, NEVER committed)
  secrets/<user>.nk.pub    -- the matching public key

and writes secrets/nats.conf: a NATS server config where each user has its
own NKey entry with deny-by-default permissions derived from the subject map
in memnc/schema.py. Token auth (`--auth`) has no equivalent granularity, which
is exactly the point: "who am I" becomes a transport property instead of a
payload claim.

Usage:
    python scripts/gen_nkeys.py --orchestrator alpha --nodes node-b node-c

Regenerating overwrites secrets/ contents; keep existing seeds by passing
--nodes/--orchestrator unchanged (existing seed files are kept unless
--rotate is given).
"""

from __future__ import annotations

import argparse
import os
import stat
from pathlib import Path

import nkeys
from nacl.signing import SigningKey


def _generate_user_nkey(secrets_dir: Path, user: str, rotate: bool) -> tuple[bytes, str]:
    """Create (or reuse) a seed/public pair for one user; return (seed, pub)."""
    seed_path = secrets_dir / f"{user}.nk"
    pub_path = secrets_dir / f"{user}.nk.pub"
    if seed_path.exists() and pub_path.exists() and not rotate:
        seed = seed_path.read_bytes()
        pub = pub_path.read_text().strip()
        print(f"  keeping existing key for {user} ({pub})")
        return seed, pub
    signing_key = SigningKey.generate()
    seed = nkeys.encode_seed(bytes(signing_key), nkeys.PREFIX_BYTE_USER)
    kp = nkeys.from_seed(seed)
    pub = kp.public_key.decode()
    seed_path.write_bytes(seed)
    os.chmod(seed_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    pub_path.write_text(pub + "\n")
    os.chmod(pub_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600
    print(f"  generated key for {user} ({pub})")
    return seed, pub


def _user_block(pub: str, pubs: list[str], subs: list[str], deny: list[str] = ()) -> str:
    """Render one nats.conf user entry with deny-by-default permissions.

    ``deny`` is applied on top of the allow list. NATS evaluates deny first,
    so a subject in ``deny`` is refused even when a wildcard allows it.
    """
    pub_list = "\n".join(f"        {p!r}," for p in pubs)
    sub_list = "\n".join(f"        {s!r}," for s in subs)
    if deny:
        deny_list = "\n".join(f"          {d!r}," for d in deny)
        publish = (
            "        publish: {\n"
            "          allow: [" + pub_list + "\n          ]\n"
            "          deny: [\n" + deny_list + "\n          ]\n"
            "        }\n"
        )
    else:
        publish = "        publish: [" + pub_list + "\n        ]\n"
    return (
        "    {\n"
        f"      nkey: {pub!r}\n"
        "      permissions: {\n"
        + publish
        + "        subscribe: [" + sub_list + "\n        ]\n"
        "      }\n"
        "    },"
    )


_ORCH_PUB = [
    "mesh.>",  # the orchestrator drives the protocol subjects
    "$JS.>",
    "$KV.*.>",  # KV puts publish to $KV.<bucket>.<key>
    "$kv.*.>",
    "_INBOX.>",  # request/reply answers go to the caller's inbox
]

# meshctl / operator tooling: submit tasks, control commands, ledger reads.
_OP_PUB = [
    "mesh.task.submit",
    "mesh.task.submit.>",
    "mesh.control",
    "mesh.ledger",
    "$JS.>",  # KV reads go through the JS API
    "_INBOX.>",
    "$KV.*.>",
        "$kv.*.>",
]
_OP_SUB = [
    "mesh.task.*.events",
    "_INBOX.>",
    "$KV.>",
        "$kv.>",
]
_ORCH_SUB = [
    "mesh.>",
    "mem.>",
    "$KV.>",
        "$kv.>",
    "_INBOX.>",
]


# Node users never write the authorization buckets (grants, revocations) and
# never reshape or delete JetStream streams. Workers do not need either; the
# orchestrator and the operator CLI do. Deny is evaluated before allow, so
# these hold even though the node allow list is wide.
_NODE_DENY = [
    "$KV.mesh_grants.>",
    "$kv.mesh_grants.>",
    "$KV.mesh_revocations.>",
    "$kv.mesh_revocations.>",
    "$JS.API.STREAM.UPDATE.>",
    "$JS.API.STREAM.DELETE.>",
    "$JS.API.STREAM.PURGE.>",
    "$JS.API.STREAM.MSG.DELETE.>",
]


def _node_pubs(node: str) -> list[str]:
    # Worker egress, deny-by-default beyond this. Dynamic ids (task_id,
    # step_id) cannot be baked into a static config, so the worker gets
    # narrowly-wildcarded subjects instead of the blanket `mesh.>` the
    # shared token implied; per-task isolation is a M7/account-level follow-up.
    return [
        f"mesh.node.{node}.>",  # own heartbeat + node telemetry
        f"mesh.node.health.{node}",  # T3: HealthPublisher (SUBJECT_HEALTH)
        "mesh.task.*.events",  # append to task event streams
        # M16: a worker that plans locally fans its sub-steps out through the
        # submit subject. Without this the worker's fanout dies on an ACL
        # violation and the step silently retries forever.
        "mesh.task.submit.>",
        "mesh.agent.*.result",  # role results (role is payload, not transport)
        "mesh.agent.work",  # SUBJECT_AGENT_WORK: adapter work loop egress
        "mesh.bid.*.*",  # SUBJECT_BID = mesh.bid.{task_id}.{step_id}
        # P5.1: the worker dead-letters a command it refused to run. Without
        # this the DLQ publish is denied, the message redelivers to exhaustion
        # and a poisoned task blocks the whole role.
        "mesh.dlq",
        "mesh.ledger",  # M11 claim CAS
        "mesh.registry.register",
        "mesh.registry.withdraw",
        "mesh.model.decision",  # T-pull votes
        "mem.agent.*.work",  # agent inbox replies (agent_id unknown at config time)
        "_INBOX.>",  # request/reply answers go to the caller's inbox
        "$JS.>",  # JetStream API calls
        "$KV.*.>",
        "$kv.*.>",  # KV publishes go to $KV.<bucket>.<key>, not $JS.API
    ]


def _node_subs(node: str) -> list[str]:
    return [
        "mesh.task.>",  # tasks are broadcast/fan-out to all workers
        "mesh.agent.*.cmd",
        "mesh.agent.work",  # SUBJECT_AGENT_WORK: adapter work loop ingress
        "mesh.auction.*.*",
        "mesh.shutdown",  # SUBJECT_SHUTDOWN: workers receive (never publish) a shutdown broadcast
        f"mesh.node.{node}.>",
        "mem.agent.*.work",
        "$KV.>",
        "$kv.>",
        "_INBOX.>",
    ]


def generate_config(
    orchestrator: str, nodes: list[str], secrets_dir: Path, rotate: bool = False
) -> Path:
    """Write nats.conf into secrets_dir; return its path."""
    secrets_dir.mkdir(parents=True, exist_ok=True)
    entries: list[str] = []

    _, orch_pub = _generate_user_nkey(secrets_dir, orchestrator, rotate)
    entries.append(_user_block(orch_pub, _ORCH_PUB, _ORCH_SUB))
    _, op_pub = _generate_user_nkey(secrets_dir, "operator", rotate)
    entries.append(_user_block(op_pub, _OP_PUB, _OP_SUB))
    for node in nodes:
        _, pub = _generate_user_nkey(secrets_dir, node, rotate)
        entries.append(
            _user_block(pub, _node_pubs(node), _node_subs(node), deny=_NODE_DENY)
        )
    # Trim the trailing comma off the last entry.
    entries[-1] = entries[-1].rstrip(",")

    conf = (
        "# GENERATED by scripts/gen_nkeys.py — do not edit by hand.\n"
        "# Per-node NKey users (H4): deny-by-default, subject scopes follow\n"
        "# the subject map in src/memnc/schema.py. Never commit this file.\n"
        "listen: 0.0.0.0:4222\n"
        # 0.0.0.0 on purpose: in docker the host-side port mapping
        # (127.0.0.1:8222:8222) is the loopback restriction; binding the
        # container-internal loopback here would break the mapping.
        "http: 0.0.0.0:8222\n"
        "jetstream: {\n"
        # NOTE: no store_dir here — the container start uses -sd /data;
        # a duplicate store_dir makes nats-server refuse to start.
        "}\n"
        "authorization: {\n"
        "  users: [\n" + "\n".join(entries) + "\n  ]\n"
        "}\n"
    )
    conf_path = secrets_dir / "nats.conf"
    conf_path.write_text(conf)
    os.chmod(conf_path, stat.S_IRUSR | stat.S_IWUSR)  # 0600: holds no secrets
    print(f"wrote {conf_path}")
    return conf_path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--orchestrator", required=True, help="orchestrator user id")
    parser.add_argument("--nodes", nargs="+", required=True, help="node user ids")
    parser.add_argument(
        "--secrets-dir", default="secrets", type=Path, help="output dir (default: secrets/)"
    )
    parser.add_argument(
        "--rotate", action="store_true", help="regenerate even existing keys (invalidates old ones)"
    )
    args = parser.parse_args()
    generate_config(args.orchestrator, args.nodes, args.secrets_dir, args.rotate)


if __name__ == "__main__":
    main()
