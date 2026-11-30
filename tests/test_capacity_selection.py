"""T6.8 selection: choose_route is Thompson over proven routes plus a 5 % probation share."""

import random

from memnc.capacity import EXPLORE_SHARE, Phase, Profile, choose_route


def _profile(route: str, phase: Phase, successes: float, trials: float) -> Profile:
    return Profile(
        route=route,
        phase=phase,
        seen=int(trials),
        trials=trials,
        successes=successes,
        updated_at=0.0,
    )


def _proven_strong() -> Profile:
    return _profile("node-a:strong", Phase.PROVEN, 20.0, 20.0)


def _proven_weak() -> Profile:
    return _profile("node-b:weak", Phase.PROVEN, 14.0, 20.0)


def _candidate() -> Profile:
    return _profile("node-c:new", Phase.CANDIDATE, 3.0, 5.0)


def _tally(picks: list[str | None]) -> dict[str | None, int]:
    counts: dict[str | None, int] = {}
    for pick in picks:
        counts[pick] = counts.get(pick, 0) + 1
    return counts


def test_same_seed_gives_the_same_picks():
    profiles = {p.route: p for p in (_proven_strong(), _proven_weak(), _candidate())}
    routes = list(profiles)

    def run(seed: int) -> list[str | None]:
        rng = random.Random(seed)
        return [choose_route(profiles, routes, now=0.0, rng=rng) for _ in range(200)]

    assert run(7) == run(7)


def test_clearly_better_proven_route_wins_most_draws():
    profiles = {p.route: p for p in (_proven_strong(), _proven_weak())}
    rng = random.Random(1)
    picks = [
        choose_route(profiles, ["node-a:strong", "node-b:weak"], now=0.0, rng=rng)
        for _ in range(1000)
    ]
    assert _tally(picks)["node-a:strong"] > 900


def test_explore_share_sends_about_five_percent_to_probation():
    profiles = {p.route: p for p in (_proven_strong(), _candidate())}
    rng = random.Random(3)
    picks = [
        choose_route(profiles, ["node-a:strong", "node-c:new"], now=0.0, rng=rng)
        for _ in range(4000)
    ]
    share = _tally(picks)["node-c:new"] / 4000
    assert EXPLORE_SHARE == 0.05
    assert 0.03 < share < 0.07


def test_zero_explore_share_never_picks_a_candidate_when_one_is_proven():
    profiles = {p.route: p for p in (_proven_strong(), _candidate())}
    rng = random.Random(5)
    picks = [
        choose_route(profiles, ["node-a:strong", "node-c:new"], now=0.0, rng=rng, explore_share=0.0)
        for _ in range(500)
    ]
    assert set(picks) == {"node-a:strong"}


def test_without_a_proven_route_a_candidate_is_picked():
    profiles = {_candidate().route: _candidate()}
    rng = random.Random(9)
    assert choose_route(profiles, ["node-c:new"], now=0.0, rng=rng) == "node-c:new"


def test_unseen_route_counts_as_a_candidate():
    rng = random.Random(11)
    assert choose_route({}, ["node-z:fresh"], now=0.0, rng=rng) == "node-z:fresh"


def test_degraded_route_still_takes_weighted_traffic():
    degraded = _profile("node-d:slipping", Phase.DEGRADED, 2.0, 20.0)
    profiles = {degraded.route: degraded}
    rng = random.Random(13)
    assert choose_route(profiles, [degraded.route], now=0.0, rng=rng) == degraded.route


def test_empty_candidates_return_none():
    rng = random.Random(0)
    assert choose_route({}, [], now=0.0, rng=rng) is None
