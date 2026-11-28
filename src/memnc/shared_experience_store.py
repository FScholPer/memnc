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
