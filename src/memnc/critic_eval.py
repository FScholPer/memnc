"""Measurement of critic quality (roadmap #4).

A critic's worth is not "approved or rejected" but *how often its verdict
matches an independent ground truth*. This module carries a small corpus of
locally collected evidence cases (real bugs seen in this workspace) and a
pure-score runner that measures a critic against it.

Metrics (binary classification, per case):

    approved=1 rejected=0 predictor, truth from the case's ``labelled``:

      true  positive  = predictor says reject & truth says reject
      false positive  = predictor says reject & truth says approve
      false negative  = predictor says approve & truth says reject

    precision = TP / (TP + FP)   (of the rejections it flags, how many were
                                  real defects)
    recall    = TP / (TP + FN)   (of the real defects, how many it caught)
    f1        = 2*P*R / (P + R)

Pure + fully offline: the corpus is JSON under ``local/critic-eval-cases.json``,
the runner never calls a model. Callers feed it a wrapped critic verdict.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path


class CriticEvalError(RuntimeError):
    """Raised for malformed corpus files or bad inputs."""


@dataclass
class EvalMetrics:
    """Precision / recall / F1 over a labelled eval set."""

    n: int
    tp: int
    fp: int
    fn: int

    @property
    def precision(self) -> float:
        denom = self.tp + self.fp
        return self.tp / denom if denom else 0.0

    @property
    def recall(self) -> float:
        denom = self.tp + self.fn
        return self.tp / denom if denom else 0.0

    @property
    def f1(self) -> float:
        p, r = self.precision, self.recall
        denom = p + r
        return 2 * p * r / denom if denom else 0.0


#: Namespaced under local/ so the evaluator corpus never leaks into the
#: packaged library (repo keeps ``local/`` gitignored).
DEFAULT_CORPUS = Path("local/critic-eval-cases.json")


def score_critic(cases: list[dict], predict_reject: Callable[[dict], bool]) -> EvalMetrics:
    """Score a critic against a case list.

    ``predict_reject(case) -> bool`` is the critic wrapper: True means the
    critic flags the case as a defect (rejects the coder's output). Matching
    the roadmap, a case's own ``labelled`` field is the ground truth for
    whether a defect truly exists.
    """
    tp = fp = fn = 0
    for case in cases:
        labelled = case.get("labelled")
        if labelled is None:
            raise CriticEvalError(f"case has no 'labelled' truth: {case.get('id', '?')}")
        predicted = bool(predict_reject(case))
        if predicted and labelled:
            tp += 1
        elif predicted and not labelled:
            fp += 1
        elif not predicted and labelled:
            fn += 1
    return EvalMetrics(n=len(cases), tp=tp, fp=fp, fn=fn)


def load_corpus(path: str | Path = DEFAULT_CORPUS) -> list[dict]:
    """Load the eval cases; a JSON list of case dicts is required."""
    p = Path(path)
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise CriticEvalError(f"corpus not found: {p}") from None
    except json.JSONDecodeError as exc:
        raise CriticEvalError(f"corpus is not valid JSON: {p}: {exc}") from None
    if not isinstance(raw, list):
        raise CriticEvalError(f"corpus must be a JSON list, got {type(raw).__name__}")
    return raw