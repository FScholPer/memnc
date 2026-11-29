"""Roster-based role fallback with an escalation path (roadmap #5 / #2).

A *roster* is an ordered priority list per role. Selection is
reputation-weighted, retired/paused/failed models are filtered, and when no
healthy model remains a task escalates instead of silently dying: to a
bigger model (``escalation_models``), to the cloud, or to a mandatory
discuss round (per-role plan).

Everything here is pure logic (no model API, no network) so it is fully
testable offline; call sites wire it into the advisory ``model.suggest``
path in orchestrator.py and the routing decision in pheromone.py.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum

from .schema import ModelReputation, NodeInfo, Role


class EscalationKind(StrEnum):
    """What an exhausted roster escalates to."""

    ESCALATE_MODEL = "escalate_model"  # start a bigger model
    CLOUD = "cloud"                    # offload to a cloud backend
    DISCUSS = "discuss"                # mandatory multi-model debate


@dataclass
class RosterPlan:
    """Selection outcome for one role."""

    role: Role
    candidates: list[str] = field(default_factory=list)  # ranked, healthy
    pick: str | None = None
    escalation: EscalationKind | None = None
    escalation_model: str | None = None   # when kind == escalate_model
    reason: str = ""


# Default escalation model for the planner role (roadmap #2): a larger,
# higher-active-parameter model used only after the primary planner fails.
DEFAULT_ESCALATION_PLANNER = "hf.co/nvidia/NVIDIA-Nemotron-3.5-Bolt-74B-A9B-24GB-GGUF:latest"


def pick_model_for_role(
    role: Role,
    nodes: Iterable[NodeInfo],
    reps: Iterable[ModelReputation],
    *,
    failed: str | None = None,
    primary_models: Iterable[str] = (),
    escalation_models: dict[Role, str] | None = None,
    discuss_required: bool = False,
) -> RosterPlan:
    """Choose a model for a role from the live roster.

    Ranking (all filters applied first):
      1. Skip paused nodes, nodes not advertising the role, the failed model,
         and retired or paused models.
      2. Keep the role's *priority list* ordering (``primary_models`` first,
         then every other advertised model) as a stable tie-break.
      3. Within candidates, model reputation (approvals - rejections) breaks
         ties, higher first.

    If nothing survives, escalate: discuss -> larger model -> cloud, in a
    policy-fixed order. ``discuss_required=True`` forces the discuss branch
    regardless (used by the discuss model's own role requirement).
    """
    esc = escalation_models or {Role.PLANNER: DEFAULT_ESCALATION_PLANNER}
    role_key = role.value
    rep = {r.model: r for r in reps}
    failed = (failed or "").split(":")[-1]

    # Only *healthy advertising* nodes supply candidates. Paused nodes, and
    # nodes not serving the role, are excluded entirely -- a paused node must
    # not be selectable even if it lists the role's `primary_models`.
    advertised: list[str] = []
    seen_adv: set[str] = set()
    for node in nodes:
        if node.paused or role_key not in node.roles:
            continue
        for model in node.models:
            if model not in seen_adv:
                seen_adv.add(model)
                advertised.append(model)

    candidates: list[str] = []
    seen: set[str] = set()
    # Priority primaries order the list, but only count them when a healthy
    # node actually advertises them; anything advertised not in `primary_models`
    # trails behind.
    priority = [m for m in primary_models if m in seen_adv]
    for model in priority + advertised:
        if model in seen or model == failed:
            continue
        seen.add(model)
        info = rep.get(model)
        if info is not None and info.retired:
            continue
        candidates.append(model)

    if not candidates:
        if discuss_required:
            return RosterPlan(
                role=role, escalation=EscalationKind.DISCUSS,
                reason="no healthy model and discuss is mandatory",
            )
        if (esc_model := esc.get(role)):
            return RosterPlan(
                role=role, escalation=EscalationKind.ESCALATE_MODEL,
                escalation_model=esc_model,
                reason=f"no healthy model; escalate to {esc_model}",
            )
        return RosterPlan(
            role=role, escalation=EscalationKind.CLOUD,
            reason="no healthy model and no escalation model; cloud",
        )

    def score(model: str) -> tuple[int, int]:
        info = rep.get(model)
        return (0 if info is None else info.approvals - info.rejections,
                0 if info is None else info.consecutive_rejections)

    candidates.sort(key=score, reverse=True)
    # Stable: keep the priority order between equal scores.
    # (sort is stable, so priority order already ties the comparison.)
    return RosterPlan(
        role=role,
        candidates=candidates,
        pick=candidates[0],
        reason=f"picked {candidates[0]} from {len(candidates)} healthy candidate(s)",
    )