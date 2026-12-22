"""Selected univariate linear autoencoder (AV3.1).

The selection note drops the LSTM autoencoder, the temporal CNN, and the
transformer before any training framework is added. OPSSAT-AD segments stay
univariate. No cross-channel experiment is implied. Checkpoints stay in memory.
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

SELECTION_NOTE = {
    "selected": ("linear_autoencoder",),
    "rejected": {
        "lstm_autoencoder": (
            "Dropped before implementation. A sequence framework is outside "
            "this lab comparison's bounded cost."
        ),
        "temporal_cnn": ("Dropped before implementation. The same cost bound applies."),
        "transformer": ("Dropped before implementation. The same cost bound applies."),
    },
    "framework_added": None,
    "opssat_ad_input": "univariate",
    "cross_channel_experiment": None,
    "onnx_export": "skipped",
    "onnx_reason": "EA1 has not asked for a file",
}


class LinearAutoencoder(Detector):
    """One tanh hidden unit trained by local gradient steps on scaled values.

    The score is the reconstruction error in training standard deviations.
    """

    name = "linear_autoencoder"

    def __init__(self, steps: int = 60, learning_rate: float = 0.05) -> None:
        if steps < 1:
            raise DetectorError("the autoencoder needs one training step")
        self.steps = steps
        self.learning_rate = learning_rate
        self.model_id = f"linear-autoencoder-s{steps}"
        self.center = 0.0
        self.scale = 1.0
        self.initial_loss = 0.0
        self.final_loss = 0.0
        self._weights: tuple[float, float, float, float] | None = None

    def fit(self, samples: Sequence[float | None]) -> None:
        values = finite_values(samples)
        if len(values) < 2:
            raise DetectorError("the autoencoder fits on two training values")
        self.center = sum(values) / len(values)
        spread = math.sqrt(sum((v - self.center) ** 2 for v in values) / len(values))
        self.scale = spread if spread > 0.0 else 1.0
        scaled = [(value - self.center) / self.scale for value in values]
        # Nonzero start: with zero weights the hidden gradient is zero forever.
        weight, bias, decode, offset = 0.5, 0.0, 0.5, 0.0
        self.initial_loss = _loss((weight, bias, decode, offset), scaled)
        for _ in range(self.steps):
            for value in scaled:
                hidden = math.tanh(weight * value + bias)
                error = decode * hidden + offset - value
                hidden_error = error * decode * (1.0 - hidden * hidden)
                weight -= self.learning_rate * hidden_error * value
                bias -= self.learning_rate * hidden_error
                decode -= self.learning_rate * error * hidden
                offset -= self.learning_rate * error
        self._weights = (weight, bias, decode, offset)
        self.final_loss = _loss(self._weights, scaled)

    def score(self, samples: Sequence[float | None]) -> list[ScoredWindow]:
        if self._weights is None:
            raise DetectorError("the autoencoder scores after a training fit")
        windows: list[ScoredWindow] = []
        for index, sample in enumerate(samples):
            number = as_finite(sample)
            if number is None:
                windows.append(ScoredWindow(index, index, None, self.name))
                continue
            scaled = (number - self.center) / self.scale
            error = abs(scaled - _reconstruct(self._weights, scaled))
            windows.append(ScoredWindow(index, index, error, self.name))
        return windows


def _reconstruct(weights: tuple[float, float, float, float], value: float) -> float:
    weight, bias, decode, offset = weights
    return decode * math.tanh(weight * value + bias) + offset


def _loss(weights: tuple[float, float, float, float], values: Sequence[float]) -> float:
    return sum((_reconstruct(weights, v) - v) ** 2 for v in values) / len(values)


def load_selected(name: str) -> LinearAutoencoder:
    """Load the one selected model. Rejected names have no implementation."""
    if name != "linear_autoencoder":
        raise DetectorError("that architecture was rejected before implementation")
    return LinearAutoencoder()
