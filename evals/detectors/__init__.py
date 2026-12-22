"""Lab detectors. They score windows and do not call the agent graph."""

from evals.detectors.autoencoder import SELECTION_NOTE, LinearAutoencoder, load_selected
from evals.detectors.base import (
    Detector,
    NumericPartition,
    ScoredWindow,
    fit_training_only,
)
from evals.detectors.classical import (
    IsolationForestDetector,
    LocalOutlierFactor,
    choose_on_validation,
)
from evals.detectors.statistical import Ewma, RollingZScore, StaticThreshold

__all__ = [
    "SELECTION_NOTE",
    "Detector",
    "Ewma",
    "IsolationForestDetector",
    "LinearAutoencoder",
    "LocalOutlierFactor",
    "NumericPartition",
    "RollingZScore",
    "ScoredWindow",
    "StaticThreshold",
    "choose_on_validation",
    "fit_training_only",
    "load_selected",
]
