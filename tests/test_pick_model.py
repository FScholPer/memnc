"""Roadmap #5/#2: roster-based model selection with escalation."""

from __future__ import annotations

from typing import Any

from memnc.roster import (
    DEFAULT_ESCALATION_PLANNER,
    EscalationKind,
    RosterPlan,
    pick_model_for_role,
)
from memnc.schema import ModelReputation, NodeInfo, Role

_DEFAULTS: dict[str, Any] = dict(node_id="n1", roles=["coder", "critic"])


def _node(**kw: Any) -> NodeInfo:
    return NodeInfo(**{**_DEFAULTS, **kw})


def _rep(model: str, approvals=0, rejections=0, retired=False) -> ModelReputation:
    return ModelReputation(
        model=model, approvals=approvals, rejections=rejections, retired=retired
    )


def test_picks_priority_primary_when_healthy():
    nodes = [_node(node_id="n1", roles=["planner"], models=["m-a"])]
    plan = pick_model_for_role(Role.PLANNER, nodes, [], primary_models=["m-a"])
    assert plan.pick == "m-a"
    assert plan.escalation is None


def test_retired_model_is_filtered():
    nodes = [_node(node_id="n1", roles=["planner"], models=["m-a", "m-b"])]
    reps = [_rep("m-a", retired=True)]
    plan = pick_model_for_role(Role.PLANNER, nodes, reps, primary_models=["m-a", "m-b"])
    assert plan.pick == "m-b"


def test_failed_model_is_skipped():
    nodes = [_node(node_id="n1", roles=["planner"], models=["m-a", "m-b"])]
    plan = pick_model_for_role(
        Role.PLANNER, nodes, [], primary_models=["m-a", "m-b"], failed="n1:m-a"
    )
    assert plan.pick == "m-b"


def test_paused_node_not_advertised():
    nodes = [_node(node_id="n1", roles=["planner"], models=["m-a"], paused=True)]
    plan = pick_model_for_role(Role.PLANNER, nodes, [], primary_models=["m-a"])
    assert plan.pick is None
    assert plan.escalation is not None


def test_reputation_breaks_tie_higher_wins():
    nodes = [_node(node_id="n1", roles=["planner"], models=["m-a", "m-b"])]
    reps = [_rep("m-a", approvals=2, rejections=3), _rep("m-b", approvals=5)]
    plan = pick_model_for_role(Role.PLANNER, nodes, reps, primary_models=["m-a", "m-b"])
    assert plan.pick == "m-b"


def test_no_healthy_escalates_to_bigger_planner_model():
    nodes = []
    plan = pick_model_for_role(Role.PLANNER, nodes, [])
    assert plan.escalation == EscalationKind.ESCALATE_MODEL
    assert plan.escalation_model == DEFAULT_ESCALATION_PLANNER


def test_no_healthy_no_escalation_goes_cloud():
    plan = pick_model_for_role(
        Role.CODER, nodes=[], reps=[], escalation_models={}
    )
    assert plan.escalation == EscalationKind.CLOUD


def test_no_healthy_discuss_mandatory():
    plan = pick_model_for_role(
        Role.CRITIC, nodes=[], reps=[], discuss_required=True
    )
    assert plan.escalation == EscalationKind.DISCUSS


def test_no_candidates_returns_plan_with_escalation():
    plan = pick_model_for_role(Role.PLANNER, [], [])
    assert isinstance(plan, RosterPlan)
    assert plan.pick is None