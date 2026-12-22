"""Official OPSSAT-AD runner, validation stage. Synthetic fixtures only."""

from __future__ import annotations

import hashlib
import json
import random
from pathlib import Path

import pytest

from apps.mission_data.experiments import load_experiment_registry
from evals.official_opssat import (
    EXPERIMENT_ID,
    FEATURE_NAME,
    OfficialRunError,
    read_segments,
    run_validation,
    stratified_validation,
)


def _write_fixture(
    root: Path, train_normal: int, train_anom: int, test_n: int
) -> tuple[Path, Path, str]:
    rng = random.Random(7)
    rows: list[tuple[int, bool, bool, list[float]]] = []
    segment_id = 1
    for anomaly, count in ((False, train_normal), (True, train_anom)):
        for _ in range(count):
            shift = 3.0 if anomaly else 0.0
            rows.append(
                (segment_id, anomaly, True, [rng.gauss(shift, 1.0) for _ in range(30)])
            )
            segment_id += 1
    for _ in range(test_n):
        anomaly = rng.random() < 0.3
        shift = 3.0 if anomaly else 0.0
        rows.append(
            (segment_id, anomaly, False, [rng.gauss(shift, 1.0) for _ in range(30)])
        )
        segment_id += 1
    dataset = root / "dataset.csv"
    segments = root / "segments.csv"
    lines_d = ["segment,anomaly,train,mean"]
    lines_s = ["channel,timestamp,value,label,sampling,anomaly,segment,train"]
    for seg, anomaly, train, values in rows:
        mean = sum(values) / len(values)
        lines_d.append(f"{seg},{int(anomaly)},{int(train)},{mean!r}")
        for index, value in enumerate(values):
            lines_s.append(
                f"CH,{index},{value!r},x,1,{int(anomaly)},{seg},{int(train)}"
            )
    dataset.write_text("\n".join(lines_d) + "\n", encoding="utf-8")
    segments.write_text("\n".join(lines_s) + "\n", encoding="utf-8")
    checksum = hashlib.md5(dataset.read_bytes()).hexdigest()
    return dataset, segments, checksum


def test_registry_pins_segment_mean_and_the_published_split() -> None:
    items = [
        item
        for item in load_experiment_registry().experiments
        if item.experiment_id == EXPERIMENT_ID
    ]
    assert len(items) == 1
    assert [feature.name for feature in items[0].feature_set] == [FEATURE_NAME]
    assert items[0].split_basis == "stratified_random"


def test_dataset_with_a_wrong_checksum_is_refused(tmp_path: Path) -> None:
    dataset, segments, _checksum = _write_fixture(tmp_path, 20, 10, 10)
    with pytest.raises(OfficialRunError, match="checksum"):
        read_segments(dataset, segments, "0" * 32)


def test_read_segments_matches_the_dataset_mean_column(tmp_path: Path) -> None:
    dataset, segments, checksum = _write_fixture(tmp_path, 20, 10, 10)
    loaded = read_segments(dataset, segments, checksum)
    assert len(loaded) == 40
    assert sum(1 for s in loaded if s.train) == 30
    assert sum(1 for s in loaded if not s.train) == 10


def test_stratified_fold_is_fixed_and_excludes_test(tmp_path: Path) -> None:
    dataset, segments, checksum = _write_fixture(tmp_path, 40, 20, 20)
    loaded = read_segments(dataset, segments, checksum)
    fit_a, val_a = stratified_validation(loaded)
    fit_b, val_b = stratified_validation(loaded)
    assert [s.segment_id for s in val_a] == [s.segment_id for s in val_b]
    assert all(s.train for s in fit_a + val_a)
    # 20% of the 40 normal and 20 anomalous training segments.
    assert sum(1 for s in val_a if not s.anomaly) == 8
    assert sum(1 for s in val_a if s.anomaly) == 4
    assert len(fit_a) + len(val_a) == 60


def test_validation_run_keeps_test_closed_and_logs_no_samples(tmp_path: Path) -> None:
    dataset, segments, checksum = _write_fixture(tmp_path, 40, 20, 20)
    loaded = read_segments(dataset, segments, checksum)
    out = tmp_path / "out"
    report = run_validation(
        loaded,
        out,
        dataset_checksum=checksum,
        segments_checksum="f" * 32,
    )
    assert report["test_opened"] is False
    assert report["samples_logged"] is False
    assert report["counts"]["test_closed"] == 20
    assert report["selected_config"] in {
        "ewma",
        "isolation_forest",
        "linear_autoencoder",
    }
    written = json.loads((out / "validation-report.json").read_text(encoding="utf-8"))
    assert written == report
    # The only list in the record is the candidate name list, never raw values.
    lists = [key for key, value in written.items() if isinstance(value, list)]
    assert lists == ["candidate_set"]


def test_a_second_validation_report_is_refused(tmp_path: Path) -> None:
    dataset, segments, checksum = _write_fixture(tmp_path, 40, 20, 20)
    loaded = read_segments(dataset, segments, checksum)
    out = tmp_path / "out"
    run_validation(loaded, out, dataset_checksum=checksum, segments_checksum="f" * 32)
    with pytest.raises(OfficialRunError, match="already exists"):
        run_validation(
            loaded, out, dataset_checksum=checksum, segments_checksum="f" * 32
        )
