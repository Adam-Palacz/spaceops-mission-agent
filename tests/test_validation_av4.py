"""AV4 incidents, read-only start, rollback, and drift."""

from __future__ import annotations

from pathlib import Path

from apps.agent.graph import pipeline_tool_profile
from apps.mission_data.isolation import READONLY_TOOL_PROFILE

from evals.av4_run import REGISTRY_PATH, run_av4
from evals.detectors.base import ScoredWindow
from evals.detectors.incidents import (
    TimedSample,
    collapse_incidents,
    incidents_from_registry,
    pipeline_starter,
    sliding_windows,
    start_readonly_agent,
)
from evals.detectors.registry import (
    DetectorModelRegistry,
    ModelEntry,
    load_active_model,
)


def _scores(samples: list[TimedSample], values: list[float | None]) -> list:
    return [
        ScoredWindow(item.index, item.index, value, "test")
        for item, value in zip(samples, values, strict=True)
    ]


def test_windows_take_the_detector_score_not_the_raw_value() -> None:
    samples = [TimedSample(0, "t0", 900.0), TimedSample(1, "t1", 900.0)]
    windows = sliding_windows(
        samples,
        scores=_scores(samples, [0.2, 0.3]),
        width=2,
        step=1,
        channel="battery",
    )
    assert windows[0].score == 0.3


def test_an_unknown_tool_profile_still_restricts() -> None:
    for declared in ("read_only", "readonly", "", None, 7):
        assert pipeline_tool_profile({"tool_profile": declared}) == (
            READONLY_TOOL_PROFILE
        )
    assert pipeline_tool_profile({}) == ""
    assert pipeline_tool_profile(None) == ""


def test_overlapping_windows_collapse_and_keep_missing_points() -> None:
    samples = [
        TimedSample(0, "t0", 0.1),
        TimedSample(1, "t1", None),
        TimedSample(2, "t2", 2.0),
        TimedSample(3, "t3", 2.0, late=True),
    ]
    windows = sliding_windows(
        samples,
        scores=_scores(samples, [0.1, None, 2.0, 2.0]),
        width=2,
        step=1,
        channel="battery",
    )
    assert windows[0].missing_indexes == (1,)
    assert windows[0].score == 0.1
    incidents = collapse_incidents(
        windows,
        detector_name="static_threshold",
        model_id="static-threshold-train-center",
        dataset_id="synthetic-stand-in",
        threshold=1.0,
    )
    assert len(incidents) == 1
    assert incidents[0].channel == "battery"
    assert incidents[0].authorizes_action is False
    assert incidents[0].model_id == "static-threshold-train-center"


def test_detector_package_has_no_gitops_client() -> None:
    root = Path("evals/detectors")
    for path in root.glob("*.py"):
        assert "gitops" not in path.read_text(encoding="utf-8").casefold()


def test_readonly_start_reaches_the_agent_profile() -> None:
    samples = [TimedSample(0, "t0", 3.0), TimedSample(1, "t1", 3.0)]
    windows = sliding_windows(
        samples,
        scores=_scores(samples, [3.0, 3.0]),
        width=1,
        step=1,
        channel="battery",
    )
    incident = collapse_incidents(
        windows,
        detector_name="ewma",
        model_id="ewma-a0.3",
        dataset_id="synthetic-stand-in",
        threshold=1.0,
    )[0]
    seen: dict[str, object] = {}

    def starter(incident_id: str, payload: dict[str, object]) -> dict[str, object]:
        seen["incident_id"] = incident_id
        seen["profile"] = pipeline_tool_profile(payload)
        return {"run_id": "run-av4"}

    trace = start_readonly_agent(incident, starter)
    assert seen["profile"] == READONLY_TOOL_PROFILE
    assert trace["trace"] == ["ewma", incident.incident_id, "agent"]
    assert trace["model_id"] == "ewma-a0.3"
    assert trace["run_id"] == "run-av4"


def test_rollback_changes_the_loaded_id_and_drift_keeps_weights(
    tmp_path: Path,
) -> None:
    registry = DetectorModelRegistry()
    registry.register(ModelEntry("v1", "synthetic-stand-in", {"f1": 0.5}, None, (1.0,)))
    registry.register(ModelEntry("v2", "synthetic-stand-in", {"f1": 0.6}, "v1", (2.0,)))
    assert registry.rollback() == "v1"
    assert registry.active_id == "v1"
    registry.save(tmp_path / "detectors.json")
    registry = DetectorModelRegistry.load(tmp_path / "detectors.json")
    assert registry.active_id == "v1"
    loaded = load_active_model(tmp_path / "detectors.json")
    assert loaded.model_id == "v1"
    result = registry.drift([9.0, 9.0], training_mean=0.0, training_std=1.0)
    assert result["drift"] is True
    assert result["weights_changed"] is False
    assert result["retrained"] is False
    assert registry.entries["v2"].weights == (2.0,)


def test_pipeline_loads_the_registry_id_after_rollback(tmp_path: Path) -> None:
    registry = DetectorModelRegistry.load(REGISTRY_PATH)
    assert load_active_model(REGISTRY_PATH).model_id == "v2"
    registry.rollback()
    path = tmp_path / "detectors.json"
    registry.save(path)
    assert load_active_model(path).model_id == "v1"
    samples = [TimedSample(0, "t0", 3.0), TimedSample(1, "t1", 3.0)]
    windows = sliding_windows(
        samples,
        scores=_scores(samples, [3.0, 3.0]),
        width=2,
        step=1,
        channel="battery",
    )
    incidents = incidents_from_registry(
        path,
        windows,
        detector_name="static_threshold",
        dataset_id="synthetic-stand-in",
        threshold=1.0,
    )
    assert incidents[0].model_id == "v1"


def test_stub_run_starts_the_agent_from_the_loaded_incident() -> None:
    def starter(incident_id: str, payload: dict[str, object]) -> dict[str, object]:
        assert payload["tool_profile"] == READONLY_TOOL_PROFILE
        assert payload["model_id"] == "v2"
        return {"run_id": f"stub-{incident_id}"}

    report = run_av4(live=False, starter=starter)
    assert report["trace"][0] == "static_threshold"
    assert report["trace"][-1] == "agent"
    assert report["loaded_model_id"] == "v2"
    assert report["incident_model_id"] == "v2"
    assert report["rollback_id"] == "v1"
    assert report["tool_profile"] == READONLY_TOOL_PROFILE
    assert report["authorizes_action"] is False
    assert report["external_model"] is False
    assert report["official_opssat_ad_test"] == "closed"


def test_pipeline_starter_uses_the_existing_graph(monkeypatch) -> None:
    from apps.agent import nodes

    def _gateway(**_kwargs) -> dict:
        return {
            "content": "Power medium",
            "usage": {"total_tokens": 1},
            "latency_ms": 1,
            "model_id": "stub",
            "provider": "local",
        }

    monkeypatch.setattr(nodes, "gateway_generate", _gateway)
    result = pipeline_starter(
        "det-battery-0",
        {
            "tool_profile": READONLY_TOOL_PROFILE,
            "model_id": "v2",
            "channel": "battery",
        },
    )
    assert result.get("run_id")
    assert result.get("tool_profile") == READONLY_TOOL_PROFILE
