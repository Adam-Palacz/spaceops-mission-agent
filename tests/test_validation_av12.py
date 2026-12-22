"""AV1.2 official metrics and the baseline hook."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from evals.official_metrics import (
    OFFICIAL_OPSSAT_TEST_SEGMENTS,
    MetricError,
    esa_adb_conventions,
    metrics_from_counts,
    record_baseline_score,
    score_opssat_test_partition,
)

ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_CI_FIXTURE = ROOT / "data" / "telemetry" / "telemetry.ndjson"


def test_toy_confusion_matches_the_hand_computed_seven_metrics() -> None:
    before = hashlib.sha256(SYNTHETIC_CI_FIXTURE.read_bytes()).hexdigest()
    scores = metrics_from_counts(tp=2, fp=1, tn=3, fn=1)
    assert scores["accuracy"] == pytest.approx(5 / 7)
    assert scores["precision"] == pytest.approx(2 / 3)
    assert scores["recall"] == pytest.approx(2 / 3)
    assert scores["f1"] == pytest.approx(2 / 3)
    assert scores["f0.5"] == pytest.approx(2 / 3)
    assert scores["f2"] == pytest.approx(2 / 3)
    assert scores["mcc"] == pytest.approx(5 / 12)
    assert hashlib.sha256(SYNTHETIC_CI_FIXTURE.read_bytes()).hexdigest() == before


def test_opssat_official_score_rejects_any_partition_except_529_test_segments() -> None:
    with pytest.raises(MetricError, match="529-segment test partition"):
        score_opssat_test_partition([True, False], [True, False])
    y_true = [False] * OFFICIAL_OPSSAT_TEST_SEGMENTS
    y_pred = [False] * OFFICIAL_OPSSAT_TEST_SEGMENTS
    scores = score_opssat_test_partition(y_true, y_pred)
    assert scores["accuracy"] == 1.0
    assert scores["mcc"] == 0.0


def test_esa_conventions_keep_rare_nominal_and_drop_telecommands() -> None:
    labels = ["anomaly", "rare_nominal", "nominal", "telecommand", "anomaly"]
    predictions = [True, True, False, True, False]
    both = esa_adb_conventions(labels, predictions)
    upstream = both["upstream_rare_nominal_as_anomaly"]
    separated = both["spaceops_separated"]
    assert upstream["precision"] == pytest.approx(1.0)
    assert upstream["recall"] == pytest.approx(2 / 3)
    assert separated["precision"] == pytest.approx(0.5)
    assert separated["recall"] == pytest.approx(0.5)
    assert separated["f0.5"] == pytest.approx(0.5)


def test_detector_result_without_a_metric_name_is_rejected(tmp_path: Path) -> None:
    results = tmp_path / "scores.jsonl"
    with pytest.raises(MetricError, match="named official metric"):
        record_baseline_score(
            experiment_id="opssat-ad-published-train-flag",
            code_revision="av1.1-opssat-ad",
            metric_name="invented_score",
            value=1.0,
            results_path=results,
        )
    with pytest.raises(ValueError, match="metric_name"):
        record_baseline_score(
            experiment_id="opssat-ad-published-train-flag",
            code_revision="av1.1-opssat-ad",
            metric_name=" ",
            value=1.0,
            results_path=results,
        )
    assert not results.exists()
    with pytest.raises(MetricError, match="official registry revision"):
        record_baseline_score(
            experiment_id="opssat-ad-published-train-flag",
            code_revision="av2-handcrafted",
            metric_name="f1",
            value=2 / 3,
            results_path=results,
        )
    recorded = record_baseline_score(
        experiment_id="opssat-ad-published-train-flag",
        code_revision="av1.1-opssat-ad",
        metric_name="f1",
        value=2 / 3,
        results_path=results,
    )
    assert json.loads(results.read_text(encoding="utf-8")) == recorded
    assert recorded["tracking"] == "registry"
    assert recorded["mlflow_required"] is False
    assert recorded["samples_logged"] is False
    assert recorded["partition"] == "test"
