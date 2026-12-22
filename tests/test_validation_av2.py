"""AV2 detector interface and classical baselines."""

from __future__ import annotations

from pathlib import Path

import pytest

from evals.detectors.base import NumericPartition, calibrate, fit_training_only
from evals.detectors.classical import (
    IsolationForestDetector,
    LocalOutlierFactor,
    choose_on_validation,
    official_opssat_row,
)
from evals.detectors.statistical import Ewma, RollingZScore, StaticThreshold
from evals.synthetic_split import frozen_split, split_digest

TRAIN = [0.0, 1.0, 0.0, 1.0] * 6


def _all_detectors() -> tuple:
    return (
        StaticThreshold(),
        RollingZScore(),
        Ewma(),
        IsolationForestDetector(seed=1),
        LocalOutlierFactor(k=5),
    )


def _peak(detector, series: list[float]) -> float:
    detector.fit(TRAIN)
    return max(window.score or 0.0 for window in detector.score(series))


def test_step_scores_above_a_flat_series() -> None:
    flat = [0.0, 1.0, 0.0, 1.0]
    step = [0.0, 1.0, 0.0, 9.0]
    for detector in (StaticThreshold(), RollingZScore(), Ewma()):
        assert _peak(detector, step) > _peak(detector, flat)


def test_fit_does_not_open_the_test_partition() -> None:
    train = NumericPartition("train", TRAIN)
    test = NumericPartition("test", [9.0, 9.0, 9.0, 9.0])
    fit_training_only(StaticThreshold(), train, test)
    assert train.opened
    assert not test.opened


@pytest.mark.parametrize("bad", [None, float("nan"), float("inf")])
def test_missing_and_non_finite_samples_stay_missing(bad: float | None) -> None:
    train = list(frozen_split().train.values[:100])
    for detector in _all_detectors():
        detector.fit(train)
        scored = detector.score([10.0, bad, 10.0])
        assert scored[1].score is None, detector.name
        assert scored[2].score is not None, detector.name


def test_a_clear_outlier_exceeds_the_training_threshold() -> None:
    train = frozen_split().train.values
    for detector in _all_detectors():
        threshold = calibrate(detector, train)
        scored = detector.score([10.0, 40.0])
        assert scored[1].score > threshold, detector.name


def test_first_scored_sample_uses_training_state() -> None:
    for detector in (RollingZScore(), Ewma()):
        detector.fit(TRAIN)
        assert detector.score([50.0])[0].score > 1.0


def _lof_ratio(detector: LocalOutlierFactor, value: float, skip: int | None) -> float:
    neighbors = detector._neighbors(value, skip=skip)
    own = detector._density(neighbors)
    return sum(detector._lrd[i] for _dist, i in neighbors) / len(neighbors) / own


def test_lof_does_not_count_a_point_as_its_own_neighbor() -> None:
    detector = LocalOutlierFactor(k=2)
    detector.fit([0.0, 1.0, 2.0])
    assert [index for _dist, index in detector._neighbors(0.0, skip=0)] == [1, 2]


def test_lof_rescoring_the_fit_sequence_skips_the_fitted_point() -> None:
    values = [0.0, 0.1, 0.2, 10.0]
    detector = LocalOutlierFactor(k=2)
    detector.fit(values)
    scored = detector.score(values)
    for index, value in enumerate(values):
        assert scored[index].score == pytest.approx(_lof_ratio(detector, value, index))
    novel = [0.05, 0.15, 0.25, 11.0]
    scored_novel = detector.score(novel)
    for index, value in enumerate(novel):
        assert scored_novel[index].score == pytest.approx(
            _lof_ratio(detector, value, None)
        )


def test_lof_fit_sequence_skip_uses_the_compacted_training_index() -> None:
    train = [0.0, None, 1.0, 2.0]
    detector = LocalOutlierFactor(k=2)
    detector.fit(train)
    scored = detector.score(train)
    assert scored[1].score is None
    assert scored[0].score == pytest.approx(_lof_ratio(detector, 0.0, 0))
    assert scored[2].score == pytest.approx(_lof_ratio(detector, 1.0, 1))
    assert scored[3].score == pytest.approx(_lof_ratio(detector, 2.0, 2))


def test_parameter_selection_leaves_the_test_partition_closed() -> None:
    split = frozen_split()
    train = NumericPartition("train", split.train.values)
    test = NumericPartition("test", split.test.values)
    forest, lof = choose_on_validation(
        train, split.validation.values, split.validation.labels, test
    )
    assert forest.model_id.startswith("isolation-forest")
    assert lof.model_id.startswith("lof-")
    assert not test.opened


def test_frozen_split_is_stable() -> None:
    assert split_digest(frozen_split()) == split_digest(frozen_split())


def test_official_row_is_not_run(tmp_path: Path) -> None:
    dataset = tmp_path / "dataset.csv"
    dataset.write_text("segment,value\n", encoding="utf-8")
    absent = official_opssat_row(None)
    present = official_opssat_row(dataset)
    closed = "official test partition stays closed in this lab row"
    assert absent["status"] == "not-run"
    assert present["status"] == "not-run"
    assert absent["reason"] == closed
    assert present["reason"] == closed
    assert (
        present["features"]
        == "segment_mean over the raw value column (AV1.1 registry pin)"
    )
