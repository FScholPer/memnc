"""Roadmap #4: critic quality metrics over a labelled corpus."""

from __future__ import annotations

import json

import pytest

from memnc.critic_eval import (
    DEFAULT_CORPUS,
    CriticEvalError,
    load_corpus,
    score_critic,
)


# A critic that flags every case as a defect.
def _PESSIMIST(case):
    return True
# A critic that clears every case.
def _OPTIMIST(case):
    return False


def _cases():
    return [
        {"id": "tp", "labelled": True},
        {"id": "fp", "labelled": False},
    ]


def test_load_corpus_reads_list(tmp_path):
    p = tmp_path / "cases.json"
    p.write_text(json.dumps([{"id": "a", "labelled": True}]))
    assert load_corpus(p) == [{"id": "a", "labelled": True}]


def test_load_corpus_missing_raises(tmp_path):
    with pytest.raises(CriticEvalError):
        load_corpus(tmp_path / "missing.json")


def test_load_corpus_bad_json_raises(tmp_path):
    p = tmp_path / "bad.json"
    p.write_text("{ not json")
    with pytest.raises(CriticEvalError):
        load_corpus(p)


def test_load_corpus_wrong_shape_raises(tmp_path):
    p = tmp_path / "obj.json"
    p.write_text(json.dumps({"a": 1}))
    with pytest.raises(CriticEvalError):
        load_corpus(p)


def test_perfect_tp_counts():
    m = score_critic([{"labelled": True}, {"labelled": True}], _PESSIMIST)
    assert m.tp == 2 and m.fp == 0 and m.fn == 0
    assert m.precision == 1.0 and m.recall == 1.0 and m.f1 == 1.0


def test_false_positive_costs_precision():
    m = score_critic(_cases(), _PESSIMIST)
    assert m.tp == 1 and m.fp == 1 and m.fn == 0
    assert m.precision == 0.5 and m.recall == 1.0
    assert abs(m.f1 - (2 * 0.5 * 1.0) / 1.5) < 1e-9


def test_false_negative_costs_recall():
    m = score_critic(_cases(), _OPTIMIST)
    assert m.tp == 0 and m.fp == 0 and m.fn == 1
    assert m.precision == 0.0 and m.recall == 0.0 and m.f1 == 0.0


def test_case_without_labelled_raises():
    with pytest.raises(CriticEvalError):
        score_critic([{"id": "no-truth"}], _PESSIMIST)


def test_default_corpus_path_is_namespaced():
    assert str(DEFAULT_CORPUS) == "local/critic-eval-cases.json"