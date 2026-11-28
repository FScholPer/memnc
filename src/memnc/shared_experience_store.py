"""Shared experience store with cross-node visibility via a sync mirror contract.

The wrapper does NOT talk to a live NATS client. ``nc`` is a synchronous
publish/get interface (a stub in tests, or a thin adapter in production);
the nats.py JetStream KV integration (``js.create_key_value`` /
``await kv.put`` / ``await kv.get``) is a documented follow-up, deliberately
not wired here.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from memnc.experience_store import Bullet, ExperienceStore

logger = logging.getLogger(__name__)

# Deterministic NATS KV prefix for all shared-experience keys.
_NATS_PREFIX = "memnc.exp:"

# JetStream KV keys allow only [a-zA-Z0-9-_/.=]; the module's mirror prefix
# uses ":" which nats-py rejects (nats.js.errors.InvalidKeyError). Map every
# disallowed char consistently so publish and read use the same physical key.
_KV_KEY_ALLOWED = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_/.")

_KV_KEY_TRANSLATION = str.maketrans({c: "_" for c in set(range(256)) - set(map(ord, _KV_KEY_ALLOWED)) if chr(c).isprintable()})


class _DataEntry:
    """Minimal mirror-entry wrapper exposing ``.data``/``.value`` bytes.

    Bridges the module's ``msg.data`` mirror contract (see ``read_shared_view``)
    and nats-py's native ``KeyValueEntry.value`` so callers never touch the
    raw jetstream entry object directly.
    """

    __slots__ = ("data", "value")

    def __init__(self, payload: bytes | None) -> None:
        payload = payload or b"null"
        self.data = payload
        self.value = payload


class SharedExperienceStore:
    """Wraps an ExperienceStore and mirrors its state to a shared mirror.

    ``nc`` is a synchronous object exposing ``publish(key, payload)`` and
    ``get(key, timeout)`` — the exact contract used here.  Pass ``None`` for
    a no-op stub that degrades to the local store only.  All nodes that share
    the same mirror can observe the shared experience via
    :meth:`read_shared_view`, which falls back to the local store when the
    mirror is unavailable or the key is absent/corrupt.

    Note: this is NOT an atomic NATS KV write. The mirror contract is
    best-effort single-key snapshots; the nats.py JetStream KV integration is
    a separate follow-up (see module docstring).
    """

    def __init__(
        self,
        nc: Any,          # nats.aio.Client (or None for a no-op stub)
        store: ExperienceStore | None = None,
        prefix: str = _NATS_PREFIX,
    ) -> None:
        self._nc = nc
        self._store = store or ExperienceStore()
        self._prefix = prefix

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def deposit_observation_to_shared(
        self,
        topic: str,
        text: str,
        source: str = "",
    ) -> None:
        """Append *text* to *topic* in the local store and mirror it to NATS KV.

        The NATS key is ``<prefix>topic`` and the value is a JSON-encoded list
        of all bullets for that topic (id, text, source).
        """
        self._store.append(topic, text, source=source)
        if self._nc is None:
            return

        # Read back the full topic snapshot after the append.
        bullets = self._store.topic(topic)
        payload = json.dumps(
            [
                {
                    "id": b.id,
                    "topic": b.topic,
                    "text": b.text,
                    "source": b.source,
                }
                for b in bullets
            ],
            ensure_ascii=False,
        )
        key = f"{self._prefix}{topic}"
        try:
            self._nc.publish(key, payload.encode("utf-8"))
        except Exception as exc:  # pragma: no cover
            logger.warning("NATS publish failed for %s: %s", key, exc)

    def read_shared_view(self, topic: str) -> list[Bullet]:
        """Return the latest bullets for *topic* from the NATS KV store.

        Falls back to the local store when NATS is unavailable or the key has
        not yet been written by another node.
        """
        if self._nc is None:
            return self._store.topic(topic)

        key = f"{self._prefix}{topic}"
        try:
            msg = self._nc.get(key, timeout=1.0)
        except Exception:  # pragma: no cover — NATS may not have the key yet
            return self._store.topic(topic)

        if msg is None or not msg.data:
            return self._store.topic(topic)

        try:
            data = json.loads(msg.data.decode("utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            return self._store.topic(topic)

        bullets: list[Bullet] = []
        for item in data:
            bullets.append(
                Bullet(
                    id=item["id"],
                    topic=item.get("topic", topic),
                    text=item["text"],
                    source=item.get("source", ""),
                )
            )
        return bullets

    @property
    def store(self) -> ExperienceStore:
        """The underlying local ExperienceStore."""
        return self._store


class NatsKvMirror:
    """A real async-NATS JetStream KV mirror that satisfies the sync contract.

    ``SharedExperienceStore`` expects a synchronous ``publish(key, payload)`` /
    ``get(key, timeout)`` object.  This adapter fulfils that contract by driving
    a real ``nats.aio`` client and a JetStream Key-Value store from a single
    dedicated event loop, so the module's ``nc=...`` mirror path runs against a
    live NATS instead of a fake/stub.  The bucket is created if missing.

    Deprecated/advisory caller note: this is the production wiring that the
    module docstring originally left as a follow-up.

    Usage::

        settings = Settings()
        nc = await nats.connect(settings.nats_servers, token=settings.nats_token)
        mirror = NatsKvMirror.from_connection(nc, bucket="experience", object_nc=...)
        store = SharedExperienceStore(nc=mirror)
    """

    def __init__(self, nc: Any, js: Any, kv: Any) -> None:
        import asyncio

        self._nc = nc
        self._js = js
        self._kv = kv
        # nats.aio.Client has no ``_loop`` attribute (only a ``_read_loop``
        # thread), so capture the *currently running* loop.  Async callers go
        # through ``create()``, which runs inside the connection's loop, so
        # this is that loop; sync callers from another thread then hand their
        # work to it via ``run_coroutine_threadsafe``.
        try:
            self._loop = asyncio.get_running_loop()
        except RuntimeError:
            self._loop = None

    @classmethod
    async def create(
        cls,
        nc: Any,
        bucket: str = "experience",
        *,
        prefix: str = _NATS_PREFIX,
    ) -> NatsKvMirror:
        """Build a mirror bound to a real JetStream Key-Value bucket."""
        js = nc.jetstream()
        try:
            kv = await js.key_value(bucket)
        except Exception:
            kv = await js.create_key_value(bucket=bucket)
        return cls(nc=nc, js=js, kv=kv)

    # -- async core (native, directly testable on a running loop) ------------

    @staticmethod
    def _norm_key(key: str) -> str:
        """Translate a module key (e.g. ``memnc.exp:p2check``) into a
        JetStream-KV-safe physical key by replacing disallowed chars."""
        return key.translate(_KV_KEY_TRANSLATION)

    async def apublish(self, key: str, payload: bytes) -> None:
        """Async write of a raw payload to a KV key."""
        await self._kv.put(self._norm_key(key), payload)

    async def aget(self, key: str) -> Any:
        """Read one key, or ``None`` when the key does not exist.

        Returns a thin wrapper exposing ``.data`` (bytes) and ``.value``
        (bytes) so the result satisfies both the module's ``msg.data`` mirror
        contract and nats-py's native ``entry.value`` attribute.
        """
        try:
            entry = await self._kv.get(self._norm_key(key))
        except Exception:
            return None
        return _DataEntry(entry.value)

    # -- sync-contract surface used by SharedExperienceStore -----------------

    def publish(self, key: str, payload: bytes) -> None:
        """Synchronous publish for callers outside an event loop."""
        self._run(self.apublish(key, payload))

    def get(self, key: str, timeout: float = 1.0) -> Any:
        """Synchronous get; ``None`` when the key is absent."""
        return self._run(self.aget(key))

    def _run(self, coro) -> Any:
        """Run one coroutine on the connection's event loop from sync world.

        Must be called from *outside* that loop (e.g. a plain function /
        thread).  Calling it from inside the running event loop would deadlock
        (the ``.result()`` blocks the very loop that must execute ``coro``);
        async callers should use :meth:`apublish` / :meth:`aget` directly.
        """
        import asyncio

        loop = self._loop or asyncio.get_event_loop()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result()


def deposit_observation_to_shared(
    nc: Any,
    topic: str,
    text: str,
    source: str = "",
    prefix: str = _NATS_PREFIX,
) -> None:
    """Convenience function that creates a temporary SharedExperienceStore
    and deposits one observation.

    Useful when you only need to push a single bullet without keeping the
    store object around.
    """
    sess = SharedExperienceStore(nc=nc, prefix=prefix)
    sess.deposit_observation_to_shared(topic, text, source=source)


def read_shared_view(
    nc: Any,
    topic: str,
    local_store: ExperienceStore | None = None,
    prefix: str = _NATS_PREFIX,
) -> list[Bullet]:
    """Convenience function that reads the shared view for *topic*.

    Falls back to *local_store* when NATS is unavailable.
    """
    sess = SharedExperienceStore(nc=nc, store=local_store, prefix=prefix)
    return sess.read_shared_view(topic)
