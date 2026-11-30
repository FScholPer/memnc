"""NATS transport: JetStream stream, KV snapshots, pulls and dedupe."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time

import nats
from nats.aio.client import Client as NATSClient
from nats.aio.msg import Msg
from nats.js import JetStreamContext
from nats.js.api import (
    AckPolicy,
    ConsumerConfig,
    DeliverPolicy,
    KeyValueConfig,
    RetentionPolicy,
    StreamConfig,
)
from nats.js.errors import (
    InvalidKeyError,
    KeyNotFoundError,
    NoKeysError,
    NotFoundError,
)

from . import acl
from .capacity import Phase, Profile
from .config import Settings
from .observations import OBSERVATIONS_BUCKET, TaskObservation
from .pheromone import PheromoneStore
from .revocation import (
    REVOCATIONS_BUCKET,
    RevocationRecord,
    revocation_key,
)
from .schema import (
    CAPACITY_PREFIX,
    GRANT_BUCKET,
    MODEL_REQUEST_KEY,
    MODEL_REQUESTS_BUCKET,
    REGISTRY_BUCKET,
    ROSTER_BUCKET,
    ROSTER_KEY,
    ROSTER_TTL,
    SUBJECT_DLQ,
    SUBJECT_EVENTS,
    SUBJECT_MODEL_DECISION,
    SUBJECT_RESULT,
    SUBJECT_SHUTDOWN,
    TERMINAL_STATES,
    TRUST_ACCRUE,
    TRUST_BUCKET,
    TRUST_DECAY,
    TRUST_DEFAULT,
    TRUST_MAX,
    TRUST_MIN,
    Background,
    Capability,
    Envelope,
    GrantLevel,
    GrantRecord,
    Kind,
    ModelReputation,
    ModelRequest,
    NodeInfo,
    Role,
    TaskSnapshot,
    TaskState,
    TrustEntry,
    background_key,
    capacity_key,
    new_id,
    now_iso,
    reputation_key,
    satisfies,
)
from .scoring import signed_attribution

# How long a capability record lives without a refresh. Short TTL = presence:
# dead/hung agents fall out of the registry on their own (plan §0.5, D5).
REGISTRY_TTL = 120  # seconds

log = logging.getLogger(__name__)


def _profile_to_json(profile: Profile) -> bytes:
    """Capacity profiles cross the bus as JSON; the dataclass stays bus-free."""
    body = {
        "route": profile.route,
        "phase": profile.phase.value,
        "seen": profile.seen,
        "trials": profile.trials,
        "successes": profile.successes,
        "updated_at": profile.updated_at,
    }
    return json.dumps(body).encode("utf-8")


def _profile_from_json(raw: bytes) -> Profile:
    body = json.loads(raw)
    return Profile(
        route=str(body["route"]),
        phase=Phase(body["phase"]),
        seen=int(body["seen"]),
        trials=float(body["trials"]),
        successes=float(body["successes"]),
        updated_at=float(body["updated_at"]),
    )


class Bus:
    """Thin wrapper so components never touch raw NATS APIs directly."""

    def __init__(self, settings: Settings):
        self.settings = settings
        self.nc: NATSClient | None = None
        self.js: JetStreamContext | None = None
        self.kv = None
        self._registry = None
        self._roster = None
        self._trust = None
        self._grants = None
        self._model_requests = None
        self._observations = None
        self._pheromones = None
        self._revocations = None

    # -- lifecycle ---------------------------------------------------------
    async def connect(self, attempts: int = 20) -> None:
        last_error: Exception | None = None
        for attempt in range(1, attempts + 1):
            try:
                # H4: an NKey seed replaces the shared token entirely —
                # the seed is the node's transport identity, proven by a
                # challenge-response signature handshake at connect time.
                seed_path = self.settings.nats_nkeys_seed
                if seed_path:
                    if not os.path.isfile(seed_path):
                        raise RuntimeError(
                            f"NATS_NKEYS_SEED set to {seed_path!r} but the file "
                            "does not exist — refusing to fall back to the "
                            "shared token (fail closed)."
                        )
                    self.nc = await nats.connect(
                        self.settings.nats_servers,
                        nkeys_seed=seed_path,
                        name=self.settings.nats_name or self.settings.node_name,
                        max_reconnect_attempts=-1,
                        reconnect_time_wait=1,
                    )
                else:
                    self.nc = await nats.connect(
                        self.settings.nats_servers,
                        token=self.settings.nats_token or None,
                        name=self.settings.nats_name or self.settings.node_name,
                        max_reconnect_attempts=-1,
                        reconnect_time_wait=1,
                    )
                break
            except Exception as exc:  # noqa: BLE001 - retry any connect failure
                last_error = exc
                log.warning("nats connect failed (%s/%s): %s", attempt, attempts, exc)
                await asyncio.sleep(min(attempt, 5))
        else:
            raise RuntimeError(f"could not connect to NATS: {last_error}")

        self.js = self.nc.jetstream()
        await self.ensure_stream()
        await self.ensure_kv()
        await self.ensure_registry()
        await self.ensure_trust()
        await self.ensure_grants()
        await self.ensure_observations()
        await self.ensure_pheromones()
        await self.ensure_revocations()
        log.info("connected to NATS at %s", self.settings.nats_url)

    async def close(self) -> None:
        if self.nc is not None and not self.nc.is_closed:
            await self.nc.drain()

    #: Subjects that must be covered by the MESH stream. Kept as a module
    #: constant so ``ensure_stream`` can migrate an existing stream instead of
    #: silently leaving it on an older subject set.
    STREAM_SUBJECTS = (
        "mesh.agent.>",
        "mesh.auction.>",
        "mesh.bid.>",
        "mesh.task.*.events",
        "mesh.task.*.requeue",
        "mesh.dlq",
        "mesh.node.>",
        "mesh.model.>",
    )

    async def ensure_stream(self) -> None:
        assert self.js is not None
        cfg = StreamConfig(
            name=self.settings.stream_name,
            # NOTE: `mesh.task.submit` is intentionally NOT covered here.
            # It is a synchronous request/reply channel; if it were part of
            # the JetStream stream, NATS would answer `nc.request()` with the
            # JS publish-ack ({stream, seq}) instead of the handler's
            # `message.respond()` result. Everything that actually flows to
            # the stream (commands, results, auction/bids, task events, dlq)
            # stays covered.
            subjects=list(self.STREAM_SUBJECTS),
            retention=RetentionPolicy.LIMITS,
            # nats-py 2.x: max_age / duplicate_window are SECONDS;
            # the py lib converts to nanoseconds for the server.
            max_age=7 * 24 * 3600,
            max_msgs=1_000_000,
            duplicate_window=120,
            storage="file",
        )
        try:
            info = await self.js.stream_info(self.settings.stream_name)
        except NotFoundError:
            await self.js.add_stream(cfg)
            log.info("created stream %s", self.settings.stream_name)
            return
        missing = sorted(set(cfg.subjects) - set(info.config.subjects))
        if not missing:
            return
        # A deployment that existed before a subject was introduced (P5.1's
        # requeue) keeps its old stream config otherwise; the publish then
        # fails with NoStreamResponseError and the notification is lost.
        migrated = info.config
        migrated.subjects = sorted(set(migrated.subjects) | set(missing))
        await self.js.update_stream(migrated)
        log.info(
            "migrated stream %s subjects: %s",
            self.settings.stream_name,
            ", ".join(missing),
        )

    async def ensure_kv(self) -> None:
        assert self.js is not None
        try:
            self.kv = await self.js.key_value(self.settings.kv_bucket)
        except NotFoundError:
            self.kv = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas,
                    bucket=self.settings.kv_bucket,
                    history=10,
                )
            )
            log.info("created KV bucket %s", self.settings.kv_bucket)

    # -- M7: capability registry -------------------------------------------
    async def ensure_registry(self) -> None:
        """Ensure the TTL capability-registry KV bucket exists."""
        assert self.js is not None
        try:
            self._registry = await self.js.key_value(REGISTRY_BUCKET)
        except NotFoundError:
            self._registry = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas,
                    bucket=REGISTRY_BUCKET,
                    history=1,
                    # TTL = presence: expired capability records vanish.
                    ttl=REGISTRY_TTL,
                )
            )
            log.info("created registry KV bucket %s (ttl=%ss)", REGISTRY_BUCKET, REGISTRY_TTL)

    async def advertise_capability(self, cap: Capability) -> None:
        """Write (or refresh) one capability record into the registry KV.

        With ``MESH_GATE=1`` the write is authorized against the grant ledger
        (deny-by-default): only ROOT/CHAIN-granted agents pass, AUTO and
        grantless writes raise ``PermissionError``.
        """
        assert self._registry is not None
        # M7 capability gate: a revoked node may not (re)publish capabilities.
        if await self.revocation_of(cap.node) is not None:
            raise PermissionError(f"registry write denied for {cap.agent_id}: node revoked")
        if self.settings.mesh_gate:
            decision = acl.check_registry_write(await self.grant_read(cap.agent_id), cap.agent_id)
            if not decision:
                raise PermissionError(
                    f"registry write denied for {cap.agent_id}: {decision.reason}"
                )
        await self._registry.put(cap.key(), cap.model_dump_json().encode())
        log.debug("advertised capability %s", cap.key())

    async def withdraw_capability(self, agent_id: str, skill: str | None = None) -> None:
        """Delete one capability record (or all skills for an agent)."""
        assert self._registry is not None
        if skill is not None:
            await self._registry.delete(Capability(agent_id=agent_id, skill=skill).key())
            return
        for cap in await self.list_capabilities():
            if cap.agent_id == agent_id:
                try:
                    await self._registry.delete(cap.key())
                except (KeyError, NotFoundError):  # already gone
                    pass

    async def list_capabilities(self) -> list[Capability]:
        """Return all live capability records, sorted by key (agent, skill)."""
        assert self._registry is not None
        out: list[Capability] = []
        try:
            keys = await self._registry.keys()
        except NoKeysError:
            return out
        for key in sorted(keys):
            entry = await self._registry.get(key)
            out.append(Capability.model_validate_json(entry.value))
        return out

    # -- T6: node roster ----------------------------------------------------

    async def ensure_roster(self) -> None:
        """Ensure the TTL node-roster KV bucket exists."""
        if self._roster is not None:
            return
        assert self.js is not None
        try:
            self._roster = await self.js.key_value(ROSTER_BUCKET)
        except NotFoundError:
            self._roster = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas,
                    bucket=ROSTER_BUCKET,
                    history=1,
                    ttl=ROSTER_TTL,
                )
            )
            log.info("created roster KV bucket %s (ttl=%ss)", ROSTER_BUCKET, ROSTER_TTL)

    async def advertise_node(self, info: NodeInfo) -> None:
        """Refresh one node's roster entry (merge with existing roles/models).

        M7 roster gate: a revoked node's heartbeats are refused outright —
        reinstate deletes the tombstone and the next heartbeat rejoins it.
        """
        if await self.revocation_of(info.node_id) is not None:
            log.warning("refusing heartbeat from revoked node %s", info.node_id)
            return
        await self.ensure_roster()
        assert self._roster is not None
        existing = await self.get_node(info.node_id)
        merged = info.merge(existing) if existing else info
        await self._roster.put(merged.key(), merged.model_dump_json().encode())
        log.debug("advertised node %s", info.node_id)

    async def get_node(self, node_id: str) -> NodeInfo | None:
        await self.ensure_roster()
        assert self._roster is not None
        try:
            entry = await self._roster.get(ROSTER_KEY.format(node_id=node_id))
        except (KeyError, NotFoundError):
            return None
        return NodeInfo.model_validate_json(entry.value)

    async def list_nodes(self) -> list[NodeInfo]:
        """Return all live roster entries, sorted by node id."""
        await self.ensure_roster()
        assert self._roster is not None
        out: list[NodeInfo] = []
        try:
            keys = await self._roster.keys()
        except NoKeysError:
            return out
        for key in sorted(keys):
            entry = await self._roster.get(key)
            out.append(NodeInfo.model_validate_json(entry.value))
        return out

    async def set_node_paused(self, node_id: str, paused: bool) -> NodeInfo | None:
        """T4: force the paused flag on a roster entry (bypasses the merge)."""
        await self.ensure_roster()
        assert self._roster is not None
        info = await self.get_node(node_id)
        if info is None:
            return None
        info.paused = paused
        info.updated_at = now_iso()
        await self._roster.put(info.key(), info.model_dump_json().encode())
        return info

    # -- T7.5: model requests (human-gated model provisioning) --------------
    async def ensure_model_requests(self) -> None:
        """Ensure the model-request KV bucket exists (history keeps decisions)."""
        assert self.js is not None
        try:
            self._model_requests = await self.js.key_value(MODEL_REQUESTS_BUCKET)
        except NotFoundError:
            self._model_requests = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas,
                    bucket=MODEL_REQUESTS_BUCKET,
                    history=10,
                )
            )
            log.info("created model-request KV bucket %s", MODEL_REQUESTS_BUCKET)

    async def put_model_request(self, request: ModelRequest) -> None:
        """Create or update one model request record."""
        await self.ensure_model_requests()
        assert self._model_requests is not None
        await self._model_requests.put(request.key(), request.model_dump_json().encode())

    async def get_model_request(self, request_id: str) -> ModelRequest | None:
        await self.ensure_model_requests()
        assert self._model_requests is not None
        try:
            entry = await self._model_requests.get(MODEL_REQUEST_KEY.format(request_id=request_id))
        except (KeyError, NotFoundError):
            return None
        return ModelRequest.model_validate_json(entry.value)

    async def list_model_requests(self) -> list[ModelRequest]:
        """All model requests, newest first."""
        await self.ensure_model_requests()
        assert self._model_requests is not None
        out: list[ModelRequest] = []
        try:
            keys = await self._model_requests.keys()
        except NoKeysError:
            return out
        for key in keys:
            entry = await self._model_requests.get(key)
            out.append(ModelRequest.model_validate_json(entry.value))
        return sorted(out, key=lambda r: r.created_at, reverse=True)

    # -- T7: model reputation ------------------------------------------------
    async def get_reputation(self, model: str) -> ModelReputation:
        """Fetch the reputation entry for a model; defaults if never recorded."""
        assert self.kv is not None
        try:
            entry = await self.kv.get(reputation_key(model))
            return ModelReputation.model_validate_json(entry.value)
        except (KeyError, KeyNotFoundError):
            return ModelReputation(model=model)

    async def record_reputation(self, model: str, approved: bool) -> ModelReputation:
        """Record a critic verdict against the coder model (T7).

        An approval clears the consecutive-rejection streak; a rejection
        increments it. Best effort only.
        """
        rep = await self.get_reputation(model)
        if approved:
            rep.approvals += 1
            rep.consecutive_rejections = 0
        else:
            rep.rejections += 1
            rep.consecutive_rejections += 1
        rep.updated_at = now_iso()
        assert self.kv is not None
        await self.kv.put(reputation_key(model), rep.model_dump_json().encode())
        return rep

    async def record_critic_feedback(
        self,
        coder_model: str,
        critic_model: str,
        *,
        verdict_rejected: bool | None = None,
    ) -> tuple[ModelReputation, ModelReputation]:
        """Record a feedback event that touches *both* the coder and critic (roadmap #3).

        When the critic has rejected a coder output ``k`` times in a row
        (``verdict_rejected=True`` is passed from the k-th rejection), the
        coder gets ``-1`` reputation *and* the critic that issued those
        verdicts also gets ``-1`` (its own outputs are being flagged as
        wrong). A non-rejection clears both streaks.

        Returns the updated (coder_rep, critic_rep) pair. Best effort: a
        missing critic reputation defaults to a fresh entry.
        """
        coder_rep = await self.get_reputation(coder_model)
        critic_rep = await self.get_reputation(critic_model)
        if verdict_rejected:
            coder_rep.rejections += 1
            coder_rep.consecutive_rejections += 1
            critic_rep.rejections += 1                        # critic penalized too
            critic_rep.critic_streak += 1
            critic_rep.unreliable += 1
        else:
            coder_rep.approvals += 1
            coder_rep.consecutive_rejections = 0
            critic_rep.critic_streak = 0
        coder_rep.updated_at = now_iso()
        critic_rep.updated_at = now_iso()
        assert self.kv is not None
        await self.kv.put(reputation_key(coder_model), coder_rep.model_dump_json().encode())
        await self.kv.put(reputation_key(critic_model), critic_rep.model_dump_json().encode())
        return coder_rep, critic_rep

    async def list_reputation(self) -> list[ModelReputation]:
        """All recorded model reputations, alphabetical by model."""
        assert self.kv is not None
        out: list[ModelReputation] = []
        try:
            keys = await self.kv.keys()
        except NoKeysError:
            return out
        for key in keys:
            if str(key).startswith("model_rep."):
                entry = await self.kv.get(key)
                out.append(ModelReputation.model_validate_json(entry.value))
        return sorted(out, key=lambda r: r.model)

    # -- T6.8: capacity profile per route --------------------------------------
    async def get_capacity(self, route: str) -> Profile | None:
        """Fetch the capacity profile for a ``node:model`` route; None if never recorded."""
        assert self.kv is not None
        try:
            entry = await self.kv.get(capacity_key(route))
        except (KeyError, KeyNotFoundError):
            return None
        return _profile_from_json(entry.value)

    async def record_capacity(self, route: str, profile: Profile) -> None:
        """Persist a route's capacity profile (last write wins; best effort)."""
        assert self.kv is not None
        await self.kv.put(capacity_key(route), _profile_to_json(profile))

    async def list_capacity(self) -> list[Profile]:
        """All recorded capacity profiles, alphabetical by route."""
        assert self.kv is not None
        out: list[Profile] = []
        try:
            keys = await self.kv.keys()
        except NoKeysError:
            return out
        for key in keys:
            if str(key).startswith(CAPACITY_PREFIX):
                entry = await self.kv.get(key)
                out.append(_profile_from_json(entry.value))
        return sorted(out, key=lambda p: p.route)

    async def publish_model_decision(self, request: ModelRequest) -> None:
        """Announce an approve/reject decision so nodes can act on it."""
        assert self.nc is not None
        envelope = Envelope(
            task_id=request.task_id or "model",
            trace_id=request.request_id,
            kind=Kind.EVENT,
            payload={"event": "model.decision", "request": request.model_dump()},
        )
        await self.nc.publish(SUBJECT_MODEL_DECISION, envelope.model_dump_json().encode())

    async def publish_shutdown(
        self, *, node: str | None = None, reason: str = "control"
    ) -> None:
        """Broadcast a graceful-stop signal to workers (Q6).

        Published only by the orchestrator after a grant-checked control
        command. Workers subscribe on ``mesh.shutdown`` (never publish) and
        stop their local loops on a matching broadcast. When ``node`` is given
        only that node responds; otherwise every worker shuts down.
        """
        assert self.nc is not None
        envelope = Envelope(
            task_id="shutdown",
            trace_id=new_id(),
            kind=Kind.EVENT,
            node=node,
            payload={"event": "shutdown", "reason": reason},
        )
        await self.nc.publish(SUBJECT_SHUTDOWN, envelope.model_dump_json().encode())

    # -- M9: capability grants (permission chain) --------------------------
    async def ensure_grants(self) -> None:
        """Ensure the grant-ledger KV bucket exists."""
        assert self.js is not None
        try:
            self._grants = await self.js.key_value(GRANT_BUCKET)
        except NotFoundError:
            self._grants = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas, bucket=GRANT_BUCKET, history=10
                )
            )
            log.info("created grant KV bucket %s", GRANT_BUCKET)

    async def issue_grant(
        self,
        agent_id: str,
        level: GrantLevel = GrantLevel.CHAIN,
        granted_by: str = "orchestrator",
        ttl_s: float = 0,
    ) -> GrantRecord:
        """Mint and store a grant for ``agent_id`` (ROOT only does this)."""
        assert self._grants is not None
        grant = GrantRecord(
            agent_id=agent_id,
            level=level,
            granted_by=granted_by,
            expires_at=(time.time() + ttl_s) if ttl_s > 0 else 0,
        )
        await self._grants.put(grant.key(), grant.model_dump_json().encode())
        log.info("issued %s grant to %s (by %s)", level.value, agent_id, granted_by)
        return grant

    async def revoke_grant(self, agent_id: str) -> None:
        assert self._grants is not None
        await self._grants.delete(GrantRecord(agent_id=agent_id).key())

    async def grant_read(self, agent_id: str) -> GrantRecord | None:
        assert self._grants is not None
        try:
            entry = await self._grants.get(GrantRecord(agent_id=agent_id).key())
        except (KeyError, NotFoundError):
            return None
        except InvalidKeyError:
            # agent ids containing KV-illegal characters simply hold no grant
            return None
        return GrantRecord.model_validate_json(entry.value)

    async def list_grants(self) -> list[GrantRecord]:
        assert self._grants is not None
        out: list[GrantRecord] = []
        try:
            keys = await self._grants.keys()
        except NoKeysError:
            return out
        for key in sorted(keys):
            entry = await self._grants.get(key)
            out.append(GrantRecord.model_validate_json(entry.value))
        return out

    # -- M7: revocation tombstones -------------------------------------------

    async def ensure_revocations(self) -> None:
        """Ensure the revocation-tombstone KV bucket exists."""
        if self._revocations is not None:
            return
        assert self.js is not None
        try:
            self._revocations = await self.js.key_value(REVOCATIONS_BUCKET)
        except NotFoundError:
            self._revocations = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas,
                    bucket=REVOCATIONS_BUCKET,
                    history=10,
                )
            )
            log.info("created revocation KV bucket %s", REVOCATIONS_BUCKET)

    async def revoke_node(self, node_id: str, reason: str = "", by: str = "") -> RevocationRecord:
        """Cut a node: tombstone + capability withdrawal + roster removal.

        In-flight tasks are untouched (revocation gates future claims only).
        """
        await self.ensure_revocations()
        assert self._revocations is not None
        record = RevocationRecord(node_id=node_id, reason=reason, by=by, revoked_at=time.time())
        await self._revocations.put(record.key(), record.model_dump_json().encode())
        # Cut the node out of every surface a claim could consult: capability
        # records (TTL would take hours to age out) and the roster entry.
        withdrawn = [cap.agent_id for cap in await self.list_capabilities() if cap.node == node_id]
        for agent_id in sorted(set(withdrawn)):
            await self.withdraw_capability(agent_id)
        await self.ensure_roster()
        assert self._roster is not None
        try:
            await self._roster.delete(f"roster.{node_id}")
        except (KeyError, NotFoundError):
            pass
        log.warning("node %s revoked (by %s): %s", node_id, by, reason)
        return record

    async def reinstate_node(self, node_id: str) -> bool:
        """Remove a tombstone; the node rejoins on its next heartbeat."""
        await self.ensure_revocations()
        assert self._revocations is not None
        if await self.revocation_of(node_id) is None:
            return False
        await self._revocations.delete(revocation_key(node_id))
        log.info("node %s reinstated", node_id)
        return True

    async def revocation_of(self, node_id: str) -> RevocationRecord | None:
        if self._revocations is None:
            # No bucket handle (not connected / fake bus): nothing is revoked.
            return None
        try:
            entry = await self._revocations.get(revocation_key(node_id))
        except (KeyError, NotFoundError):
            return None
        return RevocationRecord.model_validate_json(entry.value)

    async def list_revocations(self) -> list[RevocationRecord]:
        await self.ensure_revocations()
        assert self._revocations is not None
        out: list[RevocationRecord] = []
        try:
            keys = await self._revocations.keys()
        except NoKeysError:
            return out
        for key in sorted(keys):
            entry = await self._revocations.get(key)
            out.append(RevocationRecord.model_validate_json(entry.value))
        return out

    # -- 14.15.10 pheromone routing deposits (ACO strategy scores) -----------

    async def ensure_pheromones(self) -> None:
        """Ensure the pheromone KV bucket exists and seed it once."""
        assert self.js is not None
        if self._pheromones is not None:
            return
        store = PheromoneStore(self.js)
        try:
            await store.ensure()
            self._pheromones = store
            await store.seed()
        except Exception:  # noqa: BLE001 - side channel: never break connect
            log.warning("pheromone bucket unavailable, deposits disabled")

    async def deposit_pheromone(
        self, task_type: str, edge: str, outcome: str, tokens: int = 0
    ) -> None:
        """Fold one run outcome into the (task_type, edge) pheromone cell."""
        if self._pheromones is None:
            return
        await self._pheromones.deposit(task_type, edge, outcome, tokens)

    async def pheromone_entries(self) -> dict:
        """Full pheromone field keyed by (task_type, edge) KV keys."""
        if self._pheromones is None:
            await self.ensure_pheromones()
        if self._pheromones is None:
            return {}
        return await self._pheromones.entries()

    async def decay_pheromones(self, rho: float) -> int:
        """Evaporate the pheromone field; returns cells rewritten (0 if off)."""
        if self._pheromones is None:
            await self.ensure_pheromones()
        if self._pheromones is None:
            return 0
        return await self._pheromones.decay(rho)


# -- 14.13 step 1: observation deposits (experience graph) --------------

    async def ensure_observations(self) -> None:
        """Ensure the observation KV bucket exists (history keeps corrections)."""
        assert self.js is not None
        if self._observations is not None:
            return
        try:
            self._observations = await self.js.key_value(OBSERVATIONS_BUCKET)
        except NotFoundError:
            self._observations = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas, bucket=OBSERVATIONS_BUCKET, history=10
                )
            )
            log.info("created observation KV bucket %s", OBSERVATIONS_BUCKET)

    async def deposit_observation(self, observation: TaskObservation) -> None:
        """Write one finished-task observation into the experience graph."""
        await self.ensure_observations()
        assert self._observations is not None
        await self._observations.put(observation.kv_id(), observation.model_dump_json().encode())
        log.debug("deposited observation %s", observation.kv_id())

    async def list_observations(self) -> list[TaskObservation]:
        """All deposited observations, sorted by task id."""
        await self.ensure_observations()
        assert self._observations is not None
        out: list[TaskObservation] = []
        try:
            keys = await self._observations.keys()
        except NoKeysError:
            return out
        for key in sorted(keys):
            entry = await self._observations.get(key)
            out.append(TaskObservation.model_validate_json(entry.value))
        return out

    # -- M8: trust ledger --------------------------------------------------
    async def ensure_trust(self) -> None:
        """Ensure the trust-ledger KV bucket exists."""
        assert self.js is not None
        try:
            self._trust = await self.js.key_value(TRUST_BUCKET)
        except NotFoundError:
            self._trust = await self.js.create_key_value(
                KeyValueConfig(
                    replicas=self.settings.nats_kv_replicas, bucket=TRUST_BUCKET, history=1
                )
            )
            log.info("created trust KV bucket %s", TRUST_BUCKET)

    @staticmethod
    def _trust_key(subject: str) -> str:
        """NATS KV keys reject ':' — sanitize worker identities."""
        return f"trust.{subject.replace(':', '.')}"

    async def trust_entry(self, subject: str) -> TrustEntry | None:
        """Return the current trust entry for an agent, or None if absent."""
        assert self._trust is not None
        try:
            entry = await self._trust.get(self._trust_key(subject))
        except (KeyError, NotFoundError):
            return None
        return TrustEntry.model_validate_json(entry.value)

    async def trust_credit(
        self, subject: str, rating: str, attribution: list[str] | None = None
    ) -> TrustEntry:
        """Accrue TRUST_ACCRUE credit to an agent, clamped to [MIN, MAX]."""
        assert self._trust is not None
        current = await self.trust_entry(subject)
        credit = (current.credit if current else TRUST_DEFAULT) + TRUST_ACCRUE
        credit = max(TRUST_MIN, min(TRUST_MAX, credit))
        entry = TrustEntry(
            subject=subject,
            rating=rating,
            credit=credit,
            attribution=list(attribution or []),
        )
        await self._trust.put(self._trust_key(subject), entry.model_dump_json().encode())
        return entry

    async def trust_decay(self, subject: str) -> TrustEntry:
        """Multiply an agent's credit by TRUST_DECAY, clamped to [MIN, MAX]."""
        assert self._trust is not None
        current = await self.trust_entry(subject)
        credit = (current.credit if current else TRUST_DEFAULT) * TRUST_DECAY
        credit = max(TRUST_MIN, min(TRUST_MAX, credit))
        entry = TrustEntry(
            subject=subject,
            rating=current.rating if current else "decay",
            credit=credit,
            attribution=list(current.attribution if current else []),
        )
        await self._trust.put(self._trust_key(subject), entry.model_dump_json().encode())
        return entry

    async def list_trust(self) -> list[TrustEntry]:
        """Return all trust entries, sorted by subject."""
        assert self._trust is not None
        out: list[TrustEntry] = []
        try:
            keys = await self._trust.keys()
        except NoKeysError:
            return out
        for key in sorted(keys):
            if not key.startswith("trust."):
                continue
            entry = await self._trust.get(key)
            out.append(TrustEntry.model_validate_json(entry.value))
        return out

    # -- M10: queryable mesh ledger (hive tracker) -------------------------
    async def read_ledger(self) -> dict:
        """Consolidated mesh state: registry + grants + trust + task states.

        The "weak pheromone field" (plan §0.5, D5): any coordinating agent can
        read this instead of exchanging ad-hoc state messages. Task entries are
        kept light (no plan/code/critique payloads).
        """
        tasks = []
        for snapshot in await self.list_tasks():
            tasks.append(
                {
                    "task_id": snapshot.task_id,
                    "state": snapshot.state.value,
                    "fanout": snapshot.fanout,
                    "parent_task_id": snapshot.parent_task_id,
                    "subtasks": snapshot.subtasks,
                    "task": snapshot.task[:200],
                    "created_at": snapshot.created_at,
                    "updated_at": snapshot.updated_at,
                    "error": snapshot.error,
                }
            )
        return {
            "node": self.settings.node_name,
            "registry": [cap.model_dump() for cap in await self.list_capabilities()],
            "grants": [grant.model_dump() for grant in await self.list_grants()],
            "trust": [entry.model_dump() for entry in await self.list_trust()],
            "tasks": sorted(tasks, key=lambda t: t["created_at"]),
        }

    # -- publish -----------------------------------------------------------
    async def publish_envelope(self, subject: str, envelope: Envelope) -> None:
        assert self.js is not None
        await self.js.publish(
            subject,
            envelope.model_dump_json().encode(),
            headers={"Nats-Msg-Id": envelope.id},
        )

    async def emit_event(self, snapshot: TaskSnapshot, event: str, detail: str = "") -> None:
        envelope = Envelope(
            task_id=snapshot.task_id,
            trace_id=snapshot.trace_id,
            kind="event",
            node=self.settings.node_name,
            state=snapshot.state,
            attempt=snapshot.attempt,
            payload={
                "event": event,
                "detail": detail,
                "state": snapshot.state.value,
                "revisions": snapshot.revisions,
            },
        )
        await self.publish_envelope(SUBJECT_EVENTS.format(task_id=snapshot.task_id), envelope)

    async def dead_letter(self, envelope: Envelope, reason: str) -> None:
        envelope.payload = {**envelope.payload, "dlq_reason": reason}
        await self.publish_envelope(SUBJECT_DLQ, envelope)

    # -- snapshots ---------------------------------------------------------
    async def get_snapshot(self, task_id: str) -> TaskSnapshot | None:
        assert self.kv is not None
        try:
            entry = await self.kv.get(f"task.{task_id}")
        except (KeyError, NotFoundError):
            return None
        return TaskSnapshot.model_validate_json(entry.value)

    async def put_snapshot(self, snapshot: TaskSnapshot) -> None:
        assert self.kv is not None
        await self.kv.put(f"task.{snapshot.task_id}", snapshot.model_dump_json().encode())

    # -- persistent background (docs/roadmap.md) ---------------
    async def save_background(self, task_id: str, background: Background) -> None:
        """Persist the task's shared Background as a workflow_state companion
        key. Snapshots stay backward-compatible; the background is the durable
        read-only context every subsequent hop consumes."""
        assert self.kv is not None
        await self.kv.put(background_key(task_id), background.model_dump_json().encode())

    async def get_background(self, task_id: str) -> Background | None:
        assert self.kv is not None
        try:
            entry = await self.kv.get(background_key(task_id))
        except (KeyError, NotFoundError):
            return None
        return Background.model_validate_json(entry.value)

    async def try_claim(
        self, task_id: str, worker_id: str, role: str | None = None
    ) -> TaskSnapshot | None:
        """M11: CAS-claim a claimable RECEIVED task. Conflict => None.

        Reads the raw KV entry (revision included), mutates only if the task
        is still unclaimed, then PUTs with last=revision. Two agents racing
        on the same task: exactly one update wins, the loser gets None.
        """
        assert self.kv is not None
        try:
            entry = await self.kv.get(f"task.{task_id}")
        except (KeyError, NotFoundError):
            return None
        snapshot = TaskSnapshot.model_validate_json(entry.value)
        # M14: an intermediate state may be claimable ONLY as a worker-driven
        # role handoff (next_role set); legacy tasks must be in RECEIVED.
        if (
            snapshot.state in TERMINAL_STATES
            or not snapshot.claimable
            or snapshot.claimed_by
            or (snapshot.state is not TaskState.RECEIVED and not snapshot.next_role)
        ):
            return None
        # M7: revocation gate — a claim from a revoked node is denied outright
        # (fail-closed, before any CAS write). In-flight tasks are untouched.
        node_id, _sep, _role = worker_id.partition(":")
        if node_id and await self.revocation_of(node_id) is not None:
            log.warning("claim %s denied: node %s revoked", task_id, node_id)
            return None
        # M14: worker-driven pipeline — only the next scheduled role may claim.
        if role is not None and snapshot.next_role and snapshot.next_role != role:
            return None
        # T6: resource-aware claim — a task with needs is only claimable by a
        # node whose live roster entry satisfies them (fail-closed).
        # VRAM/model constraints apply to the executing (coder) claim only;
        # infrastructure roles (planner/critic) run fixed per-node models.
        # The roles constraint applies to every claim.
        if snapshot.needs is not None:
            node_id, role_name = worker_id.split(":", 1)
            node = await self.get_node(node_id)
            if not satisfies(snapshot.needs, node, role_name):
                return None
        snapshot.claimed_by = worker_id
        snapshot.claimed_at_epoch = time.time()
        try:
            await self.kv.update(
                f"task.{task_id}",
                snapshot.model_dump_json().encode(),
                last=entry.revision,
            )
        except Exception:  # noqa: BLE001 - CAS conflict: someone else was faster
            return None
        # M8: submitter-signed attribution into the trust ledger — written at
        # the moment the CAS claim wins, because the orchestrator referee loop
        # ticks every 5s and loses the race against a fast worker otherwise.
        # Only ids that hold a grant earn trust on claim. A self-asserted name
        # would otherwise build trust by choosing a name.
        try:
            await self.ensure_trust()
            await self.ensure_grants()
            if await self.grant_read(worker_id) is not None:
                await self.trust_credit(
                    worker_id,
                    "claim",
                    attribution=[signed_attribution(snapshot)],
                )
        except Exception:  # noqa: BLE001 - the ledger is best-effort
            pass
        return snapshot

    async def release_claim(
        self, task_id: str, reason: str, role: Role | None = None
    ) -> TaskSnapshot | None:
        """P5.1: release a dead claim and make the task claimable again.

        CAS on the KV revision: if the snapshot changed under us (a live
        worker advanced it, or another reaper won) the update is rejected and
        None is returned instead of clobbering fresh state.

        The task goes back to the state the reaped role was serving, with
        ``next_role`` set so the claim gate accepts it. ``reaps`` counts the
        release; ``attempt`` is untouched (an infra death is not a model
        failure and must not consume the weak->strong budget).
        """
        assert self.kv is not None
        from .fsm import ROLE_STATE, role_for_state

        for _attempt in range(3):
            try:
                entry = await self.kv.get(f"task.{task_id}")
            except (KeyError, NotFoundError):
                return None
            snapshot = TaskSnapshot.model_validate_json(entry.value)
            if not snapshot.claimed_by or snapshot.state in TERMINAL_STATES:
                return None
            # The claim may have been released and re-taken between our read
            # of the task list and this CAS (the loop stops on revision swap).
            target = role or role_for_state(snapshot.state)
            if target is None and snapshot.claimed_by:
                _node, _sep, role_name = snapshot.claimed_by.partition(":")
                target = Role(role_name) if role_name in Role._value2member_map_ else None
            snapshot.claimed_by = ""
            snapshot.claimed_at_epoch = 0.0
            snapshot.reaps += 1
            if target is not None:
                snapshot.state = ROLE_STATE[target]
                snapshot.next_role = target.value
                snapshot.claimable = True
            else:
                snapshot.claimable = True
            snapshot.record("claim.reaped", reason)
            try:
                await self.kv.update(
                    f"task.{task_id}",
                    snapshot.model_dump_json().encode(),
                    last=entry.revision,
                )
            except Exception:  # noqa: BLE001 - CAS conflict, re-read and retry
                continue
            return snapshot
        log.warning("release_claim gave up after CAS contention", extra={"task_id": task_id})
        return None

    async def list_tasks(self) -> list[TaskSnapshot]:
        assert self.kv is not None
        try:
            keys = await self.kv.keys()
        except nats.js.errors.NoKeysError:
            keys = []
        snapshots = []
        for key in keys:
            if not key.startswith("task."):
                continue
            snapshot = await self.get_snapshot(key.removeprefix("task."))
            if snapshot is not None:
                snapshots.append(snapshot)
        return snapshots

    # -- consumers ---------------------------------------------------------
    async def pull_commands(
        self, role: Role, ack_wait_s: float | None = None, max_deliver: int = 3
    ):
        assert self.js is not None
        durable = f"worker-{role.value}"
        return await self._pull(
            SUBJECT_CMD_FOR(role),
            durable,
            ack_wait_s=ack_wait_s or self.settings.timeout_for(role) * 1.5,
            max_deliver=max_deliver,
        )

    async def pull_results(self, durable: str = "orchestrator-results"):
        assert self.js is not None
        return await self._pull(
            SUBJECT_RESULT.format(role="*"),
            durable,
            ack_wait_s=60,
            max_deliver=5,
        )

    async def pull_model_decisions(self, durable: str = "worker-model-decisions"):
        """T7.5: subscribe to approve/reject decisions for model requests."""
        assert self.js is not None
        return await self._pull(
            SUBJECT_MODEL_DECISION,
            durable,
            ack_wait_s=60,
            max_deliver=3,
        )

    async def _pull(
        self,
        subject: str,
        durable: str,
        *,
        ack_wait_s: float,
        max_deliver: int,
    ):
        assert self.js is not None
        config = ConsumerConfig(
            ack_policy=AckPolicy.EXPLICIT,
            ack_wait=ack_wait_s,
            max_deliver=max_deliver,
            deliver_policy=DeliverPolicy.ALL,
        )
        try:
            return await self.js.pull_subscribe(
                subject,
                durable=durable,
                stream=self.settings.stream_name,
                config=config,
            )
        except Exception as exc:  # noqa: BLE001 - existing consumer config mismatch
            log.debug("consumer %s already exists (%s); reusing", durable, exc)
            return await self.js.pull_subscribe(
                subject, durable=durable, stream=self.settings.stream_name
            )

    async def fetch(self, subscription, batch: int = 1, timeout_s: float = 5.0) -> list[Msg]:
        try:
            return await subscription.fetch(batch, timeout=timeout_s)
        except Exception as exc:  # noqa: BLE001 - nats TimeoutError or fetch timeout
            if type(exc).__name__ in {"TimeoutError", "FetchTimeoutError"}:
                return []
            raise


def SUBJECT_CMD_FOR(role: Role) -> str:
    from .schema import SUBJECT_CMD

    return SUBJECT_CMD.format(role=role.value)


async def emit_debate(bus: Bus, snapshot: TaskSnapshot, role: Role) -> None:
    """T5: stream the coder/critic negotiation as readable events.

    Emits `debate.code` (coder summary + files) or `debate.critique`
    (verdict + summary + top issues) and records them into the snapshot
    history so `/trace` or `meshctl trace` can replay the debate later.
    """
    name = ""
    detail = ""
    if role is Role.CODER and snapshot.code is not None:
        name = "debate.code"
        files = ", ".join(f.path for f in snapshot.code.files) or "no files"
        detail = f"{snapshot.code.summary}\nfiles: {files}".strip()[:400]
    elif role is Role.CRITIC and snapshot.critique is not None:
        c = snapshot.critique
        name = "debate.critique"
        verdict = "APPROVED" if c.approved else "REJECTED"
        issues = "; ".join(
            f"[{i.severity}] {i.file or '?'}:{i.line or '?'} {i.issue}" for i in c.issues[:3]
        )
        detail = f"{verdict} - {c.summary}"
        if issues:
            detail += f" - {issues}"
        detail = detail.strip()[:500]
    if not name:
        return
    snapshot.record(name, detail)
    await bus.emit_event(snapshot, name, detail)
