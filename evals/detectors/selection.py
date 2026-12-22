"""Pre-registered validation comparison (AV3.2).

A learned model is kept only when its validation F1 is strictly higher than
EWMA and isolation forest. The log accepts one official test score. Any later
test score, of any configuration, is contaminated. Nothing is promoted into
the agent.
"""

from __future__ import annotations

from collections.abc import Sequence

from evals.detectors.autoencoder import LinearAutoencoder
from evals.detectors.base import Detector, DetectorError, NumericPartition
from evals.detectors.classical import choose_on_validation, validation_f1
from evals.detectors.statistical import Ewma


class EvaluationLog:
    """One official test row per comparison. Later rows are contaminated."""

    def __init__(self) -> None:
        self.rows: list[dict[str, str | float]] = []

    def record(self, config_id: str, value: float) -> dict[str, str | float]:
        row: dict[str, str | float] = {
            "config_id": config_id,
            "status": "contaminated" if self.rows else "official",
            "value": value,
        }
        self.rows.append(row)
        return row


def compare_validation(
    train: NumericPartition,
    validation: Sequence[float | None],
    labels: Sequence[bool],
    test: NumericPartition,
) -> dict[str, object]:
    """Compare EWMA, isolation forest, and the autoencoder on validation."""
    if train.role != "train":
        raise DetectorError("the comparison fits on the training partition")
    if test.role != "test" or test.opened:
        raise DetectorError("the comparison opened the test partition")
    forest, _lof = choose_on_validation(train, validation, labels, test)
    values = train.open()
    candidates: tuple[tuple[str, Detector], ...] = (
        ("ewma", Ewma()),
        ("isolation_forest", forest),
        ("linear_autoencoder", LinearAutoencoder()),
    )
    scores = {
        name: validation_f1(detector, values, validation, labels)
        for name, detector in candidates
    }
    learned = scores["linear_autoencoder"]
    keep = learned > scores["ewma"] and learned > scores["isolation_forest"]
    if keep:
        selected = "linear_autoencoder"
    elif scores["ewma"] >= scores["isolation_forest"]:
        selected = "ewma"
    else:
        selected = "isolation_forest"
    if test.opened:
        raise DetectorError("the comparison opened the test partition")
    return {
        "metric": "f1",
        "fold": "synthetic_validation",
        "scores": scores,
        "selected_config": selected,
        "keep_learned_model": keep,
        "checkpoint": "linear_autoencoder" if keep else None,
        "promoted_into_agent": False,
    }


def score_selected_once(
    comparison: dict[str, object], log: EvaluationLog, test_value: float
) -> dict[str, str | float]:
    """Record the one official test score for the selected configuration."""
    selected = comparison["selected_config"]
    if not isinstance(selected, str):
        raise DetectorError("the comparison did not name a configuration")
    return log.record(selected, test_value)
