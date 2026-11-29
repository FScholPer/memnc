"""Roadmap #1: budgets learned from outcome feedback."""

from __future__ import annotations

from memnc.adaptive import (
    MAX_STEPS,
    MAX_TIMEOUT_S,
    MIN_STEPS,
    MIN_TIMEOUT_S,
    Outcome,
    StepBudget,
    apply_outcome,
    initial_budget_for,
)


def test_initial_planner_budget():
    b = initial_budget_for("planner")
    assert b == StepBudget(steps=3, timeout_s=180)


def test_initial_coder_budget():
    b = initial_budget_for("coder")
    assert b.steps == 12 and b.timeout_s == 600


def test_success_ramps_down():
    b = apply_outcome(StepBudget(steps=5, timeout_s=300), Outcome.SUCCESS)
    assert b.steps == 4 and b.timeout_s == 270


def test_timeout_ramps_up():
    b = apply_outcome(StepBudget(steps=5, timeout_s=300), Outcome.TIMEOUT)
    assert b.steps == 6 and b.timeout_s == 330


def test_step_limit_raises_steps_keeps_timeout():
    b = apply_outcome(StepBudget(steps=5, timeout_s=300), Outcome.STEP_LIMIT)
    assert b.steps == 6 and b.timeout_s == 300


def test_success_never_below_floor():
    b = apply_outcome(StepBudget(steps=1, timeout_s=60), Outcome.SUCCESS)
    assert b.steps == MIN_STEPS and b.timeout_s == MIN_TIMEOUT_S


def test_timeout_never_above_ceiling():
    b = apply_outcome(StepBudget(steps=10, timeout_s=600), Outcome.TIMEOUT)
    assert b.steps == MAX_STEPS and b.timeout_s == MAX_TIMEOUT_S