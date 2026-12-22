"""Windows, incidents, and a read-only agent start (AV4.1).

Overlapping windows on one channel collapse into one open incident. Severity
is a label on that incident. It does not authorize an action. The detector
modules do not call OPA or a write client.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from apps.mission_data.isolation import READONLY_TOOL_PROFILE

from evals.detectors.base import DetectorError, ScoredWindow, as_finite
from evals.detectors.registry import load_active_model

AgentStarter = Callable[[str, dict[str, object]], dict[str, object]]


@dataclass(frozen=True)
class TimedSample:
    index: int
    ts: str
    value: float | None
    late: bool = False


@dataclass(frozen=True)
class DetectorWindow:
    start: int
    end: int
    channel: str
    score: float | None
    ts_start: str
    ts_end: str
    missing_indexes: tuple[int, ...]
    late_indexes: tuple[int, ...]


@dataclass(frozen=True)
class DetectorIncident:
    incident_id: str
    detector_name: str
    model_id: str
    severity: str
    channel: str
    time_range_start: str
    time_range_end: str
    dataset_id: str
    authorizes_action: bool = False

    def payload(self) -> dict[str, object]:
        return {
            "incident_id": self.incident_id,
            "detector_name": self.detector_name,
            "model_id": self.model_id,
            "severity": self.severity,
            "channel": self.channel,
            "time_range_start": self.time_range_start,
            "time_range_end": self.time_range_end,
            "dataset_id": self.dataset_id,
            "tool_profile": READONLY_TOOL_PROFILE,
            "authorizes_action": self.authorizes_action,
        }


def sliding_windows(
    samples: Sequence[TimedSample],
    *,
    scores: Sequence[ScoredWindow],
    width: int,
    step: int,
    channel: str,
) -> list[DetectorWindow]:
    """Slide a window over detector scores. Missing points stay marked."""
    if width < 1 or step < 1:
        raise DetectorError("a window needs a positive width and step")
    if len(scores) != len(samples):
        raise DetectorError("a window needs one detector score per sample")
    windows: list[DetectorWindow] = []
    start = 0
    while start + width <= len(samples):
        chunk = list(samples[start : start + width])
        scored = [
            item.score
            for item in scores[start : start + width]
            if item.score is not None
        ]
        windows.append(
            DetectorWindow(
                start=chunk[0].index,
                end=chunk[-1].index,
                channel=channel,
                score=max(scored) if scored else None,
                ts_start=chunk[0].ts,
                ts_end=chunk[-1].ts,
                missing_indexes=tuple(
                    sample.index for sample in chunk if as_finite(sample.value) is None
                ),
                late_indexes=tuple(sample.index for sample in chunk if sample.late),
            )
        )
        start += step
    return windows


def collapse_incidents(
    windows: Sequence[DetectorWindow],
    *,
    detector_name: str,
    model_id: str,
    dataset_id: str,
    threshold: float,
) -> list[DetectorIncident]:
    """Collapse overlapping hot windows on the same channel."""
    hot = [
        window
        for window in windows
        if window.score is not None and window.score > threshold
    ]
    ordered = sorted(hot, key=lambda window: (window.channel, window.start, window.end))
    incidents: list[DetectorIncident] = []
    current: list[DetectorWindow] = []
    for window in ordered:
        if not current:
            current = [window]
            continue
        covered_to = max(item.end for item in current)
        overlaps = window.channel == current[0].channel and window.start <= covered_to
        if overlaps:
            current.append(window)
            continue
        incidents.append(
            _incident(
                current, detector_name, model_id, dataset_id, len(incidents), threshold
            )
        )
        current = [window]
    if current:
        incidents.append(
            _incident(
                current, detector_name, model_id, dataset_id, len(incidents), threshold
            )
        )
    return incidents


def _incident(
    windows: Sequence[DetectorWindow],
    detector_name: str,
    model_id: str,
    dataset_id: str,
    number: int,
    threshold: float,
) -> DetectorIncident:
    peak = max(window.score or 0.0 for window in windows)
    last = max(windows, key=lambda window: window.end)
    return DetectorIncident(
        incident_id=f"det-{windows[0].channel}-{number}",
        detector_name=detector_name,
        model_id=model_id,
        severity="high" if peak >= 2.0 * threshold else "low",
        channel=windows[0].channel,
        time_range_start=windows[0].ts_start,
        time_range_end=last.ts_end,
        dataset_id=dataset_id,
    )


def start_readonly_agent(
    incident: DetectorIncident, starter: AgentStarter
) -> dict[str, object]:
    """Hand one incident to the existing agent under the read-only profile."""
    result = starter(incident.incident_id, incident.payload())
    return {
        "trace": [incident.detector_name, incident.incident_id, "agent"],
        "model_id": incident.model_id,
        "tool_profile": READONLY_TOOL_PROFILE,
        "run_id": result.get("run_id"),
        "authorizes_action": False,
    }


def pipeline_starter(incident_id: str, payload: dict[str, object]) -> dict[str, object]:
    """Start the existing agent graph. The detector itself does not call it."""
    from apps.agent.graph import run_pipeline

    return run_pipeline(incident_id, payload, replay_source="detector")


def incidents_from_registry(
    registry_path: Path,
    windows: list[DetectorWindow],
    *,
    detector_name: str,
    dataset_id: str,
    threshold: float,
) -> list[DetectorIncident]:
    """Build incidents with the model id the registry currently loads."""
    entry = load_active_model(registry_path)
    if entry.dataset_id != dataset_id:
        raise DetectorError("registry dataset does not match the incident dataset")
    return collapse_incidents(
        windows,
        detector_name=detector_name,
        model_id=entry.model_id,
        dataset_id=dataset_id,
        threshold=threshold,
    )
