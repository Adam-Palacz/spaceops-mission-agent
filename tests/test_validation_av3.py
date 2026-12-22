"""AV3 selection note, training, and one test evaluation."""

from __future__ import annotations

from pathlib import Path

from evals.detectors.autoencoder import SELECTION_NOTE, load_selected
from evals.detectors.base import NumericPartition
from evals.detectors.selection import (
    EvaluationLog,
    compare_validation,
    score_selected_once,
)
from evals.synthetic_split import frozen_split


def test_training_lowers_the_reconstruction_loss() -> None:
    model = load_selected("linear_autoencoder")
    model.fit(frozen_split().train.values)
    assert model.final_loss < model.initial_loss / 2
    scored = model.score([10.0, 16.0, float("nan")])
    assert scored[1].score > scored[0].score
    assert scored[2].score is None


def test_rejected_architectures_have_no_module() -> None:
    root = Path("evals/detectors")
    source = "\n".join(path.read_text(encoding="utf-8") for path in root.glob("*.py"))
    assert "import torch" not in source
    assert "class Lstm" not in source
    assert "class Transformer" not in source
    for name in SELECTION_NOTE["rejected"]:
        try:
            load_selected(name)
        except ValueError as exc:
            assert "rejected" in str(exc)
        else:
            raise AssertionError(name)


def test_one_official_test_evaluation_then_contaminated() -> None:
    split = frozen_split()
    train = NumericPartition("train", split.train.values)
    test = NumericPartition("test", split.test.values)
    comparison = compare_validation(
        train, split.validation.values, split.validation.labels, test
    )
    assert not test.opened
    assert comparison["promoted_into_agent"] is False
    log = EvaluationLog()
    first = score_selected_once(comparison, log, 0.5)
    other = log.record("another-configuration", 0.9)
    assert first["status"] == "official"
    assert other["status"] == "contaminated"
    learned = comparison["scores"]["linear_autoencoder"]
    assert comparison["keep_learned_model"] is (
        learned > comparison["scores"]["ewma"]
        and learned > comparison["scores"]["isolation_forest"]
    )
