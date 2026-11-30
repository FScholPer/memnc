"""Settings rejects values the mesh cannot run with (one valid, one invalid each)."""

from __future__ import annotations

import logging
from typing import get_args

import pytest
from pydantic import ValidationError

from memnc.config import Settings
from memnc.harnesses import _REGISTRY, known_harnesses


def test_kv_replicas_accepts_1_and_3_and_rejects_2():
    assert Settings(nats_kv_replicas=1).nats_kv_replicas == 1
    assert Settings(nats_kv_replicas=3).nats_kv_replicas == 3
    with pytest.raises(ValidationError):
        Settings(nats_kv_replicas=2)


def test_kv_replicas_from_environment_string(monkeypatch):
    monkeypatch.setenv("NATS_KV_REPLICAS", "3")
    assert Settings().nats_kv_replicas == 3


def test_claim_poll_must_be_positive():
    assert Settings(claim_poll_s=0.5).claim_poll_s == 0.5
    with pytest.raises(ValidationError):
        Settings(claim_poll_s=0)


def test_claim_synergy_min_ratio_is_a_fraction():
    assert Settings(claim_synergy_min_ratio=0.5).claim_synergy_min_ratio == 0.5
    with pytest.raises(ValidationError):
        Settings(claim_synergy_min_ratio=1.5)


def test_log_level_is_a_standard_name_and_case_insensitive():
    assert Settings(log_level="debug").log_level == "DEBUG"
    with pytest.raises(ValidationError):
        Settings(log_level="LOUD")


def test_harness_coder_accepts_a_registered_name():
    assert Settings(harness_coder="pi").harness_coder == "pi"
    with pytest.raises(ValidationError):
        Settings(harness_coder="no-such-harness")


def test_harness_coder_choices_match_the_registry():
    choices = get_args(Settings.model_fields["harness_coder"].annotation)
    known_harnesses()  # imports the built-in harness modules, which register
    # Other tests register fake harnesses at runtime; only built-ins count here.
    builtin = {
        name for name, cls in _REGISTRY.items() if cls.__module__.startswith("memnc.harnesses.")
    }
    assert set(choices) == builtin


def test_claim_ttl_must_outlive_a_critic_step_plus_grace():
    settings = Settings(claim_ttl_s=300, critic_timeout_s=180, orchestrator_grace_s=30)
    assert settings.claim_ttl_s == 300
    with pytest.raises(ValidationError):
        Settings(claim_ttl_s=210, critic_timeout_s=180, orchestrator_grace_s=30)


def test_default_claim_ttl_satisfies_the_invariant():
    settings = Settings()
    assert settings.claim_ttl_s > settings.critic_timeout_s + settings.orchestrator_grace_s


def test_log_level_accepts_the_stdlib_names_including_aliases():
    # WARN and FATAL were accepted by setup_logging before the Literal existed.
    for name in ("WARN", "FATAL", "NOTSET"):
        assert Settings(log_level=name).log_level == name
    assert set(get_args(Settings.model_fields["log_level"].annotation)) == set(
        logging.getLevelNamesMapping()
    )
