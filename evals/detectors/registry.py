"""Local detector registry, rollback, and drift (AV4.2).

Rollback selects the previous id. It does not retrain. Drift opens an incident
or a log and leaves the weights untouched. No model host is called.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from evals.detectors.base import DetectorError


@dataclass(frozen=True)
class ModelEntry:
    model_id: str
    dataset_id: str
    metric_snapshot: dict[str, float]
    previous_id: str | None
    weights: tuple[float, ...]


class DetectorModelRegistry:
    def __init__(self) -> None:
        self.entries: dict[str, ModelEntry] = {}
        self.active_id: str | None = None

    def register(self, entry: ModelEntry) -> None:
        if not entry.model_id or not entry.dataset_id:
            raise DetectorError("a registry entry needs a model id and a dataset id")
        if entry.previous_id is not None and entry.previous_id not in self.entries:
            raise DetectorError("rollback target is not registered")
        self.entries[entry.model_id] = entry
        self.active_id = entry.model_id

    def rollback(self) -> str:
        if self.active_id is None:
            raise DetectorError("rollback needs an active model")
        previous = self.entries[self.active_id].previous_id
        if previous is None:
            raise DetectorError("the active model has no previous id")
        self.active_id = previous
        return previous

    def save(self, path: Path) -> None:
        """Write the registry to a local file. Weights only, no training rows."""
        payload = {
            "active_id": self.active_id,
            "entries": [asdict(entry) for entry in self.entries.values()],
        }
        path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")

    @classmethod
    def load(cls, path: Path) -> DetectorModelRegistry:
        payload = json.loads(path.read_text(encoding="utf-8"))
        registry = cls()
        for item in payload["entries"]:
            item["weights"] = tuple(item["weights"])
            registry.register(ModelEntry(**item))
        if payload["active_id"] not in registry.entries:
            raise DetectorError("the active model is not registered")
        registry.active_id = payload["active_id"]
        return registry

    def drift(
        self,
        recent: Sequence[float],
        *,
        training_mean: float,
        training_std: float,
    ) -> dict[str, object]:
        if self.active_id is None:
            raise DetectorError("drift needs an active model")
        before = self.entries[self.active_id].weights
        if not recent or training_std < 0.0:
            raise DetectorError("drift needs recent values and a training scale")
        center = sum(recent) / len(recent)
        shifted = abs(center - training_mean) > 3.0 * training_std
        after = self.entries[self.active_id].weights
        return {
            "drift": shifted,
            "incident": {"kind": "drift", "model_id": self.active_id}
            if shifted
            else None,
            "log": None if shifted else {"kind": "stable", "model_id": self.active_id},
            "weights_changed": before != after,
            "retrained": False,
        }


def load_active_model(path: Path) -> ModelEntry:
    """Load the registry file and return the active entry. No retraining."""
    registry = DetectorModelRegistry.load(path)
    if registry.active_id is None:
        raise DetectorError("the registry has no active model")
    return registry.entries[registry.active_id]


def main() -> None:
    """Print the active model id from a local registry file."""
    import argparse

    parser = argparse.ArgumentParser(description="Load the active detector model id")
    parser.add_argument("registry")
    args = parser.parse_args()
    entry = load_active_model(Path(args.registry))
    print(entry.model_id)


if __name__ == "__main__":
    main()
