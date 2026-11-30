"""T6.8 storage: capacity profiles persisted per node:model route in the KV."""

from __future__ import annotations

from nats.js.errors import KeyNotFoundError
from test_m11_claim import FakeKV

from memnc.bus import Bus
from memnc.capacity import Phase, Profile, new_profile, record
from memnc.config import Settings
from memnc.schema import capacity_key


def _bus() -> Bus:
    bus = Bus(Settings())
    bus.kv = FakeKV()  # type: ignore[assignment]
    return bus


def test_capacity_key_is_kv_safe():
    assert capacity_key("node-a:qwen3:8b") == "capacity.node-a_qwen3_8b"
    assert capacity_key("n1:hf.co/nvidia/x:latest") == "capacity.n1_hf.co_nvidia_x_latest"


async def test_get_capacity_is_none_when_never_recorded():
    bus = _bus()
    assert await bus.get_capacity("node-a:qwen") is None


async def test_record_then_get_round_trips_the_profile():
    bus = _bus()
    profile = record(new_profile("node-a:qwen", now=10.0), ok=True, now=20.0)
    await bus.record_capacity("node-a:qwen", profile)
    fetched = await bus.get_capacity("node-a:qwen")
    assert fetched == profile
    assert isinstance(fetched.phase, Phase)


async def test_round_trip_keeps_a_proven_phase():
    bus = _bus()
    proven = Profile(
        route="node-a:qwen",
        phase=Phase.PROVEN,
        seen=20,
        trials=20.0,
        successes=18.5,
        updated_at=3.0,
    )
    await bus.record_capacity(proven.route, proven)
    assert await bus.get_capacity(proven.route) == proven


async def test_list_capacity_returns_only_capacity_keys_sorted_by_route():
    bus = _bus()
    await bus.record_capacity("node-b:qwen", new_profile("node-b:qwen", 0.0))
    await bus.record_capacity("node-a:qwen", new_profile("node-a:qwen", 0.0))
    await bus.kv.put("model_rep.qwen", b"{}")
    listed = await bus.list_capacity()
    assert [p.route for p in listed] == ["node-a:qwen", "node-b:qwen"]


async def test_list_capacity_empty_bucket():
    assert await _bus().list_capacity() == []


async def test_missing_key_not_found_error_reads_as_none():
    class MissingKV(FakeKV):
        async def get(self, key):
            raise KeyNotFoundError()

    bus = _bus()
    bus.kv = MissingKV()  # type: ignore[assignment]
    assert await bus.get_capacity("node-a:qwen") is None
