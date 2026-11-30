"""Capacity profile per node:model route: probation, promotion and decay (plan §6.5).

Pure logic. No bus, no clock: callers pass ``now`` in epoch seconds and
persist the returned profile. Retirement is not decided here; it stays
human-gated (``ModelReputation.retired``).
"""

from __future__ import annotations

import math
import random
from dataclasses import dataclass, replace
from enum import StrEnum


class Phase(StrEnum):
    CANDIDATE = "candidate"
    PROVEN = "proven"
    DEGRADED = "degraded"


PROBATION_TRIALS = 20
PROMOTE_LB = 0.5
DEGRADE_LB = 0.3
DEFAULT_HALF_LIFE_S = 7 * 24 * 3600
Z_95 = 1.96
EXPLORE_SHARE = 0.05


@dataclass(frozen=True)
class Profile:
    route: str
    phase: Phase = Phase.CANDIDATE
    seen: int = 0
    trials: float = 0.0
    successes: float = 0.0
    updated_at: float = 0.0


def wilson_lower(successes: float, trials: float, z: float = Z_95) -> float:
    """Lower bound of the Wilson score interval for a success rate."""
    if trials <= 0:
        return 0.0
    p = successes / trials
    z2 = z * z
    denom = 1 + z2 / trials
    centre = p + z2 / (2 * trials)
    margin = z * math.sqrt(p * (1 - p) / trials + z2 / (4 * trials * trials))
    return max(0.0, (centre - margin) / denom)


def _decayed(p: Profile, now: float, half_life_s: float) -> Profile:
    elapsed = max(0.0, now - p.updated_at)
    if elapsed == 0 or half_life_s <= 0:
        return p
    factor = 0.5 ** (elapsed / half_life_s)
    return replace(p, trials=p.trials * factor, successes=p.successes * factor, updated_at=now)


def _advanced(p: Profile) -> Profile:
    lb = wilson_lower(p.successes, p.trials)
    if p.phase is Phase.CANDIDATE and p.seen >= PROBATION_TRIALS and lb >= PROMOTE_LB:
        return replace(p, phase=Phase.PROVEN)
    if p.phase is Phase.PROVEN and lb < DEGRADE_LB:
        return replace(p, phase=Phase.DEGRADED)
    if p.phase is Phase.DEGRADED and lb >= PROMOTE_LB:
        return replace(p, phase=Phase.PROVEN)
    return p


def new_profile(route: str, now: float) -> Profile:
    return Profile(route=route, updated_at=now)


def current(p: Profile, now: float, half_life_s: float = DEFAULT_HALF_LIFE_S) -> Profile:
    """The profile as of ``now``: decayed, with its phase re-checked."""
    return _advanced(_decayed(p, now, half_life_s))


def record(
    p: Profile,
    ok: bool,
    now: float,
    half_life_s: float = DEFAULT_HALF_LIFE_S,
) -> Profile:
    """Add one attempt outcome (success or failure) and re-check the phase."""
    decayed = _decayed(p, now, half_life_s)
    updated = replace(
        decayed,
        seen=decayed.seen + 1,
        trials=decayed.trials + 1,
        successes=decayed.successes + (1 if ok else 0),
        updated_at=now,
    )
    return _advanced(updated)


def in_roster(p: Profile) -> bool:
    """Proven and degraded routes take default traffic; candidates do not."""
    return p.phase is not Phase.CANDIDATE


def choose_route(
    profiles: dict[str, Profile],
    candidates: list[str],
    now: float,
    rng: random.Random,
    explore_share: float = EXPLORE_SHARE,
) -> str | None:
    """Pick one ``node:model`` route from ``candidates`` (preference order).

    Proven and degraded routes are scored by one Thompson draw from
    ``Beta(successes + 1, failures + 1)`` over their decayed evidence, and the
    highest draw wins. With probability ``explore_share`` a candidate-phase
    route is picked uniformly instead, so probation keeps receiving work. A
    route with no profile counts as a candidate. If nothing is proven, a
    candidate is picked uniformly. Returns None only for an empty list.

    Retired routes are not known here; the caller filters them out first.
    Pure: the clock and the rng are passed in, so a seeded rng is deterministic.
    """
    probation: list[str] = []
    weighted: list[tuple[str, Profile]] = []
    for route in candidates:
        profile = profiles.get(route)
        if profile is None:
            probation.append(route)
            continue
        scored = current(profile, now)
        if scored.phase is Phase.CANDIDATE:
            probation.append(route)
        else:
            weighted.append((route, scored))
    if probation and (not weighted or rng.random() < explore_share):
        return rng.choice(probation)
    if not weighted:
        return None
    best: str | None = None
    best_draw = -1.0
    for route, scored in weighted:
        failures = max(0.0, scored.trials - scored.successes)
        draw = rng.betavariate(scored.successes + 1, failures + 1)
        if draw > best_draw:
            best, best_draw = route, draw
    return best
