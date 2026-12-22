"""Static threshold, rolling z-score, and EWMA (AV2.1).

Each detector keeps the scale it saw in training. Scoring starts from that
training state, so the first scored sample is not free.
"""

from __future__ import annotations

import math
from collections.abc import Sequence

from evals.detectors.base import (
    Detector,
    DetectorError,
    ScoredWindow,
    as_finite,
    finite_values,
)


def _mean(values: Sequence[float]) -> float:
    if not values:
        raise DetectorError("a statistic needs at least one finite sample")
    return sum(values) / len(values)


def _std(values: Sequence[float], center: float) -> float:
    if len(values) < 2:
        return 0.0
    variance = sum((value - center) ** 2 for value in values) / len(values)
    return math.sqrt(variance)


class StaticThreshold(Detector):
    """Score absolute distance from the training center, in training stds."""

    name = "static_threshold"

    def __init__(self) -> None:
        self.model_id = "static-threshold-train-center"
        self.center = 0.0
        self.scale = 1.0

    def fit(self, samples: Sequence[float | None]) -> None:
        values = finite_values(samples)
        self.center = _mean(values)
        spread = _std(values, self.center)
        self.scale = spread if spread > 0.0 else 1.0

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        windows: list[ScoredWindow] = []
        for index, sample in enumerate(samples):
            number = as_finite(sample)
            score = None if number is None else abs(number - self.center) / self.scale
            windows.append(ScoredWindow(index, index, score, self.name))
        return windows


class RollingZScore(Detector):
    """Score the current finite sample against the previous finite window."""

    name = "rolling_zscore"

    def __init__(self, window: int = 5) -> None:
        if window < 2:
            raise DetectorError("rolling z-score needs a window of at least two")
        self.window = window
        self.model_id = f"rolling-zscore-w{window}"
        self._seed: list[float] = []
        self._scale = 1.0

    def fit(self, samples: Sequence[float | None]) -> None:
        values = finite_values(samples)
        if len(values) < 2:
            raise DetectorError("rolling z-score fits on two training samples")
        self._seed = values[-self.window :]
        spread = _std(values, _mean(values))
        self._scale = spread if spread > 0.0 else 1.0

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        if not self._seed:
            raise DetectorError("rolling z-score scores after a training fit")
        history = list(self._seed)
        windows: list[ScoredWindow] = []
        for index, sample in enumerate(samples):
            number = as_finite(sample)
            if number is None:
                windows.append(ScoredWindow(index, index, None, self.name))
                continue
            previous = history[-self.window :]
            center = _mean(previous)
            spread = _std(previous, center)
            score = abs(number - center) / (spread if spread > 0.0 else self._scale)
            history.append(number)
            windows.append(ScoredWindow(index, index, score, self.name))
        return windows


class Ewma(Detector):
    """Score absolute deviation from an exponential moving average."""

    name = "ewma"

    def __init__(self, alpha: float = 0.3) -> None:
        if not 0.0 < alpha <= 1.0:
            raise DetectorError("EWMA alpha stays between zero and one")
        self.alpha = alpha
        self.model_id = f"ewma-a{alpha}"
        self._level: float | None = None
        self._scale = 1.0

    def fit(self, samples: Sequence[float | None]) -> None:
        values = finite_values(samples)
        if not values:
            raise DetectorError("EWMA fits on one training sample")
        level = values[0]
        squared: list[float] = []
        for number in values[1:]:
            squared.append((number - level) ** 2)
            level = self._next(level, number)
        spread = math.sqrt(sum(squared) / len(squared)) if squared else 0.0
        self._level = level
        self._scale = spread if spread > 0.0 else 1.0

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        if self._level is None:
            raise DetectorError("EWMA scores after a training fit")
        level = self._level
        windows: list[ScoredWindow] = []
        for index, sample in enumerate(samples):
            number = as_finite(sample)
            if number is None:
                windows.append(ScoredWindow(index, index, None, self.name))
                continue
            score = abs(number - level) / self._scale
            level = self._next(level, number)
            windows.append(ScoredWindow(index, index, score, self.name))
        return windows

    def _next(self, level: float, number: float) -> float:
        return self.alpha * number + (1.0 - self.alpha) * level
