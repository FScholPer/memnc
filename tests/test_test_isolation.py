"""The autouse fixture in conftest.py keeps host and checkout state out of Settings."""

from __future__ import annotations

from memnc.config import Settings


def test_node_name_is_pinned_not_the_hostname():
    assert Settings().node_name == "test-node"


def test_a_checkout_env_file_is_not_read(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("MODEL_CODER=from-dotenv\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert Settings().model_coder != "from-dotenv"
