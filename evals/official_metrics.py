"""Official detector metrics and the baseline hook (AV1.2).

OPSSAT-AD scores use the seven comparison metrics from Ruszczak, Kotowski,
Evans, and Nalepa, Scientific Data 12 (2025), DOI 10.1038/s41597-025-05035-3:
accuracy, precision, recall, F1, F0.5, F2, and Matthews correlation. They are
defined on the published 529-segment test partition only.

ESA-ADB, Zenodo 10.5281/zenodo.12528696, is reported twice. The upstream
algorithm runner treats a rare nominal event as an anomaly. SpaceOps keeps
that event separate and does not treat a telecommand as a label. The registry
file from AV1.1 is the record. This module does not open a tracking server
and does not log sample values.
"""

from __future__ import annotations

import json
import math
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from apps.mission_data.experiments import require_reported_run
from apps.mission_data.provenance import require_non_blank

OFFICIAL_OPSSAT_TEST_SEGMENTS = 529
OPSSAT_AD_METRICS: tuple[str, ...] = (
    "accuracy",
    "precision",
    "recall",
    "f1",
    "f0.5",
    "f2",
    "mcc",
)
ESA_ADB_METRICS: tuple[str, ...] = (
    "esa_upstream_precision",
    "esa_upstream_recall",
    "esa_upstream_f0.5",
    "esa_separated_precision",
    "esa_separated_recall",
    "esa_separated_f0.5",
)
OFFICIAL_METRIC_NAMES = frozenset(OPSSAT_AD_METRICS + ESA_ADB_METRICS)


class MetricError(ValueError):
    """A score breaks the official partition or the named-metric hook."""


def metrics_from_counts(*, tp: int, fp: int, tn: int, fn: int) -> dict[str, float]:
    """Return the seven OPSSAT-AD metrics from a confusion pattern."""
    for name, count in (("tp", tp), ("fp", fp), ("tn", tn), ("fn", fn)):
        if count < 0:
            raise MetricError(f"{name} cannot be negative")
    total = tp + fp + tn + fn
    if total == 0:
        raise MetricError("a confusion pattern needs at least one segment")
    precision = _ratio(tp, tp + fp)
    recall = _ratio(tp, tp + fn)
    return {
        "accuracy": (tp + tn) / total,
        "precision": precision,
        "recall": recall,
        "f1": _fbeta(precision, recall, 1.0),
        "f0.5": _fbeta(precision, recall, 0.5),
        "f2": _fbeta(precision, recall, 2.0),
        "mcc": _mcc(tp, fp, tn, fn),
    }


def score_opssat_test_partition(
    y_true: Sequence[bool], y_pred: Sequence[bool]
) -> dict[str, float]:
    """Score one boolean test partition. Any other length is refused."""
    if len(y_true) != OFFICIAL_OPSSAT_TEST_SEGMENTS:
        raise MetricError(
            "OPSSAT-AD official metrics use the 529-segment test partition only"
        )
    if len(y_pred) != OFFICIAL_OPSSAT_TEST_SEGMENTS:
        raise MetricError(
            "OPSSAT-AD official metrics use the 529-segment test partition only"
        )
    return metrics_from_counts(**confusion_counts(y_true, y_pred))


def confusion_counts(y_true: Sequence[bool], y_pred: Sequence[bool]) -> dict[str, int]:
    """Count one boolean partition."""
    tp = fp = tn = fn = 0
    for index, (truth, pred) in enumerate(zip(y_true, y_pred, strict=True)):
        if not isinstance(truth, bool) or not isinstance(pred, bool):
            raise MetricError(f"segment {index} must be boolean")
        if truth and pred:
            tp += 1
        elif pred:
            fp += 1
        elif truth:
            fn += 1
        else:
            tn += 1
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn}


def esa_adb_conventions(
    labels: Sequence[str], predictions: Sequence[bool]
) -> dict[str, dict[str, float]]:
    """Score both ESA-ADB label conventions. Telecommands stay out of both."""
    if len(labels) != len(predictions):
        raise MetricError("ESA-ADB labels and predictions must have the same length")
    upstream = _confusion(labels, predictions, rare_nominal_is_anomaly=True)
    separated = _confusion(labels, predictions, rare_nominal_is_anomaly=False)
    upstream_metrics = metrics_from_counts(**upstream)
    separated_metrics = metrics_from_counts(**separated)
    return {
        "upstream_rare_nominal_as_anomaly": {
            "precision": upstream_metrics["precision"],
            "recall": upstream_metrics["recall"],
            "f0.5": upstream_metrics["f0.5"],
        },
        "spaceops_separated": {
            "precision": separated_metrics["precision"],
            "recall": separated_metrics["recall"],
            "f0.5": separated_metrics["f0.5"],
        },
    }


def record_baseline_score(
    *,
    experiment_id: str,
    code_revision: str,
    metric_name: str,
    value: float,
    results_path: Path,
    partition: Literal["test"] = "test",
) -> dict[str, str | float | bool]:
    """Append one named official score to a results file.

    The file is the local record when MLflow is absent. Synthetic stand-in
    scores do not go through this hook: they are not the official partition.
    """
    cleaned_metric = require_non_blank(metric_name, "metric_name")
    if cleaned_metric not in OFFICIAL_METRIC_NAMES:
        raise MetricError("a detector result needs a named official metric")
    if partition != "test":
        raise MetricError("the official hook records the test partition only")
    if isinstance(value, bool) or not math.isfinite(value):
        raise MetricError("a metric value must be a finite number")
    experiment = require_reported_run(experiment_id, code_revision)
    if experiment.role != "official" or experiment.split_name != "published_train_flag":
        raise MetricError(
            "the official hook records an official registry revision only"
        )
    row: dict[str, str | float | bool] = {
        "experiment_id": experiment.experiment_id,
        "code_revision": experiment.code_revision,
        "metric_name": cleaned_metric,
        "value": value,
        "partition": partition,
        "tracking": "registry",
        "mlflow_required": False,
        "samples_logged": False,
    }
    with results_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, sort_keys=True) + "\n")
    return row


def _ratio(numerator: int, denominator: int) -> float:
    if denominator == 0:
        return 0.0
    return numerator / denominator


def _fbeta(precision: float, recall: float, beta: float) -> float:
    beta_sq = beta * beta
    denominator = beta_sq * precision + recall
    if denominator == 0.0:
        return 0.0
    return (1.0 + beta_sq) * precision * recall / denominator


def _mcc(tp: int, fp: int, tn: int, fn: int) -> float:
    denominator = math.sqrt((tp + fp) * (tp + fn) * (tn + fp) * (tn + fn))
    if denominator == 0.0:
        return 0.0
    return (tp * tn - fp * fn) / denominator


def _confusion(
    labels: Sequence[str],
    predictions: Sequence[bool],
    *,
    rare_nominal_is_anomaly: bool,
) -> dict[str, int]:
    tp = fp = tn = fn = 0
    for label, pred in zip(labels, predictions, strict=True):
        if not isinstance(pred, bool):
            raise MetricError("a prediction must be boolean")
        cleaned = label.strip()
        if cleaned == "telecommand":
            continue
        if cleaned == "anomaly":
            positive = True
        elif cleaned == "rare_nominal":
            positive = rare_nominal_is_anomaly
        elif cleaned == "nominal":
            positive = False
        else:
            raise MetricError(f"unknown ESA-ADB label {cleaned}")
        if positive and pred:
            tp += 1
        elif pred:
            fp += 1
        elif positive:
            fn += 1
        else:
            tn += 1
    return {"tp": tp, "fp": fp, "tn": tn, "fn": fn}
