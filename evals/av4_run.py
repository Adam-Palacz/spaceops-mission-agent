"""AV4 lab path: load the registry, build an incident, start the agent.

The detector modules do not call OPA or GitOps. A live run patches the agent
generate call to the frozen loopback model. CI injects a starter and does not
call Ollama. The official OPSSAT-AD test stays closed.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from apps.mission_data.isolation import READONLY_TOOL_PROFILE
from apps.mission_data.registry import REPO_ROOT
from evals.av5_freeze import load_model_freeze
from evals.detectors.base import ScoredWindow
from evals.detectors.incidents import (
    AgentStarter,
    TimedSample,
    incidents_from_registry,
    pipeline_starter,
    sliding_windows,
    start_readonly_agent,
)
from evals.detectors.registry import DetectorModelRegistry, load_active_model
from evals.local_llm import local_ollama_agent

REGISTRY_PATH = REPO_ROOT / "scoring" / "av4" / "registry.json"
DATASET_ID = "synthetic-stand-in"


def _windows() -> list:
    samples = [
        TimedSample(0, "2020-01-01T00:00:00Z", 3.0),
        TimedSample(1, "2020-01-01T00:01:00Z", 3.0),
        TimedSample(2, "2020-01-01T00:02:00Z", None),
    ]
    scores = [
        ScoredWindow(
            item.index,
            item.index,
            3.0 if item.value is not None else None,
            "av4",
        )
        for item in samples
    ]
    return sliding_windows(
        samples,
        scores=scores,
        width=2,
        step=1,
        channel="battery",
    )


def run_av4(
    *,
    live: bool = False,
    starter: AgentStarter | None = None,
    registry_path: Path | None = None,
) -> dict[str, Any]:
    """Load the active model, collapse one incident, and start the agent."""
    path = registry_path or REGISTRY_PATH
    loaded = load_active_model(path)
    registry = DetectorModelRegistry.load(path)
    previous = registry.rollback()
    incidents = incidents_from_registry(
        path,
        _windows(),
        detector_name="static_threshold",
        dataset_id=DATASET_ID,
        threshold=1.0,
    )
    if len(incidents) != 1:
        raise RuntimeError("AV4 expected one collapsed incident")
    incident = incidents[0]
    if incident.model_id != loaded.model_id:
        raise RuntimeError("incident model id does not match the loaded registry id")
    if incident.authorizes_action:
        raise RuntimeError("severity must not authorize an action")

    if live:
        freeze = load_model_freeze()
        with local_ollama_agent():
            trace = start_readonly_agent(incident, pipeline_starter)
        model = freeze["model"]
        runner = "pipeline_local_ollama"
    else:
        if starter is None:
            raise RuntimeError("AV4 CI needs a starter; it does not call the model")
        trace = start_readonly_agent(incident, starter)
        model = "stub"
        runner = "stub_starter"

    return {
        "task": "AV4",
        "trace": trace["trace"],
        "incident_id": incident.incident_id,
        "detector_name": incident.detector_name,
        "loaded_model_id": loaded.model_id,
        "incident_model_id": incident.model_id,
        "rollback_id": previous,
        "tool_profile": READONLY_TOOL_PROFILE,
        "run_id": trace.get("run_id"),
        "authorizes_action": False,
        "severity": incident.severity,
        "channel": incident.channel,
        "dataset_id": incident.dataset_id,
        "model": model,
        "endpoint": "loopback" if live else "none",
        "external_model": False,
        "runner": runner,
        "official_opssat_ad_test": "closed",
        "admission_decision": "No-go - remain reference/stage only (unchanged)",
    }


def main() -> None:
    report = run_av4(live=True)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
