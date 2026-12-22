"""Detector interface for ordered numeric samples (AV2.1).

A detector fits on the training partition and returns scored windows. It does
not create incidents, call a model, or open a network connection.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

PartitionRole = Literal["train", "validation", "test"]


class DetectorError(ValueError):
    """A detector fit or score breaks the partition rules."""


@dataclass(frozen=True)
class ScoredWindow:
    """One scored position. A missing sample keeps a null score."""

    start: int
    end: int
    score: float | None
    method: str

    @property
    def missing(self) -> bool:
        return self.score is None


class NumericPartition:
    """A split that records whether its values were opened."""

    def __init__(self, role: PartitionRole, values: Sequence[float | None]) -> None:
        self.role = role
        self._values = tuple(values)
        self.opened = False

    def open(self) -> tuple[float | None, ...]:
        self.opened = True
        return self._values


class Detector:
    """Ordered numeric detector. Subclasses fit and score; they do not act."""

    name = "detector"
    model_id = "detector"

    def fit(self, samples: Sequence[float | None]) -> None:
        raise NotImplementedError

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        raise NotImplementedError


def as_finite(sample: float | None) -> float | None:
    """Return a finite number, or None for a missing, NaN, or infinite sample."""
    if sample is None or isinstance(sample, bool):
        return None
    number = float(sample)
    return number if math.isfinite(number) else None


def finite_values(samples: Sequence[float | None]) -> list[float]:
    """Drop missing samples. Do not replace them with zero."""
    return [number for number in map(as_finite, samples) if number is not None]


def calibrate(
    detector: Detector, train: Sequence[float | None], quantile: float = 0.99
) -> float:
    """Fit on training values and take the alarm threshold from their scores."""
    detector.fit(train)
    scores = sorted(
        window.score for window in detector.score(train) if window.score is not None
    )
    if not scores:
        raise DetectorError("a threshold needs one training score")
    return scores[min(len(scores) - 1, int(quantile * len(scores)))]


def alarms(
    detector: Detector, values: Sequence[float | None], threshold: float
) -> list[bool]:
    """A position alarms above the training threshold. Missing never alarms."""
    return [
        window.score is not None and window.score > threshold
        for window in detector.score(values)
    ]


def fit_training_only(
    detector: Detector, train: NumericPartition, test: NumericPartition
) -> None:
    """Fit on train. Opening the test partition is a failure."""
    if train.role != "train":
        raise DetectorError("a detector fits on the training partition only")
    if test.role != "test":
        raise DetectorError("the held-out partition is the test partition")
    if test.opened:
        raise DetectorError("test partition was opened before fit")
    detector.fit(train.open())
    if test.opened:
        raise DetectorError("fit read the test partition")
