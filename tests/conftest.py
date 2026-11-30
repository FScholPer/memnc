"""Test isolation: host and checkout state must not leak into Settings."""

from __future__ import annotations

import os

import pytest

from memnc.config import Settings, get_settings

PINNED_NODE_NAME = "test-node"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch):
    """Pin the node name, drop mesh env vars and never read a checkout .env."""
    field_envs = {name.upper() for name in Settings.model_fields}
    for var in list(os.environ):
        if var.upper() in field_envs:
            monkeypatch.delenv(var)
    monkeypatch.setenv("NODE_NAME", PINNED_NODE_NAME)
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()
