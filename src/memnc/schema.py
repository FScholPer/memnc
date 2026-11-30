"""Wire protocol models shared by every mesh component."""

from __future__ import annotations

import fnmatch
import re
import time
import uuid
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator


def new_id() -> str:
    """Sortable-enough unique id (time prefix + random suffix)."""
    return f"{int(time.time() * 1000):x}{uuid.uuid4().hex[:12]}"


def now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Role(StrEnum):
    PLANNER = "planner"
    CODER = "coder"
    CRITIC = "critic"


class Kind(StrEnum):
    COMMAND = "command"
    RESULT = "result"
    EVENT = "event"
    HEARTBEAT = "heartbeat"
    HEALTH = "health"


class TaskState(StrEnum):
    RECEIVED = "RECEIVED"
    PLANNING = "PLANNING"
    CODING = "CODING"
    CRITIQUE = "CRITIQUE"
    REVISE = "REVISE"
    # An agent asked a clarifying question back (the mesh "asks" instead of
    # guessing). Parked until a human answers via meshctl answer / Telegram.
    WAIT_INPUT = "WAIT_INPUT"
    DONE = "DONE"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


TERMINAL_STATES = {TaskState.DONE, TaskState.FAILED, TaskState.CANCELLED}

SUBJECT_SUBMIT = "mesh.task.submit"
# M15: owner-routed submissions — each orchestrator only handles submissions
# addressed to its own node, so two symmetric orchestrators never double-handle.
SUBJECT_SUBMIT_NODE = "mesh.task.submit.{node}"
SUBJECT_EVENTS = "mesh.task.{task_id}.events"
# P5.1: a reaped claim announces itself on its own subject so any worker (and
# the ledger tail) sees the requeue without replaying the event stream.
SUBJECT_REQUEUE = "mesh.task.{task_id}.requeue"
SUBJECT_CMD = "mesh.agent.{role}.cmd"
SUBJECT_RESULT = "mesh.agent.{role}.result"
SUBJECT_ASSIGN = "mesh.agent.{worker}.cmd"
SUBJECT_AUCTION = "mesh.auction.{task_id}.{step_id}"
SUBJECT_BID = "mesh.bid.{task_id}.{step_id}"
SUBJECT_HEARTBEAT = "mesh.node.{node}.heartbeat"
SUBJECT_DLQ = "mesh.dlq"
# T3: per-node health announce; twin aggregates these into MODEL_MATRIX.
SUBJECT_HEALTH = "mesh.node.health.{node}"
SUBJECT_HEALTH_ALL = "mesh.node.health.*"
# T5: planner asks for a node for one model (core request/reply).
SUBJECT_ALLOC = "mesh.alloc.request"
# --- M10: queryable mesh ledger (hive tracker, plan §0.5 D5) ---
# Core-NATS request/reply, intentionally NOT covered by the JetStream stream
# (same reason as mesh.task.submit: a stream-covered request would be answered
# with the JS PubAck instead of the handler's reply). Any granted agent can
# request the consolidated ledger here; meshctl falls back to direct KV reads
# when no orchestrator is answering.
SUBJECT_LEDGER = "mesh.ledger"

# --- M7: heterogeneous capability registry ---
# External agents (Hermes/pi/Claude Code) advertise what they can do into a
# TTL KV bucket so the mesh can route by capability instead of fixed role.
SUBJECT_CAP_REGISTER = "mesh.registry.register"
SUBJECT_CAP_WITHDRAW = "mesh.registry.withdraw"
SUBJECT_AGENT_WORK = "mesh.agent.work"
# Registry KV bucket lives next to the workflow_state bucket (see bus.py).
REGISTRY_BUCKET = "registry"

# T6: node roster — one live NodeInfo per node in a TTL KV bucket. TTL gives
# presence: a node that stops heartbeating falls out of the roster on its own.
ROSTER_BUCKET = "roster"
ROSTER_KEY = "roster.{node_id}"
ROSTER_TTL = 60  # seconds; worker heartbeats refresh every ~20s

# --- T7.5: model demand planning (plan §14.7) -------------------------------
# When a task's needs.model is loaded nowhere but present on a node's local
# disk (Ollama blob store), the orchestrator raises a ModelRequest. A human
# approves it (meshctl approve, later the Telegram gate) and the owning node
# loads the model from disk — no network download. If no node has it on disk
# either, the request falls back to a "pull" proposal (T7 path).
SUBJECT_MODEL_DECISION = "mesh.model.decision"
SUBJECT_MODEL_INTENT = "mesh.model.intent"  # plain NATS core: mesh states demand, node executes
MODEL_REQUESTS_BUCKET = "model_requests"
MODEL_REQUEST_KEY = "mreq.{request_id}"

# T7: per-model reputation from critic verdicts (hard numbers only).
REPUTATION_KEY = "model_rep.{model}"
# T6.8: capacity profile per node:model route (plan §6.5).
CAPACITY_PREFIX = "capacity."


def background_key(task_id: str) -> str:
    """workflow_state companion key for a task's persistent Background
    (docs/roadmap.md)."""
    return f"background.{task_id}"


def reputation_key(model: str) -> str:
    """KV-safe reputation key (KV charset forbids ':' — ollama tags use it)."""
    return REPUTATION_KEY.format(model=model.replace(":", "_"))


def capacity_key(route: str) -> str:
    """KV-safe capacity key for a ``node:model`` route.

    NATS KV keys allow only letters, digits and ``_-=.``; every other
    character (the ``:`` of a route, ollama ``/`` paths) becomes ``_``. Two
    routes that differ only in those characters share a key.
    """
    return CAPACITY_PREFIX + re.sub(r"[^A-Za-z0-9_=.-]", "_", route)


# T2: human intervention over an approved channel (Telegram observer). The
# orchestrator is the only subscriber; every command carries the acting
# agent_id and is granted-checked (deny-by-default, acl.check_registry_write)
# before it touches the mesh. Response is request-reply JSON.
SUBJECT_CONTROL = "mesh.control"

# Q6: graceful worker shutdown. Published only by the orchestrator after a
# grant-checked control command; workers subscribe (never publish) and stop
# their local loops on a matching broadcast.
SUBJECT_SHUTDOWN = "mesh.shutdown"


class ControlCommand(BaseModel):
    """T2: one human intervention command, issued via an approved channel."""

    action: Literal[
        "submit",
        "cancel",
        "retry",
        "stop_worker",
        "decide",
        "answer",
        "pause_node",
        "resume_node",
        "shutdown",
    ]
    agent_id: str  # who acts — grant-checked against the M9 registry
    task: str = ""  # submit only
    task_id: str = ""  # cancel / retry / decide / answer only
    node: str = ""  # stop_worker / pause_node / resume_node only
    approved: bool | None = None  # decide only
    text: str = ""  # answer only: the human's reply to the agent's question
    gate: str = ""  # submit only: "always" | "fail" | "never"
    model_override: str = ""  # retry only: rerun with this model instead of the role default
    reason: str = ""

    def gate_value(self) -> Literal["always", "fail", "never"]:
        """Validated gate for submits; unknown values fall back to never."""
        return self.gate if self.gate in ("always", "fail", "never") else "never"


class TaskNeeds(BaseModel):
    """T6: capability constraints a node must satisfy to claim a task."""

    vram_gb: float = 0.0  # 0 = no VRAM requirement
    model: str = ""  # exact model name ("" = any)
    roles: list[str] = Field(default_factory=list)  # empty = any role


class NodeInfo(BaseModel):
    """T6: a node's advertised capabilities (refreshed by its workers)."""

    node_id: str
    version: str = "dev"
    roles: list[str] = Field(default_factory=list)
    models: list[str] = Field(default_factory=list)
    disk_models: list[str] = Field(default_factory=list)  # T7.5: loadable, not loaded
    vram_gb: float = 0.0
    # T2 live numbers (vram_probe): measured, not configured. vram_free_mb is
    # the conservative value the twin allocates against; loaded_models is the
    # /api/ps truth of what is really resident in VRAM.
    vram_free_mb: float = 0.0
    vram_total_mb: float = 0.0
    loaded_models: list[str] = Field(default_factory=list)
    gpu: str = ""
    load: float = 0.0
    paused: bool = False  # T4: human pause — claim loop skips this node
    updated_at: str = Field(default_factory=now_iso)

    def key(self) -> str:
        return ROSTER_KEY.format(node_id=self.node_id)

    def merge(self, other: NodeInfo) -> NodeInfo:
        """Union of two heartbeat entries for the same node (multi-process)."""
        return NodeInfo(
            node_id=self.node_id,
            # P4: carry the code fingerprint; the freshest non-default wins
            # (a "dev" entry must not mask a real fingerprint in the merge).
            version=self.version if self.version and self.version != "dev" else other.version,
            roles=sorted(set(self.roles) | set(other.roles)),
            models=sorted(set(self.models) | set(other.models)),
            disk_models=sorted(set(self.disk_models) | set(other.disk_models)),
            vram_gb=self.vram_gb or other.vram_gb,
            # Live VRAM state must not be lost or inflated by the merge:
            # free = min of the two probes, total = max, models = union.
            vram_free_mb=min(v for v in (self.vram_free_mb, other.vram_free_mb) if v > 0)
            if (self.vram_free_mb > 0 and other.vram_free_mb > 0)
            else max(self.vram_free_mb, other.vram_free_mb),
            vram_total_mb=max(self.vram_total_mb, other.vram_total_mb),
            loaded_models=sorted(set(self.loaded_models) | set(other.loaded_models)),
            gpu=self.gpu or other.gpu,
            load=max(self.load, other.load),
            # T4: a pause must survive heartbeat refreshes; only resume_node
            # (or the node's own restart) clears it again.
            paused=self.paused or other.paused,
            updated_at=now_iso(),
        )


def satisfies(needs: TaskNeeds | None, node: NodeInfo | None, role: str) -> bool:
    """Pure claim-gate predicate for T6.

    A task without needs is unconstrained. A task WITH needs is fail-closed:
    no live roster entry for the claiming node means the claim is denied.
    """
    if needs is None:
        return True
    if node is None:
        return False
    if role != "coder":
        # VRAM/model/role constraints target the executing claim;
        # infrastructure roles (planner/critic) run fixed per-node models and
        # must still be able to claim a coder-constrained task for PLANNING.
        return True
    if needs.roles and role not in needs.roles:
        return False
    if needs.model and needs.model not in node.models:
        return False
    if needs.vram_gb and node.vram_gb < needs.vram_gb:
        return False
    return True


class ModelRequest(BaseModel):
    """T7.5: a human-gated proposal to make a model available for a task."""

    request_id: str
    model: str
    task_id: str = ""
    action: Literal["load", "pull", "retire"] = "load"
    status: Literal["pending", "approved", "rejected"] = "pending"
    nodes_disk: list[str] = Field(default_factory=list)  # nodes holding it on disk
    reason: str = ""  # T7: human-readable why (pull request / retirement proposal)
    created_at: str = Field(default_factory=now_iso)
    decided_by: str = ""
    decided_at: str = ""

    def key(self) -> str:
        return MODEL_REQUEST_KEY.format(request_id=self.request_id)


class ModelReputation(BaseModel):
    """T7: per-model reputation, written from critic verdicts only.

    Hard numbers, no narratives: consecutive_rejections >= threshold makes a
    model eligible for a retirement proposal (human-gated).
    """

    model: str
    approvals: int = 0
    rejections: int = 0
    consecutive_rejections: int = 0
    retired: bool = False
    updated_at: str = Field(default_factory=now_iso)
    # Feedback loop (roadmap #3): when a verdict is rejected, both the coder
    # model and *this* model (the critic that produced the verdict) get a
    # penalty. ``unreliable`` counts how often a critic's verdicts were
    # themselves judged wrong (e.g. rejected by a stronger judge / discuss
    # disagree), and ``critic_streak`` is its current consecutive-fail run.
    unreliable: int = 0
    critic_streak: int = 0
    # Last outcome applied for the adaptive budget (roadmap #1): the raw
    # outcome name (success | timeout | step_limit) this model last observed.
    critic_rejects: int = 0


def should_propose_retirement(rep: ModelReputation, threshold: int) -> bool:
    """Pure T7 rule: is this model due for a retirement proposal?"""
    return threshold > 0 and rep.consecutive_rejections >= threshold and not rep.retired


def should_separate_critic(rep: ModelReputation, threshold: int) -> bool:
    """Roadmap #3: is a critic model due to be separated (replaced)?

    A critic whose verdicts keep getting rejected (its own outputs are
    judged wrong by an independent judge or the discuss panel) is not
    helping; after ``threshold`` consecutive failed verdicts it should be
    separated out of the critic role.
    """
    return threshold > 0 and rep.critic_streak >= threshold and not rep.retired


def plan_model_request(
    needs: TaskNeeds | None, nodes: list[NodeInfo], task_id: str = ""
) -> ModelRequest | None:
    """Pure T7.5 planner: decide whether a model request must be raised.

    Returns None when nothing is needed: no model constraint, or the model is
    already loaded on some live node (the claim market serves the task).
    Otherwise the request proposes "load" (model on some node's disk) or
    "pull" (nowhere on disk — T7 download path).
    """
    if needs is None or not needs.model:
        return None
    if any(needs.model in node.models for node in nodes):
        return None
    disk_nodes = sorted({node.node_id for node in nodes if needs.model in node.disk_models})
    return ModelRequest(
        request_id=new_id(),
        model=needs.model,
        task_id=task_id,
        action="load" if disk_nodes else "pull",
        nodes_disk=disk_nodes,
    )


def model_pull_allowed(model: str, patterns: list[str]) -> bool:
    """T7: is `model` covered by the pull whitelist?

    fnmatch patterns ("qwen*", "gemma-4-31b"); an empty whitelist closes the
    pull path entirely (approved pull decisions are then refused).
    """
    return any(fnmatch.fnmatch(model, p) for p in patterns)


# Capability key layout inside the registry KV:
#   registry.<agent_id>.<skill>  ->  Capability JSON, expires by bucket TTL.
CAPABILITY_KEY = "registry.{agent_id}.{skill}"

# Which role prompt a worker uses when it wins a step for a given skill.
SKILL_ROLES: dict[str, Role] = {
    "plan": Role.PLANNER,
    "code": Role.CODER,
    "test": Role.CODER,
    "review": Role.CRITIC,
}


def role_for_skill(skill: str) -> Role:
    return SKILL_ROLES.get(skill, Role.CODER)


# --- M8: trust ledger ---
TRUST_BUCKET = "mesh_trust"
TRUST_DEFAULT = 1.0
TRUST_MIN = 0.0
TRUST_MAX = 10.0
TRUST_ACCRUE = 0.5
TRUST_DECAY = 0.95


class TrustEntry(BaseModel):
    """M8: A record in the trust ledger for an agent."""

    subject: str
    rating: str
    credit: float = TRUST_DEFAULT
    ts: float = Field(default_factory=time.time)
    attribution: list[str] = Field(default_factory=list)


# --- M9: identity, ACLs, capability gate ---
# Grants live in their own KV bucket (no TTL entry per record: expiry is a
# field on the record, checked by acl.check_registry_write, so revocation is
# a write, not a TTL race).
GRANT_BUCKET = "mesh_grants"
GRANT_KEY = "grant.{agent_id}"

# Per-agent pinned durable inbox: the only work subject bound to one agent
# (the adapter already subscribes to this shape).
SUBJECT_AGENT_INBOX = "mem.agent.{agent_id}.work"  # mem.*: outside MESH-stream coverage — core request/reply on stream-covered subjects is answered by the JetStream PubAck, never by the adapter


class GrantLevel(StrEnum):
    """ormica permission chain: ROOT issues, CHAIN writes own records, AUTO = self-declared (never sufficient)."""

    ROOT = "root"
    CHAIN = "chain"
    AUTO = "auto"


class GrantRecord(BaseModel):
    """M9: an orchestrator-issued capability grant for one agent."""

    agent_id: str
    level: GrantLevel = GrantLevel.CHAIN
    granted_by: str = "orchestrator"
    issued_at: float = Field(default_factory=time.time)
    # Epoch seconds at which the grant stops being valid; 0 = no expiry.
    expires_at: float = 0

    def key(self) -> str:
        # KV keys only allow [-_./a-zA-Z0-9]; transliterate everything else
        # (e.g. ':' or '[]' in agent ids) so put/get use the same valid key.
        safe = "".join(c if c.isalnum() or c in "-_./" else "-" for c in self.agent_id)
        return GRANT_KEY.format(agent_id=safe)


class Envelope(BaseModel):
    """Every message on the mesh."""

    v: int = 1
    id: str = Field(default_factory=new_id)
    task_id: str
    trace_id: str
    correlation_id: str | None = None
    kind: Kind
    role: Role | None = None
    node: str | None = None
    state: TaskState | None = None
    attempt: int = 0
    timeout_ms: int | None = None
    payload: dict[str, Any] = Field(default_factory=dict)
    ts: str = Field(default_factory=now_iso)

    @field_validator("task_id", "trace_id")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value:
            raise ValueError("must be non-empty")
        return value


class StepStatus(StrEnum):
    PENDING = "pending"
    READY = "ready"
    AUCTIONING = "auctioning"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"
    SKIPPED = "skipped"


class PlanStep(BaseModel):
    """One node in the planner's task DAG.

    Old planners emitted only ``step``/``description``/``files``; the extra
    fields have defaults so those plans still validate and are promoted to a
    sequential DAG by the orchestrator.
    """

    step: int = 1
    description: str
    files: list[str] = Field(default_factory=list)
    id: str = ""
    skills: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    acceptance: str = ""
    status: StepStatus = StepStatus.PENDING
    worker: str | None = None
    attempts: int = 0
    result: str = ""

    @model_validator(mode="after")
    def _defaults(self) -> PlanStep:
        if not self.id:
            self.id = f"s{self.step}"
        if not self.skills:
            self.skills = ["code"]
        return self


class PlannerOutput(BaseModel):
    question: str = ""  # non-empty: the planner asks back instead of planning
    plan: list[PlanStep] = Field(default_factory=list)
    notes: str = ""

    @field_validator("plan")
    @classmethod
    def _non_empty(cls, value: list[PlanStep], info) -> list[PlanStep]:
        if not value and not info.data.get("question"):
            raise ValueError("plan must contain at least one step")
        return value


class WorkerProfile(BaseModel):
    """A live worker and the skills it is willing to bid with."""

    worker_id: str
    node: str
    skills: list[str] = Field(default_factory=list)
    model: str = ""
    busy: bool = False
    capacity: int = 1
    load: float = 0.0
    last_seen: float = 0.0
    at: str = Field(default_factory=now_iso)


class Capability(BaseModel):
    """M7: a skill an external agent advertises into the capability registry.

    Unlike ``WorkerProfile`` (native mesh worker bidding in the auction), a
    ``Capability`` is a static, TTL-expiring declaration of what a
    heterogeneous agent (Hermes, pi, Claude Code, ...) can do and how to reach
    it.  The registry routes work to the agent by this record; ``contact`` is
    whatever the outer harness needs to deliver the task (an MCP endpoint, a
    subject, a CLI shim, ...).
    """

    agent_id: str
    skill: str
    node: str = ""
    model: str = ""
    # How the mesh should hand a task to this agent. Free-form contract the
    # adapter understands (e.g. "mcp://...", "subject:<s>", "cli:<cmd>").
    contact: str = ""
    load: float = 0.0
    capacity: int = 1
    ts: float = Field(default_factory=time.time)

    def key(self) -> str:
        return CAPABILITY_KEY.format(agent_id=self.agent_id, skill=self.skill)

    @classmethod
    def from_key(cls, key: str) -> tuple[str, str] | None:
        """Split a registry KV key back into (agent_id, skill)."""
        parts = key.split(".")
        if len(parts) != 3 or parts[0] != "registry":
            return None
        return parts[1], parts[2]


class AuctionRequest(BaseModel):
    """Published by the orchestrator when a DAG step becomes ready."""

    auction_id: str = Field(default_factory=new_id)
    task_id: str
    step_id: str
    skill: str = "code"
    description: str = ""
    acceptance: str = ""
    attempt: int = 1
    preferences: dict[str, float] = Field(default_factory=dict)
    window_ms: int = 1200


class Bid(BaseModel):
    """A worker's offer for one auction."""

    auction_id: str
    task_id: str
    step_id: str
    worker_id: str
    node: str = ""
    skills: list[str] = Field(default_factory=list)
    model: str = ""
    load: float = 0.0
    capacity: int = 1
    at: str = Field(default_factory=now_iso)


class FileArtifact(BaseModel):
    path: str
    content: str


class CoderOutput(BaseModel):
    question: str = ""  # non-empty: the coder asks back instead of coding
    summary: str = ""
    files: list[FileArtifact] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)


class CriticIssue(BaseModel):
    file: str | None = None
    line: int | None = None
    severity: Literal["minor", "major", "blocker"] = "major"
    issue: str
    fix: str | None = None


class CriticOutput(BaseModel):
    approved: bool = False
    question: str = ""  # non-empty: the critic asks back instead of verdicting
    summary: str = ""
    issues: list[CriticIssue] = Field(default_factory=list)

    @model_validator(mode="after")
    def _needs_verdict_or_question(self) -> CriticOutput:
        if not self.summary and not self.question:
            raise ValueError("critic output needs a summary or a question")
        return self


ROLE_OUTPUT: dict[Role, type[BaseModel]] = {
    Role.PLANNER: PlannerOutput,
    Role.CODER: CoderOutput,
    Role.CRITIC: CriticOutput,
}


# Structured communication tuple (TalkHier-derived, docs/roadmap.md):
# every debate hop carries (message, background, intermediate_output) instead of
# re-derived prose. The background is persistent per task; the intermediate
# output lives only inside the current hop's envelope payload.
class Background(BaseModel):
    """Persistent, shared context for one task. Written once per hop, read by
    every subsequent hop; never re-summarized per hop."""

    task: str
    context: str = ""
    plan: PlannerOutput | None = None
    assumptions: list[str] = Field(default_factory=list)


class IntermediateOutput(BaseModel):
    """The producing role's working result, superseded by the next hop."""

    role: Role
    summary: str = ""
    files: list[FileArtifact] = Field(default_factory=list)
    issues: list[CriticIssue] = Field(default_factory=list)


class MessageTuple(BaseModel):
    """One hop in the debate pipeline."""

    message: str
    background: Background
    intermediate_output: IntermediateOutput | None = None


class ResultPayload(BaseModel):
    ok: bool
    output: dict[str, Any] = Field(default_factory=dict)
    error: str | None = None
    prompt_version: str | None = None
    tool_steps: int = 0
    # 15.4.5 gap 3: claimed-vs-existing artifact cross-check. The worker
    # stamps path -> size in bytes (-1 = claimed but absent in the workspace).
    artifact_sizes: dict[str, int] = Field(default_factory=dict)
    # Ship-gate V2: path -> non-blank line count (-1 = claimed but absent).
    # Lets the orchestrator refuse thin stub files mechanically, without
    # trusting the coder narrative.
    artifact_lines: dict[str, int] = Field(default_factory=dict)
    # T4 (model-routing-visible): the model the worker actually ran, so the
    # orchestrator can record node:model per role on the task snapshot.
    model: str | None = None


class ConsultRequest(BaseModel):
    """M16 mesh-clarify: a parked agent's question, sent to its peers."""

    question: str
    from_role: str


class ConsultAnswer(BaseModel):
    """M16 mesh-clarify: one peer's reply — an answer or a decline."""

    answer: str = ""
    cannot_answer: str = ""

    @model_validator(mode="after")
    def _one_of(self) -> ConsultAnswer:
        if not self.answer and not self.cannot_answer:
            raise ValueError("consult answer needs 'answer' or 'cannot_answer'")
        return self


# Bounds on submitted input. Submissions arrive from any publisher on the bus,
# so size and range are enforced by the model, not by the caller.
MAX_TASK_CHARS = 20_000
MAX_CONTEXT_CHARS = 50_000
MAX_REVISIONS_CEILING = 10
MAX_SUBMIT_DEPTH_CEILING = 16


class TaskSubmission(BaseModel):
    task: str = Field(max_length=MAX_TASK_CHARS)
    context: str = Field(default="", max_length=MAX_CONTEXT_CHARS)
    max_revisions: int | None = Field(default=None, ge=0, le=MAX_REVISIONS_CEILING)
    # M10 fan-out: the orchestrator decomposes the planner's multi-step plan
    # into independent subtasks on mesh.task.submit and returns immediately.
    fanout: bool = False
    # M11: agents-as-submitters recursion depth. depth 0 = human/meshctl top
    # task; an agent re-submitting from inside a task passes depth+1, and the
    # orchestrator rejects anything at or above Settings.max_submit_depth.
    depth: int = Field(default=0, ge=0, le=MAX_SUBMIT_DEPTH_CEILING)
    # M11 ledger-based self-claiming: claimable tasks are NOT dispatched by
    # the orchestrator. They sit in RECEIVED until an agent CAS-claims them
    # (bus.try_claim); the orchestrator only referees the claim.
    claimable: bool = False
    # T6 resource-aware claim: capability constraints a claiming node must
    # satisfy (see satisfies() below). None = unconstrained (legacy tasks).
    needs: TaskNeeds | None = None
    # T3 human approval gate carried over from the submission.
    gate: Literal["always", "fail", "never"] = "never"
    # Weak->strong routing: when set, workers on other nodes nak the command
    # (skip it) so only this node's worker picks it up. "" = any node.
    prefer_node: str = ""
    # 14.14 per-task harness selection: overrides Settings.harness_coder for
    # this task's coder role ("" = fall back to the node default).
    harness: str = ""

    @field_validator("task")
    @classmethod
    def _non_empty(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("task must be non-empty")
        return value


class HistoryEntry(BaseModel):
    at: str = Field(default_factory=now_iso)
    state: TaskState
    event: str
    detail: str = ""


class TaskSnapshot(BaseModel):
    """Durable workflow state, stored in the NATS KV bucket."""

    task_id: str
    trace_id: str
    task: str
    context: str = ""
    state: TaskState = TaskState.RECEIVED
    attempt: int = 0
    revisions: int = 0
    max_revisions: int = 3
    self_assign: bool = False
    # M10 fan-out: parent task that spawned subtasks and aggregates them.
    fanout: bool = False
    subtasks: dict[str, str] = Field(default_factory=dict)  # subtask_id -> step id
    parent_task_id: str = ""
    # M11: recursion depth (mirrors TaskSubmission.depth) + self-claiming.
    depth: int = 0
    claimable: bool = False
    claimed_by: str = ""  # agent that CAS-claimed this task ("" = unclaimed)
    # Epoch timestamp of the winning CAS claim (0 = pre-TTL legacy claim).
    # Drives the orchestrator's stale-claim reaper: a claim whose worker died
    # (restart, crash) must not orphan the task forever.
    claimed_at_epoch: float = 0.0
    # P5.1: number of times a dead claim was released and the task requeued.
    # Separate from `attempt` on purpose: an infra death must not burn the
    # model's attempt budget (weak->strong routing keys off attempt).
    reaps: int = 0
    # M14: when set, the task pipeline is worker-driven — only this role may
    # claim it and the finishing worker advances the snapshot itself.
    next_role: str = ""
    # M15: node whose orchestrator owns this task (submit routing + reaping).
    origin_node: str = ""
    # T6: carried over from TaskSubmission so the claim gate sees the needs.
    needs: TaskNeeds | None = None
    # Weak->strong routing: carried over from TaskSubmission.prefer_node.
    prefer_node: str = ""
    # 14.14 per-task harness: carried over from TaskSubmission.harness; the
    # dispatch/claim payload carries it to the coder worker ("" = node default).
    harness: str = ""
    # Retry-with-intent: model set by a human retry command; workers use it
    # instead of their role default for every re-dispatch of this snapshot.
    model_override: str = ""
    # 15.4.3 error-aware retry: per-role model rotation after a model-level
    # failure ("coder" -> model). Dispatch prefers this over the task-wide
    # model_override so a rotated coder does not leak into the next planner
    # hop; a human retry intent keeps winning (rotation never overwrites it).
    model_overrides: dict[str, str] = Field(default_factory=dict)
    # T6.8: roles whose model_overrides entry was chosen by capacity routing
    # (not by a human or a rotation). A failure on such an entry may rotate it.
    selected_roles: list[str] = Field(default_factory=list)
    # 14.15.10 selection consumption: strategy edge the orchestrator picked
    # for this task from the pheromone field ("" = default chain head).
    routing_edge: str = ""
    # step, recorded from the worker's result payloads. Shows which model
    # actually handled each pipeline stage.
    route: dict[str, str] = Field(default_factory=dict)
    # T3 human approval gate: when the critic's verdict should park the task
    # for a human decision instead of auto-advancing.
    #   always — every critique verdict parks the task
    #   fail   — only a rejection parks it (instead of auto-revise)
    #   never  — fully automatic (legacy behavior, default)
    gate: Literal["always", "fail", "never"] = "never"
    # T3: set while the task sits parked at the CRITIQUE gate awaiting a
    # human approve/reject (meshctl gate or Telegram /approve /reject).
    needs_human: bool = False
    # WAIT_INPUT: the agent's clarifying question and the role that asked it.
    question: str = ""
    question_role: Role | None = None
    # M16 mesh-clarify: peer consult bookkeeping for the parked question.
    clarify_started: bool = False
    # Epoch seconds when the open round started (0 = not recorded).
    clarify_started_at: float = 0.0
    clarify_round: int = 0
    pending_consults: list[str] = Field(default_factory=list)
    peer_answers: dict[str, str] = Field(default_factory=dict)
    plan: PlannerOutput | None = None
    code: CoderOutput | None = None
    critique: CriticOutput | None = None
    acceptance: str = ""  # 15.4.5 gap 2: deterministic acceptance-check evidence
    final_review: PlanStep | None = None
    step_results: dict[str, str] = Field(default_factory=dict)
    inflight: dict[str, dict[str, Any]] = Field(default_factory=dict)
    history: list[HistoryEntry] = Field(default_factory=list)
    seen_result_ids: list[str] = Field(default_factory=list)
    completed_commands: list[str] = Field(default_factory=list)
    completed_tool_calls: list[str] = Field(default_factory=list)
    tool_results: dict[str, str] = Field(default_factory=dict)
    last_action: dict[str, Any] | None = None
    # 15.4.3 attempt journal: one bounded note per failed attempt that
    # scheduled a retry (see memnc.journal); empty until a first retry.
    attempt_journal: list[dict[str, Any]] = Field(default_factory=list)
    created_at: str = Field(default_factory=now_iso)
    updated_at: str = Field(default_factory=now_iso)
    error: str | None = None

    def question_output(self, role: Role) -> str:
        """The clarifying question the role's latest output asks, if any."""
        output = {
            Role.PLANNER: self.plan,
            Role.CODER: self.code,
            Role.CRITIC: self.critique,
        }.get(role)
        if output is None:
            return ""
        return getattr(output, "question", "") or ""

    def record(self, event: str, detail: str = "") -> None:
        self.history.append(HistoryEntry(state=self.state, event=event, detail=detail))
        if len(self.history) > 100:
            self.history = self.history[-100:]
        self.updated_at = now_iso()


# --- digital twin + model management (T1) ------------------------------------


class GpuCardHealth(BaseModel):
    """One physical GPU card as probed (per-card, not summed)."""

    card: str = ""
    vram_free_mb: float = 0.0
    vram_total_mb: float = 0.0


class GpuHealth(BaseModel):
    """Live GPU numbers as measured (never from a registry JSON).

    Headline vram_free_mb/vram_total_mb is the WORST card on the node, not a
    sum — summing across cards masks a full GPU. The
    per-card truth is in `cards`.
    """

    vram_free_mb: float = 0.0
    vram_total_mb: float = 0.0
    temp_c: float | None = None
    cards: list[GpuCardHealth] = Field(default_factory=list)


class ModelEntry(BaseModel):
    """One model as observed on a node (loaded state, not registry state)."""

    loaded: bool = False
    vram_mb: float = 0.0
    load_s: float = 0.0
    tok_s: float = 0.0
    roles: list[str] = Field(default_factory=list)


class NodeHealth(BaseModel):
    """mesh.node.health payload: one node's live serving state."""

    node: str
    ts: str = Field(default_factory=now_iso)
    gpu: GpuHealth = Field(default_factory=GpuHealth)
    models: dict[str, ModelEntry] = Field(default_factory=dict)
    queue_depth: int = 0
    serving: str = "llauncher"


class AllocRequest(BaseModel):
    """mesh.alloc.request: planner asks for a node for one model."""

    model: str
    task_id: str = ""


class AllocResult(BaseModel):
    """mesh.alloc.request reply: the claim (first requester wins)."""

    ok: bool
    model: str
    node: str | None = None
    reason: str = ""
    fallback: str | None = None


class ModelIntentOp(StrEnum):
    LOAD = "load"
    UNLOAD = "unload"
    DRAIN = "drain"
    ENSURE = "ensure"


class ModelIntent(BaseModel):
    """mesh.model.intent request: mesh states demand, node executes."""

    op: ModelIntentOp
    model: str = ""
    node: str = ""


MIN_REQUEST_PREFIX = 6


def resolve_request_id(prefix: str, request_ids: list[str]) -> tuple[str, list[str]]:
    """Resolve a model-request id or unique prefix; ("", candidates) when refused.

    An exact id wins. Otherwise the prefix must be at least MIN_REQUEST_PREFIX
    characters and match exactly one id, so an empty or one-character prefix
    can never approve the first request in the list.
    """
    prefix = prefix.lstrip("#").strip()
    if prefix in request_ids:
        return prefix, []
    if len(prefix) < MIN_REQUEST_PREFIX:
        return "", []
    matches = sorted({i for i in request_ids if i.startswith(prefix)})
    if len(matches) == 1:
        return matches[0], []
    return "", matches
