"""Official OPSSAT-AD runner, validation stage (AV3.2 official row).

Only the published train flag is used. A stratified validation fold is cut
from the training segments with a fixed seed. The feature is ``segment_mean``
over the raw ``value`` column, as pinned by the AV1.1 registry. Labels score
the validation fold only. The 529 test segments stay closed in this stage.

The report holds aggregates. It does not hold segment values or test labels.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from apps.mission_data.experiments import load_experiment_registry, resolve_split
from apps.mission_data.isolation import OPSSAT_AD_DATASET_ID

from evals.detectors.base import NumericPartition
from evals.detectors.classical import validation_f1
from evals.detectors.selection import compare_validation
from evals.detectors.statistical import StaticThreshold

EXPERIMENT_ID = f"{OPSSAT_AD_DATASET_ID}-published-train-flag"
CODE_REVISION = f"av1.1-{OPSSAT_AD_DATASET_ID}"
FEATURE_NAME = "segment_mean"
FEATURE_COLUMN = "value"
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


class OfficialRunError(ValueError):
    """The runner refused an input or broke a stage rule."""


@dataclass(frozen=True)
class Segment:
    segment_id: int
    anomaly: bool
    train: bool
    segment_mean: float


def md5_of(path: Path) -> str:
    return hashlib.md5(path.read_bytes()).hexdigest()


def read_segments(
    dataset_csv: Path, segments_csv: Path, expected_checksum: str
) -> list[Segment]:
    """Read the segment flags from dataset.csv and the mean from segments.csv.

    The dataset file must match the registry checksum. Every segment in
    segments.csv must agree with dataset.csv on its flags and mean.
    """
    actual = md5_of(dataset_csv)
    if actual != expected_checksum:
        raise OfficialRunError("dataset.csv checksum does not match the registry")
    flags: dict[int, tuple[bool, bool, float]] = {}
    with dataset_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            flags[int(row["segment"])] = (
                row["anomaly"] == "1",
                row["train"] == "1",
                float(row["mean"]),
            )
    totals: dict[int, float] = {}
    counts: dict[int, int] = {}
    with segments_csv.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            segment_id = int(row["segment"])
            if segment_id not in flags:
                raise OfficialRunError(
                    "segments.csv names a segment not in dataset.csv"
                )
            anomaly, train, _mean = flags[segment_id]
            if (row["anomaly"] == "1") != anomaly or (row["train"] == "1") != train:
                raise OfficialRunError("segments.csv flags disagree with dataset.csv")
            value = float(row[FEATURE_COLUMN])
            if not math.isfinite(value):
                raise OfficialRunError("segments.csv holds a non-finite value")
            totals[segment_id] = totals.get(segment_id, 0.0) + value
            counts[segment_id] = counts.get(segment_id, 0) + 1
    if set(counts) != set(flags):
        raise OfficialRunError("some dataset.csv segments have no samples")
    segments: list[Segment] = []
    for segment_id in sorted(flags):
        anomaly, train, reference = flags[segment_id]
        mean = totals[segment_id] / counts[segment_id]
        if not math.isclose(mean, reference, rel_tol=1e-9, abs_tol=1e-15):
            raise OfficialRunError(
                "segment_mean disagrees with the dataset mean column"
            )
        segments.append(Segment(segment_id, anomaly, train, mean))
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


def run_validation(
    segments: Sequence[Segment],
    out_dir: Path,
    *,
    dataset_checksum: str,
    segments_checksum: str,
) -> dict[str, object]:
    """Compare the named methods on the validation fold and write one report.

    The test partition is wrapped in a NumericPartition and never opened.
    A second run in the same directory is refused so the record cannot be
    replaced after it has been read.
    """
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
        "counts": {
            "fit": len(fit),
            "fit_anomalous": sum(s.anomaly for s in fit),
            "validation": len(validation),
            "validation_anomalous": sum(s.anomaly for s in validation),
            "test_closed": len(test),
        },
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
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / REPORT_NAME
    try:
        with path.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(report, indent=2, sort_keys=True) + "\n")
    except FileExistsError as error:
        raise OfficialRunError(
            "a validation report already exists; it is not replaced"
        ) from error
    return report


def registry_checksum() -> str:
    """Return the dataset checksum pinned by the AV1.1 registry."""
    record = resolve_split(EXPERIMENT_ID, CODE_REVISION)
    checksum = record["checksum"]
    if not isinstance(checksum, str):
        raise OfficialRunError("the registry checksum is missing")
    feature_names = [
        feature.name
        for item in load_experiment_registry().experiments
        if item.experiment_id == EXPERIMENT_ID
        for feature in item.feature_set
    ]
    if feature_names != [FEATURE_NAME]:
        raise OfficialRunError("the registry feature set differs from segment_mean")
    return checksum


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OPSSAT-AD validation stage")
    parser.add_argument("--dataset", type=Path, required=True)
    parser.add_argument("--segments", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    checksum = registry_checksum()
    segments = read_segments(args.dataset, args.segments, checksum)
    check_published_counts(segments)
    report = run_validation(
        segments,
        args.out,
        dataset_checksum=checksum,
        segments_checksum=md5_of(args.segments),
    )
    print(
        json.dumps(
            {
                "selected_config": report["selected_config"],
                "validation_scores": report["validation_scores"],
                "reference_scores": report["reference_scores"],
                "test_opened": report["test_opened"],
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
