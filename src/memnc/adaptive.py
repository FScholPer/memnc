"""Learning timeouts and tool-step budgets (roadmap #1).

Instead of the fixed ``planner_timeout_s=180`` / ``planner_max_tool_steps=3``
config constants, the mesh *learns* a per-role budget from observed outcome
feedback: a task that succeeds within its budget gets a *shorter* next
budget (ramp down), a task that fails on timeout or hits the step ceiling
gets a *longer* next budget (ramp up). Budgets are clamped between a floor
and a ceiling so the system can't spin to absurd values.

Pure, stateless, and fully testable: callers persist the returned budget
through the existing reputation/history path and feed the observed outcome
back here on completion.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Outcome(StrEnum):
    SUCCESS = "success"          # finished within budget
    TIMEOUT = "timeout"          # ran past budget / model turn timed out
    STEP_LIMIT = "step_limit"    # hit the tool-step ceiling


@dataclass(frozen=True)
class StepBudget:
    """A learned budget for one role."""

    steps: int
    timeout_s: int


# Learned-budget bounds (matches the roadmap's stated ranges).
MIN_STEPS = 1
MAX_STEPS = 10
MIN_TIMEOUT_S = 60
MAX_TIMEOUT_S = 600

# How strongly one observation moves the budget.
STEPS_DELTA = 1
TIMEOUT_DELTA_S = 30


def apply_outcome(
    current: StepBudget,
    outcome: Outcome,
    *,
    min_steps: int = MIN_STEPS,
    max_steps: int = MAX_STEPS,
    min_timeout_s: int = MIN_TIMEOUT_S,
    max_timeout_s: int = MAX_TIMEOUT_S,
) -> StepBudget:
    """Return the next budget given the last observed outcome.

    - success        -> step budget down one, timeout down one tick
    - timeout        -> step budget up one, timeout up one tick
    - step_limit     -> step budget up one (timeout unchanged; the work fit,
                        it just needed more room to call tools)
    Values are clamped; when both bounds clamp in the same direction against
    a bound already there, the budget is stable (no oscillation).
    """
    steps = current.steps
    timeout = current.timeout_s

    if outcome == Outcome.SUCCESS:
        steps = max(min_steps, steps - STEPS_DELTA)
        timeout = max(min_timeout_s, timeout - TIMEOUT_DELTA_S)
    elif outcome == Outcome.TIMEOUT:
        steps = min(max_steps, steps + STEPS_DELTA)
        timeout = min(max_timeout_s, timeout + TIMEOUT_DELTA_S)
    elif outcome == Outcome.STEP_LIMIT:
        steps = min(max_steps, steps + STEPS_DELTA)
        # timeout unchanged
    return StepBudget(steps=steps, timeout_s=timeout)


def initial_budget_for(role: str) -> StepBudget:
    """A sane starting point inherited from the old fixed constants."""
    # The planner is a tight decomposition step and historically had a small
    # budget; coder/critic get more room and fewer tool steps matter.
    if role == "planner":
        return StepBudget(steps=3, timeout_s=180)
    return StepBudget(steps=12, timeout_s=600)