"""Capacity profile per node:model: probation, Wilson promotion, demotion and decay (plan §6.5)."""

import pytest

from memnc.capacity import (
    DEFAULT_HALF_LIFE_S,
    PROBATION_TRIALS,
    Phase,
    current,
    in_roster,
    new_profile,
    record,
    wilson_lower,
)


def _run(profile, outcomes, now=0.0, half_life_s=DEFAULT_HALF_LIFE_S):
    for ok in outcomes:
        profile = record(profile, ok, now, half_life_s)
    return profile


def test_wilson_lower_bound_known_values():
    assert wilson_lower(0, 0) == 0.0
    assert wilson_lower(20, 20) == pytest.approx(0.839, abs=0.001)
    assert wilson_lower(15, 20) >= 0.5
    assert wilson_lower(14, 20) < 0.5


def test_candidate_is_not_in_the_roster_until_it_is_proven():
    p = new_profile("node-a:qwen", now=0.0)
    assert p.phase is Phase.CANDIDATE
    assert not in_roster(p)


def test_probation_needs_twenty_real_tasks_even_with_perfect_results():
    p = _run(new_profile("node-a:qwen", 0.0), [True] * (PROBATION_TRIALS - 1))
    assert p.phase is Phase.CANDIDATE
    p = record(p, True, 0.0)
    assert p.phase is Phase.PROVEN
    assert in_roster(p)


def test_fifteen_of_twenty_passes_promotes_and_fourteen_does_not():
    promoted = _run(new_profile("r", 0.0), [True] * 15 + [False] * 5)
    not_promoted = _run(new_profile("r", 0.0), [True] * 14 + [False] * 6)
    assert promoted.phase is Phase.PROVEN
    assert not_promoted.phase is Phase.CANDIDATE


def test_proven_route_degrades_below_the_lower_bound_and_recovers():
    p = _run(new_profile("r", 0.0), [True] * PROBATION_TRIALS)
    assert p.phase is Phase.PROVEN
    p = _run(p, [False] * 40, half_life_s=0)
    assert p.phase is Phase.DEGRADED
    assert in_roster(p)
    p = _run(p, [True] * 40, half_life_s=0)
    assert p.phase is Phase.PROVEN


def test_decay_halves_the_weight_after_one_half_life_and_keeps_the_raw_count():
    p = _run(new_profile("r", 0.0), [True] * 10)
    later = current(p, DEFAULT_HALF_LIFE_S)
    assert later.trials == pytest.approx(p.trials / 2)
    assert later.successes == pytest.approx(p.successes / 2)
    assert later.seen == p.seen


def test_idle_proven_route_loses_its_evidence_and_is_demoted_by_current():
    p = _run(new_profile("r", 0.0), [True] * PROBATION_TRIALS)
    assert p.phase is Phase.PROVEN
    much_later = current(p, 40 * DEFAULT_HALF_LIFE_S)
    assert much_later.phase is Phase.DEGRADED
