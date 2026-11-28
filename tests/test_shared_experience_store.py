"""Tests for cross-node shared experience-store deposit and read operations.

Verifies that deterministic merge is preserved when multiple nodes deposit
into and read from the same file-backed store (roadmap 15.3 item 5 gap).
"""

from __future__ import annotations

import json
from pathlib import Path

from memnc.experience_store import Bullet, ExperienceStore


def _write_store(path: Path, bullets: list[Bullet]) -> None:
    """Helper to write bullets as JSON to a file (simulates node save)."""
    path.write_text(
        json.dumps([b.to_dict() for b in bullets], indent=2) + "\n",
        encoding="utf-8",
    )


def _read_store(path: Path) -> ExperienceStore:
    """Helper to load bullets from a file (simulates node load)."""
    return ExperienceStore(path).load()


# -- deposit operations -----------------------------------------------------


def test_node_a_deposits_then_node_b_reads_same_file(tmp_path):
    """Node A deposits, Node B reads the same backing file and sees the data."""
    path = tmp_path / "shared.json"
    bullets_a = [Bullet(id="arm-1", topic="arm", text="detail from node-a")]
    _write_store(path, bullets_a)

    store_b = _read_store(path)
    assert len(store_b.topic("arm")) == 1
    assert store_b.topic("arm")[0].text == "detail from node-a"


def test_node_b_deposits_on_top_of_existing(tmp_path):
    """Node B merges new bullets into the same topic; deterministic merge."""
    path = tmp_path / "shared.json"
    bullets_a = [Bullet(id="arm-1", topic="arm", text="existing detail")]
    _write_store(path, bullets_a)

    store_b = _read_store(path)
    report = store_b.merge("arm", ["new detail from node-b"])
    # Only the new text is added; existing bullet was already present
    assert len(report.added) == 1
    texts = [b.text for b in store_b.topic("arm")]
    assert "existing detail" in texts
    assert "new detail from node-b" in texts


def test_node_a_then_node_b_merge_deterministic(tmp_path):
    """Two nodes merge the same new bullets; result must be identical."""
    path = tmp_path / "shared.json"
    bullets_a = [Bullet(id="arm-1", topic="arm", text="existing detail")]
    _write_store(path, bullets_a)

    store_b = _read_store(path)
    report_b = store_b.merge("arm", ["new detail"])

    # Re-read from file and merge again with same input
    store_c = _read_store(path)
    report_c = store_c.merge("arm", ["new detail"])

    assert report_b.added == report_c.added  # deterministic same input
    assert len(store_b.topic("arm")) == len(store_c.topic("arm"))
    assert [b.text for b in store_b.topic("arm")] == [
        b.text for b in store_c.topic("arm")
    ]


# -- read operations --------------------------------------------------------


def test_node_a_reads_topic_then_node_b_reads_same(tmp_path):
    """Both nodes read the same topic and get identical results."""
    path = tmp_path / "shared.json"
    bullets = [
        Bullet(id="arm-1", topic="arm", text="detail one"),
        Bullet(id="arm-2", topic="arm", text="detail two"),
        Bullet(id="other-1", topic="other", text="other detail"),
    ]
    _write_store(path, bullets)

    store_a = _read_store(path)
    store_b = _read_store(path)

    assert [b.text for b in store_a.topic("arm")] == [
        b.text for b in store_b.topic("arm")
    ]
    assert len(store_a.topic("arm")) == 2
    assert len(store_b.topic("other")) == 1


def test_node_reads_empty_topic_returns_empty_list(tmp_path):
    """Reading a topic that doesn't exist returns an empty list."""
    path = tmp_path / "shared.json"
    bullets = [Bullet(id="arm-1", topic="arm", text="detail")]
    _write_store(path, bullets)

    store = _read_store(path)
    assert store.topic("nonexistent") == []


# -- deterministic merge across boundaries ----------------------------------


def test_merge_near_duplicate_preserves_longer_across_nodes(tmp_path):
    """Near-duplicate: longer text wins; verified across node boundary."""
    path = tmp_path / "shared.json"
    # Existing has 8 tokens; new has 7 tokens, sharing 7/8=0.875 overlap >= 0.8
    bullets_a = [
        Bullet(id="arm-1", topic="arm", text="the quick brown fox jumps over the lazy dog")
    ]
    _write_store(path, bullets_a)

    store_b = _read_store(path)
    report = store_b.merge("arm", ["quick brown fox jumps over lazy dog"])

    # Shorter near-duplicate should be dropped (existing longer wins)
    texts = [b.text for b in store_b.topic("arm")]
    assert len(texts) == 1
    assert texts[0] == "the quick brown fox jumps over the lazy dog"
    assert report.duplicates == ["quick brown fox jumps over lazy dog"]


def test_merge_exact_duplicate_across_nodes(tmp_path):
    """Exact duplicate is rejected; existing bullet preserved."""
    path = tmp_path / "shared.json"
    bullets_a = [Bullet(id="arm-1", topic="arm", text="exact match text")]
    _write_store(path, bullets_a)

    store_b = _read_store(path)
    report = store_b.merge("arm", ["exact match text"])

    assert len(store_b.topic("arm")) == 1
    assert report.duplicates == ["exact match text"]
    assert report.added == []


def test_compress_rejects_over_compression_across_nodes(tmp_path):
    """Compress rejects when new list is too short (brevity-bias guard).

    The guard lives in compress(), not merge(): merge() is monotone
    (only near-duplicates are dropped), while compress() is the explicit
    ACE summarization step that must not retire > MAX_PRUNE_RATIO of the
    topic's bullets in one pass.
    """
    path = tmp_path / "shared.json"
    bullets_a = [Bullet(id="arm-1", topic="arm", text=f"detail {i}") for i in range(10)]
    _write_store(path, bullets_a)

    store_b = _read_store(path)
    # 3 bullets < 7 (10 * 0.7), so compress() must reject
    report = store_b.compress("arm", [f"compressed {i}" for i in range(3)])

    assert report.rejected_reason != ""
    texts = [b.text for b in store_b.topic("arm")]
    assert len(texts) == 10  # untouched

    # A compress that keeps enough (>= 70%) is allowed.
    ok = store_b.compress("arm", [f"kept {i}" for i in range(8)])
    assert ok.rejected_reason == ""
    assert len(store_b.topic("arm")) == 8


def test_multi_node_deposit_sequence(tmp_path):
    """Multiple nodes deposit sequentially; all bullets visible."""
    path = tmp_path / "shared.json"

    # Node A deposits
    store_a = ExperienceStore(path)
    store_a.append("arm", "node-a detail")
    store_a.save()

    # Node B reads and deposits
    store_b = _read_store(path)
    store_b.append("arm", "node-b detail")
    store_b.save()

    # Node C reads and verifies both
    store_c = _read_store(path)
    texts = [b.text for b in store_c.topic("arm")]
    assert len(texts) == 2
    assert "node-a detail" in texts
    assert "node-b detail" in texts


def test_multi_node_merge_sequence(tmp_path):
    """Multiple nodes merge sequentially; deterministic results."""
    path = tmp_path / "shared.json"

    # Node A deposits initial bullet
    store_a = ExperienceStore(path)
    store_a.append("arm", "initial detail")
    store_a.save()

    # Node B merges new bullets
    store_b = _read_store(path)
    store_b.merge("arm", ["node-b detail 1", "node-b detail 2"])
    store_b.save()

    # Node C merges more bullets
    store_c = _read_store(path)
    store_c.merge("arm", ["node-c detail"])
    store_c.save()

    # Node D reads and verifies all
    store_d = _read_store(path)
    texts = [b.text for b in store_d.topic("arm")]
    assert len(texts) == 4
    assert "initial detail" in texts
    assert "node-b detail 1" in texts
    assert "node-b detail 2" in texts
    assert "node-c detail" in texts


def test_cross_node_merge_deterministic_same_input(tmp_path):
    """Same merge input from different nodes produces same result."""
    path = tmp_path / "shared.json"

    # Node A deposits initial state
    store_a = ExperienceStore(path)
    store_a.append("arm", "existing detail")
    store_a.save()

    # Node B and C both read and merge same input independently
    store_b = _read_store(path)
    store_b.merge("arm", ["new detail 1", "new detail 2"])
    store_b.save()

    store_c = _read_store(path)
    store_c.merge("arm", ["new detail 1", "new detail 2"])
    store_c.save()

    # Both should have identical state
    texts_b = [b.text for b in store_b.topic("arm")]
    texts_c = [b.text for b in store_c.topic("arm")]
    assert texts_b == texts_c


def test_node_deposit_then_read_roundtrip(tmp_path):
    """Node deposits, another node reads; roundtrip preserves data."""
    path = tmp_path / "shared.json"

    # Node A deposits and saves
    store_a = ExperienceStore(path)
    store_a.append("arm", "deposit text")
    store_a.save()

    # Node B loads and reads
    store_b = _read_store(path)
    texts = [b.text for b in store_b.topic("arm")]
    assert texts == ["deposit text"]


def test_node_deposit_then_merge_roundtrip(tmp_path):
    """Node deposits, another node merges; merge preserves deposit."""
    path = tmp_path / "shared.json"

    # Node A deposits
    store_a = ExperienceStore(path)
    store_a.append("arm", "deposit text")
    store_a.save()

    # Node B reads and merges new bullets
    store_b = _read_store(path)
    store_b.merge("arm", ["merge text"])
    store_b.save()

    # Node C reads and verifies both
    store_c = _read_store(path)
    texts = [b.text for b in store_c.topic("arm")]
    assert len(texts) == 2
    assert "deposit text" in texts
    assert "merge text" in texts


def test_shared_store_no_path_raises_on_save(tmp_path):
    """Store without backing file raises on save."""
    store = ExperienceStore()
    store.append("arm", "detail")
    try:
        store.save()
        raise AssertionError("should have raised")
    except ValueError as e:
        assert "no backing file" in str(e)


def test_shared_store_load_empty_path(tmp_path):
    """Loading from non-existent path returns empty bullets."""
    path = tmp_path / "nonexistent.json"
    store = _read_store(path)
    assert store.bullets == []
