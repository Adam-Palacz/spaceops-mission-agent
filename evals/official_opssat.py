"""Official OPSSAT-AD runner, validation stages (AV3.2 official rows).

Only the published train flag is used. A stratified validation fold is cut
from the training segments with a fixed seed. Labels score the validation
fold only. The 529 test segments stay closed in this stage.

Two registry revisions are in use:
- the AV1.1 pin: feature ``segment_mean`` over the raw ``value`` column.
- ``av2-handcrafted``: exploratory per-segment columns from ``dataset.csv``,
  added after the first validation and not an official test configuration.

The report holds aggregates. It does not hold segment values or test labels.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from apps.mission_data.experiments import load_experiment_registry, resolve_split
from apps.mission_data.isolation import OPSSAT_AD_DATASET_ID

from evals.detectors.autoencoder import LinearAutoencoder
from evals.detectors.base import Detector, NumericPartition
from evals.detectors.classical import IsolationForestDetector, validation_f1
from evals.detectors.selection import compare_validation
from evals.detectors.statistical import Ewma, StaticThreshold

EXPERIMENT_ID = f"{OPSSAT_AD_DATASET_ID}-published-train-flag"
CODE_REVISION = f"av1.1-{OPSSAT_AD_DATASET_ID}"
HANDCRAFTED_REVISION = "av2-handcrafted"
FEATURE_NAME = "segment_mean"
FEATURE_COLUMN = "value"
# Fixed before the grid was run. Each is a per-segment column in dataset.csv.
CANDIDATE_FEATURES: tuple[str, ...] = ("std", "kurtosis", "diff_var", "n_peaks")
GRID_FEATURES: tuple[str, ...] = (FEATURE_NAME, *CANDIDATE_FEATURES)
GRID_DETECTORS: tuple[tuple[str, Callable[[], Detector]], ...] = (
    ("ewma", Ewma),
    ("isolation_forest", lambda: IsolationForestDetector(n_trees=64, seed=1)),
    ("linear_autoencoder", LinearAutoencoder),
)
VALIDATION_SEED = 20261222
VALIDATION_FRACTION = 0.2
PUBLISHED_COUNTS = {
    "segments": 2123,
    "train": 1594,
    "test": 529,
    "train_anomalous": 321,
    "test_anomalous": 113,
}
REPORT_NAME = "validation-report.json"
GRID_REPORT_NAME = "validation-grid-report.json"


class OfficialRunError(ValueError):
    """The runner refused an input or broke a stage rule."""


@dataclass(frozen=True)
class Segment:
    segment_id: int
    anomaly: bool
    train: bool
    features: dict[str, float]

    @property
    def segment_mean(self) -> float:
        return self.features[FEATURE_NAME]


def md5_of(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def read_segments(
    dataset_csv: Path, segments_csv: Path, expected_checksum: str
) -> list[Segment]:
    """Read flags and features from dataset.csv and the mean from segments.csv.

    The dataset file must match the registry checksum. Every segment in
    segments.csv must agree with dataset.csv on its flags and its mean.
    """
    actual = md5_of(dataset_csv)
    if actual != expected_checksum:
        raise OfficialRunError("dataset.csv checksum does not match the registry")
    rows: dict[int, dict[str, str]] = {}
    with dataset_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            rows[int(row["segment"])] = row
    totals: dict[int, float] = {}
    counts: dict[int, int] = {}
    with segments_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            segment_id = int(row["segment"])
            if segment_id not in rows:
                raise OfficialRunError(
                    "segments.csv names a segment not in dataset.csv"
                )
            flags = rows[segment_id]
            if (row["anomaly"] == "1") != (flags["anomaly"] == "1") or (
                row["train"] == "1"
            ) != (flags["train"] == "1"):
                raise OfficialRunError("segments.csv flags disagree with dataset.csv")
            value = float(row[FEATURE_COLUMN])
            if not math.isfinite(value):
                raise OfficialRunError("segments.csv holds a non-finite value")
            totals[segment_id] = totals.get(segment_id, 0.0) + value
            counts[segment_id] = counts.get(segment_id, 0) + 1
    if set(counts) != set(rows):
        raise OfficialRunError("some dataset.csv segments have no samples")
    segments: list[Segment] = []
    for segment_id in sorted(rows):
        row = rows[segment_id]
        mean = totals[segment_id] / counts[segment_id]
        if not math.isclose(mean, float(row["mean"]), rel_tol=1e-9, abs_tol=1e-15):
            raise OfficialRunError(
                "segment_mean disagrees with the dataset mean column"
            )
        features = {FEATURE_NAME: mean}
        for name in CANDIDATE_FEATURES:
            number = float(row[name])
            if not math.isfinite(number):
                raise OfficialRunError(
                    f"dataset column {name} holds a non-finite value"
                )
            features[name] = number
        segments.append(
            Segment(segment_id, row["anomaly"] == "1", row["train"] == "1", features)
        )
    return segments


def check_published_counts(segments: Sequence[Segment]) -> None:
    """Refuse a file whose totals differ from the published OPSSAT-AD split."""
    train = [s for s in segments if s.train]
    test = [s for s in segments if not s.train]
    observed = {
        "segments": len(segments),
        "train": len(train),
        "test": len(test),
        "train_anomalous": sum(s.anomaly for s in train),
        "test_anomalous": sum(s.anomaly for s in test),
    }
    if observed != PUBLISHED_COUNTS:
        raise OfficialRunError(
            f"split counts differ from the published split: {observed}"
        )


def stratified_validation(
    segments: Sequence[Segment],
) -> tuple[list[Segment], list[Segment]]:
    """Cut a fixed stratified validation fold from the training segments.

    Returns (fit, validation). The test segments are not read here.
    """
    rng = random.Random(VALIDATION_SEED)
    train = sorted((s for s in segments if s.train), key=lambda s: s.segment_id)
    chosen: set[int] = set()
    for label in (False, True):
        group = [s.segment_id for s in train if s.anomaly == label]
        rng.shuffle(group)
        take = round(VALIDATION_FRACTION * len(group))
        chosen.update(group[:take])
    fit = [s for s in train if s.segment_id not in chosen]
    validation = [s for s in train if s.segment_id in chosen]
    return fit, validation


def _write_once(path: Path, report: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    except FileExistsError as error:
        raise OfficialRunError(
            f"{path.name} already exists; it is not replaced"
        ) from error


def _counts(
    fit: Sequence[Segment], validation: Sequence[Segment], test: Sequence[Segment]
) -> dict[str, int]:
    return {
        "fit": len(fit),
        "fit_anomalous": sum(s.anomaly for s in fit),
        "validation": len(validation),
        "validation_anomalous": sum(s.anomaly for s in validation),
        "test_closed": len(test),
    }


def run_validation(
    segments: Sequence[Segment],
    out_dir: Path,
    *,
    dataset_checksum: str,
    segments_checksum: str,
) -> dict[str, object]:
    """AV1.1 row: compare the named methods on segment_mean, validation only."""
    fit, validation = stratified_validation(segments)
    test = sorted((s for s in segments if not s.train), key=lambda s: s.segment_id)
    if not fit or not validation or not test:
        raise OfficialRunError("validation needs fit, validation, and test segments")
    fit_values = [s.segment_mean for s in fit]
    validation_values = [s.segment_mean for s in validation]
    labels = [s.anomaly for s in validation]
    train_part = NumericPartition("train", fit_values)
    test_part = NumericPartition("test", [s.segment_mean for s in test])
    comparison = compare_validation(train_part, validation_values, labels, test_part)
    if test_part.opened:
        raise OfficialRunError("validation opened the test partition")
    reference = {
        "static_threshold_f1": validation_f1(
            StaticThreshold(), fit_values, validation_values, labels
        ),
    }
    report: dict[str, object] = {
        "schema_version": "official_opssat.validation.v1",
        "stage": "validation",
        "experiment_id": EXPERIMENT_ID,
        "code_revision": CODE_REVISION,
        "dataset_id": OPSSAT_AD_DATASET_ID,
        "dataset_checksum": dataset_checksum,
        "segments_checksum": segments_checksum,
        "feature": FEATURE_NAME,
        "feature_column": FEATURE_COLUMN,
        "validation_seed": VALIDATION_SEED,
        "validation_fraction": VALIDATION_FRACTION,
        "counts": _counts(fit, validation, test),
        "candidate_set": ["ewma", "isolation_forest", "linear_autoencoder"],
        "validation_scores": comparison["scores"],
        "reference_scores": reference,
        "selected_config": comparison["selected_config"],
        "keep_learned_model": comparison["keep_learned_model"],
        "test_opened": test_part.opened,
        "samples_logged": False,
        "promoted_into_agent": False,
        "status": "validation-only; test partition closed",
    }
    _write_once(out_dir / REPORT_NAME, report)
    return report


def run_grid(
    segments: Sequence[Segment],
    out_dir: Path,
    *,
    dataset_checksum: str,
    segments_checksum: str,
) -> dict[str, object]:
    """AV2 grid: every grid feature x detector on the validation fold.

    The selection is the highest validation F1. Ties keep the first pair in
    the fixed grid order. The test partition is wrapped and never opened.
    """
    fit, validation = stratified_validation(segments)
    test = sorted((s for s in segments if not s.train), key=lambda s: s.segment_id)
    if not fit or not validation or not test:
        raise OfficialRunError("validation needs fit, validation, and test segments")
    labels = [s.anomaly for s in validation]
    test_part = NumericPartition("test", [s.segment_mean for s in test])
    grid: dict[str, dict[str, float]] = {}
    for feature in GRID_FEATURES:
        fit_values = [s.features[feature] for s in fit]
        validation_values = [s.features[feature] for s in validation]
        grid[feature] = {
            name: validation_f1(make(), fit_values, validation_values, labels)
            for name, make in GRID_DETECTORS
        }
    if test_part.opened:
        raise OfficialRunError("the grid opened the test partition")
    pairs = [(feature, name) for feature in GRID_FEATURES for name, _ in GRID_DETECTORS]
    best_feature, best_detector = max(pairs, key=lambda pair: grid[pair[0]][pair[1]])
    selected_revision = (
        CODE_REVISION if best_feature == FEATURE_NAME else HANDCRAFTED_REVISION
    )
    report: dict[str, object] = {
        "schema_version": "official_opssat.validation_grid.v1",
        "stage": "validation-grid",
        "experiment_id": EXPERIMENT_ID,
        "dataset_id": OPSSAT_AD_DATASET_ID,
        "dataset_checksum": dataset_checksum,
        "segments_checksum": segments_checksum,
        "validation_seed": VALIDATION_SEED,
        "validation_fraction": VALIDATION_FRACTION,
        "counts": _counts(fit, validation, test),
        "grid_features": list(GRID_FEATURES),
        "grid_detectors": [name for name, _ in GRID_DETECTORS],
        "grid_validation_f1": grid,
        "selection_rule": "highest validation F1 over features x detectors; ties keep grid order",
        "selected": {"feature": best_feature, "detector": best_detector},
        "selected_code_revision": selected_revision,
        "selected_role": "exploratory",
        "official_code_revision": CODE_REVISION,
        "grid_role": "exploratory",
        "test_opened": test_part.opened,
        "samples_logged": False,
        "promoted_into_agent": False,
        "status": "validation-grid-only; test partition closed",
    }
    _write_once(out_dir / GRID_REPORT_NAME, report)
    return report


def registry_checksum(code_revision: str = CODE_REVISION) -> str:
    """Return the dataset checksum pinned by the registry for one revision."""
    record = resolve_split(EXPERIMENT_ID, code_revision)
    checksum = record["checksum"]
    if not isinstance(checksum, str):
        raise OfficialRunError("the registry checksum is missing")
    return checksum


def registry_features(code_revision: str) -> list[str]:
    """Return the feature names the registry pins for one revision."""
    return [
        feature.name
        for item in load_experiment_registry().experiments
        if item.experiment_id == EXPERIMENT_ID and item.code_revision == code_revision
        for feature in item.feature_set
    ]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OPSSAT-AD validation stages")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--segments", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--grid", action="store_true", help="run the feature x detector grid"
    )
    args = parser.parse_args(argv)
    checksum = registry_checksum(CODE_REVISION)
    if registry_checksum(HANDCRAFTED_REVISION) != checksum:
        raise OfficialRunError("registry revisions pin different datasets")
    if registry_features(CODE_REVISION) != [FEATURE_NAME]:
        raise OfficialRunError(
            "registry feature set for av1.1 differs from segment_mean"
        )
    if registry_features(HANDCRAFTED_REVISION) != list(CANDIDATE_FEATURES):
        raise OfficialRunError(
            "registry feature set for av2 differs from the candidates"
        )
    segments = read_segments(args.dataset, args.segments, checksum)
    check_published_counts(segments)
    stage = run_grid if args.grid else run_validation
    report = stage(
        segments,
        args.out,
        dataset_checksum=checksum,
        segments_checksum=md5_of(args.segments),
    )
    summary_keys = (
        ("grid_validation_f1", "selected", "test_opened")
        if args.grid
        else ("selected_config", "validation_scores", "reference_scores", "test_opened")
    )
    print(
        json.dumps({key: report[key] for key in summary_keys}, indent=2, sort_keys=True)
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
