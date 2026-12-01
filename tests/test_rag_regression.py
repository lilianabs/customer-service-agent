"""The pass/fail rule of the product questions regression check. No AWS calls."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "rag"))

from regression import compare_to_baseline

BASELINE = {"faithfulness": 0.90, "answer_relevancy": 0.80, "context_recall": 1.00, "factual_correctness": 0.70}


def test_same_scores_pass():
    _, failed = compare_to_baseline(dict(BASELINE), BASELINE, max_drop=0.05)
    assert failed == []


def test_small_drop_within_limit_passes():
    current = {**BASELINE, "faithfulness": 0.86}  # drop of 0.04
    _, failed = compare_to_baseline(current, BASELINE, max_drop=0.05)
    assert failed == []


def test_drop_beyond_limit_fails_only_that_metric():
    current = {**BASELINE, "factual_correctness": 0.60}  # drop of 0.10
    _, failed = compare_to_baseline(current, BASELINE, max_drop=0.05)
    assert [check.name for check in failed] == ["factual_correctness"]


def test_improvement_never_fails():
    current = {**BASELINE, "answer_relevancy": 0.99}
    _, failed = compare_to_baseline(current, BASELINE, max_drop=0.0)
    assert failed == []


def test_missing_metric_is_an_error():
    current = {k: v for k, v in BASELINE.items() if k != "context_recall"}
    with pytest.raises(ValueError, match="context_recall"):
        compare_to_baseline(current, BASELINE, max_drop=0.05)
