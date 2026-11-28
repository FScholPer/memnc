"""Per-role tool budgets.

A planner that investigates is a planner that never plans: on 2026-11-28 a single
plan turn burned 24 tool steps / 43 messages / 13.5k tokens before the forced
final answer. The prompt asked for "at most 3 tool calls" and the model ignored
it, so the budget is enforced in code.
"""
from __future__ import annotations

from memnc.config import Settings
from memnc.roles import Role
from memnc.worker import max_tool_steps_for


def test_planner_gets_the_small_budget():
    settings = Settings()
    assert max_tool_steps_for(Role.PLANNER, settings) == settings.planner_max_tool_steps
    assert settings.planner_max_tool_steps <= 3


def test_other_roles_keep_the_configured_budget():
    settings = Settings()
    for role in (Role.CODER, Role.CRITIC, "coder", "critic"):
        assert max_tool_steps_for(role, settings) == settings.max_tool_steps
