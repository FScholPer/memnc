"""Integration test: real async-NATS JetStream KV roundtrip (Q3).

Enabled only when MEMNC_TEST_NATS is set.  Uses a throwaway, per-run bucket
so it can never collide with (or read) the production ``experience`` KV.

    docker run -d --rm -p 4223:4222 nats:2-alpine -js
    MEMNC_TEST_NATS=nats://127.0.0.1:4223 pytest -m integration

Two coverage targets, because NatsKvMirror deliberately exposes two surfaces:

1. ``apublish`` / ``aget`` -- the *native async* core, exercised directly on
   the pytest asyncio loop (this is the real async-NATS wiring that P2
   corrects; it is exactly where ctor-time connect + : in the key broke).
2. ``read_shared_view`` -- the *sync* wrapper around that core.  It must be
   called from OUTSIDE the NATS event loop (``_run`` blocks the calling
   thread with ``run_coroutine_threadsafe``), so this part runs in a
   dedicated background-thread event loop, mirroring production where the
   sync store runs in the main thread and NATS lives on its own loop.
"""

from __future__ import annotations

import json
import os
import threading
import uuid

import nats
import pytest

from memnc.shared_experience_store import NatsKvMirror, SharedExperienceStore

NATS_URL = os.environ.get("MEMNC_TEST_NATS")

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not NATS_URL, reason="MEMNC_TEST_NATS not set"),
]


async def _connect(bucket: str):
    nc = await nats.connect(NATS_URL)
    mirror = await NatsKvMirror.create(nc, bucket=bucket)
    return nc, mirror


async def _cleanup(nc, mirror, bucket):
    js = mirror._js
    try:
        await js.delete_stream(bucket)  # delete the KV-backed stream too
        await js.delete_key_value(bucket)
    except Exception:  # noqa: BLE001 - best effort
        pass
    await nc.close()


@pytest.mark.asyncio
async def test_nats_kv_mirror_real_roundtrip_native_async():
    """Direct async core over a real JetStream KV bucket."""
    bucket = f"exp_test_{uuid.uuid4().hex[:8]}"
    nc, mirror = await _connect(bucket)
    try:
        # key must survive the ':' -> '_' normalisation and be readable back
        key = "memnc.exp:p2check"
        payload = b'["real-nats"]'
        await mirror.apublish(key, payload)
        got = await mirror.aget(key)
        assert got is not None
        assert got.value == payload
        assert got.data == payload
        # also confirms the physical key did not collide with a literal ':'
        # (nats-py raises InvalidKeyError on such a put -- P2 regression)
    finally:
        await _cleanup(nc, mirror, bucket)


def _sync_probe(bucket: str):
    """Run the sync ExperienceStore contract on its own NATS loop thread.

    Returns the parsed view.  Blocking here is safe: this thread is NOT the
    loop on which NATS is connected, so the mirror's sync wrapper may block.
    """
    asyncio = __import__("asyncio")

    loop = asyncio.new_event_loop()
    result = {}

    def run():
        asyncio.set_event_loop(loop)
        loop.run_forever()

    t = threading.Thread(target=run, daemon=True)
    t.start()
    try:
        nc, mirror = asyncio.run_coroutine_threadsafe(
            _connect(bucket), loop
        ).result(timeout=20)
        try:
            # sync publish then sync read through the SAME non-loop thread;
            # payload must match read_shared_view's Bullet schema
            payload = json.dumps(
                [{"id": "real-nats", "text": "real-nats", "source": "test"}]
            ).encode()
            mirror.publish("memnc.exp:p2check", payload)
            local = SharedExperienceStore(nc=mirror)
            view = local.read_shared_view("p2check")
            result["view"] = view
        finally:
            asyncio.run_coroutine_threadsafe(_cleanup(nc, mirror, bucket), loop).result(
                timeout=20
            )
    finally:
        loop.call_soon_threadsafe(loop.stop)
        t.join(timeout=10)
    return result


def test_read_shared_view_sync_contract_over_real_nats():
    """Sync mirror contract from OUTSIDE the NATS loop (production pattern).

    Guards the P2/P3 pitfall: calling ``read_shared_view`` from the same loop
    that owns the NATS connection deadlocks, because the sync wrapper blocks
    on ``run_coroutine_threadsafe`` against a loop that is busy in this call.
    """
    bucket = f"exp_test_{uuid.uuid4().hex[:8]}"
    res = _sync_probe(bucket)
    view = res.get("view")
    assert isinstance(view, list) and len(view) == 1
    assert view[0].text == "real-nats"
    assert view[0].source == "test"
    assert view[0].topic == "p2check"