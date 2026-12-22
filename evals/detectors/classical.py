"""Bounded Isolation Forest and Local Outlier Factor (AV2.2).

Both models use the AV2.1 interface. Hyperparameters are chosen by F1 on a
labelled validation fold. The official OPSSAT-AD row names the AV1.1 registry
feature ``segment_mean`` and stays not-run until the test stage. This module does not import
scikit-learn and does not log sample values.
"""

from __future__ import annotations

import math
import random
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from apps.mission_data.isolation import OPSSAT_AD_DATASET_ID

from evals.detectors.base import (
    Detector,
    DetectorError,
    NumericPartition,
    ScoredWindow,
    alarms,
    as_finite,
    calibrate,
    finite_values,
)
from evals.official_metrics import confusion_counts, metrics_from_counts

FEATURE_CHOICE = {
    "synthetic_stand_in": "scalar value",
    "opssat_ad": "segment_mean over the raw value column (AV1.1 registry pin)",
}
CLASSICAL_METHODS = ("isolation_forest", "local_outlier_factor")


@dataclass
class _Node:
    size: int
    split: float = 0.0
    left: _Node | None = None
    right: _Node | None = None


def _average_path(n: int) -> float:
    """Expected unsuccessful-search depth for ``n`` points (Liu et al., 2008)."""
    if n <= 1:
        return 0.0
    if n == 2:
        return 1.0
    return 2.0 * (math.log(n - 1) + 0.5772156649) - 2.0 * (n - 1) / n


def _build_tree(
    values: list[float], rng: random.Random, depth: int, limit: int
) -> _Node:
    lo = min(values)
    hi = max(values)
    if len(values) <= 1 or hi <= lo or depth >= limit:
        return _Node(len(values))
    split = rng.uniform(lo, hi)
    left = [value for value in values if value < split]
    right = [value for value in values if value >= split]
    if not left or not right:
        return _Node(len(values))
    return _Node(
        len(values),
        split,
        _build_tree(left, rng, depth + 1, limit),
        _build_tree(right, rng, depth + 1, limit),
    )


def _path(node: _Node, value: float, depth: int) -> float:
    if node.left is None or node.right is None:
        return depth + _average_path(node.size)
    child = node.left if value < node.split else node.right
    return _path(child, value, depth + 1)


class IsolationForestDetector(Detector):
    """Random-split forest. A short path is a higher anomaly score."""

    name = "isolation_forest"

    def __init__(self, n_trees: int = 64, seed: int = 0, sample: int = 64) -> None:
        if n_trees < 1 or sample < 2:
            raise DetectorError("isolation forest needs a tree and two points")
        self.n_trees = n_trees
        self.seed = seed
        self.sample = sample
        self.model_id = f"isolation-forest-t{n_trees}-s{seed}"
        self._trees: list[_Node] = []
        self._normalizer = 1.0

    def fit(self, samples: Sequence[float | None]) -> None:
        values = finite_values(samples)
        if len(values) < 4:
            raise DetectorError("isolation forest fits on four training values")
        rng = random.Random(self.seed)
        size = min(len(values), self.sample)
        limit = math.ceil(math.log2(size))
        self._normalizer = _average_path(size)
        self._trees = [
            _build_tree(rng.sample(values, size), rng, 0, limit)
            for _ in range(self.n_trees)
        ]

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        if not self._trees:
            raise DetectorError("isolation forest scores after a training fit")
        windows: list[ScoredWindow] = []
        for index, sample in enumerate(samples):
            number = as_finite(sample)
            if number is None:
                windows.append(ScoredWindow(index, index, None, self.name))
                continue
            depth = sum(_path(tree, number, 0) for tree in self._trees) / len(
                self._trees
            )
            anomaly = 2.0 ** (-depth / self._normalizer)
            windows.append(ScoredWindow(index, index, anomaly, self.name))
        return windows


class LocalOutlierFactor(Detector):
    """k-nearest density ratio. A higher score is more outlying."""

    name = "local_outlier_factor"

    def __init__(self, k: int = 5) -> None:
        if k < 1:
            raise DetectorError("local outlier factor needs one neighbor")
        self.k = k
        self.model_id = f"lof-k{k}"
        self._train: list[float] = []
        self._kdist: list[float] = []
        self._lrd: list[float] = []
        self._fit_samples: tuple[float | None, ...] = ()
        self._train_index: list[int | None] = []

    def fit(self, samples: Sequence[float | None]) -> None:
        finite_samples = tuple(as_finite(sample) for sample in samples)
        values = [number for number in finite_samples if number is not None]
        if len(values) <= self.k:
            raise DetectorError("local outlier factor needs more points than k")
        self._fit_samples = finite_samples
        self._train_index = []
        train_index = 0
        for number in finite_samples:
            if number is None:
                self._train_index.append(None)
            else:
                self._train_index.append(train_index)
                train_index += 1
        self._train = values
        neighbors = [
            self._neighbors(value, skip=index) for index, value in enumerate(values)
        ]
        self._kdist = [found[-1][0] for found in neighbors]
        self._lrd = [self._density(found) for found in neighbors]

    def _neighbors(self, origin: float, skip: int | None) -> list[tuple[float, int]]:
        ranked = sorted(
            (abs(origin - value), index)
            for index, value in enumerate(self._train)
            if index != skip
        )
        return ranked[: self.k]

    def _density(self, neighbors: list[tuple[float, int]]) -> float:
        reach = sum(max(self._kdist[index], dist, 1e-9) for dist, index in neighbors)
        return len(neighbors) / reach

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        if not self._train:
            raise DetectorError("local outlier factor scores after a training fit")
        # Calibration rescores the fitted sequence. Skip the compacted training
        # index so a point is not its own neighbor. A later sequence keeps skip
        # unset, including when a new value equals a training value.
        scoring_fit = (
            tuple(as_finite(sample) for sample in samples) == self._fit_samples
        )
        windows: list[ScoredWindow] = []
        for index, sample in enumerate(samples):
            number = as_finite(sample)
            if number is None:
                windows.append(ScoredWindow(index, index, None, self.name))
                continue
            skip = None
            if scoring_fit and index < len(self._train_index):
                skip = self._train_index[index]
            neighbors = self._neighbors(number, skip=skip)
            own = self._density(neighbors)
            ratio = sum(self._lrd[i] for _dist, i in neighbors) / len(neighbors) / own
            windows.append(ScoredWindow(index, index, ratio, self.name))
        return windows


def validation_f1(
    detector: Detector,
    train: Sequence[float | None],
    validation: Sequence[float | None],
    labels: Sequence[bool],
) -> float:
    """F1 on the validation fold with the threshold taken from training."""
    threshold = calibrate(detector, train)
    predicted = alarms(detector, validation, threshold)
    return metrics_from_counts(**confusion_counts(labels, predicted))["f1"]


def choose_on_validation(
    train: NumericPartition,
    validation: Sequence[float | None],
    labels: Sequence[bool],
    test: NumericPartition,
) -> tuple[IsolationForestDetector, LocalOutlierFactor]:
    """Pick tree count and k by validation F1. The test partition stays closed."""
    if test.role != "test" or test.opened:
        raise DetectorError("parameter selection opened the test partition")
    if train.role != "train":
        raise DetectorError("parameter selection fits on the training partition")
    values = train.open()
    forest = max(
        (IsolationForestDetector(n_trees=n, seed=1) for n in (32, 64)),
        key=lambda item: validation_f1(item, values, validation, labels),
    )
    lof = max(
        (LocalOutlierFactor(k=k) for k in (5, 20)),
        key=lambda item: validation_f1(item, values, validation, labels),
    )
    if test.opened:
        raise DetectorError("parameter selection opened the test partition")
    return forest, lof


def official_opssat_row(_dataset_csv: Path | None = None) -> dict[str, str]:
    """Name the pinned feature. The official test partition stays closed.

    File presence is local and gitignored, so the committed lab row does not
    depend on whether ``dataset.csv`` is on disk.
    """
    return {
        "dataset_id": OPSSAT_AD_DATASET_ID,
        "features": FEATURE_CHOICE["opssat_ad"],
        "status": "not-run",
        "reason": "official test partition stays closed in this lab row",
    }
