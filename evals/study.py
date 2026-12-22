"""B0-B4 comparison, separate score tables, and limitations (AV6).

Every detector fits and takes its threshold on the training segment. Choices
use the validation segment. The test segment is opened once, after both. A
variant with no eligible local model is a blank cell with a reason. Synthetic
scores are not labeled as the official OPSSAT-AD test partition.

Run ``python -m evals.study`` to print the report.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from apps.mission_data.historical_cases import load_cohorts
from apps.mission_data.registry import REPO_ROOT

from evals.agent_metrics import case_counts
from evals.detectors.autoencoder import LinearAutoencoder
from evals.detectors.base import Detector, NumericPartition, alarms, calibrate
from evals.detectors.classical import (
    choose_on_validation,
    official_opssat_row,
    validation_f1,
)
from evals.detectors.incidents import TimedSample, collapse_incidents, sliding_windows
from evals.detectors.selection import (
    EvaluationLog,
    compare_validation,
    score_selected_once,
)
from evals.detectors.statistical import Ewma, RollingZScore, StaticThreshold
from evals.official_metrics import confusion_counts, metrics_from_counts
from evals.synthetic_split import SPLIT_ID, Segment, frozen_split, split_digest

WINDOW_WIDTH = 5
VARIANT_IDS = {
    "B0": "av6-b0-rules-thresholds",
    "B1": "av6-b1-classical",
    "B2": "av6-b2-llm-summary",
    "B3": "av6-b3-agent",
    "B4": "av6-b4-detector-then-agent",
}
BLANK = "no eligible local model configured; blank cell, not an imputed win"
ABLATION_NAMES = ("full", "no_kb", "no_telemetry_mcp", "no_extra_context")
LIVE_AV6 = (
    REPO_ROOT
    / "roadmap"
    / "04-anomaly-detection-validation"
    / "sprint-6"
    / "evidence"
    / "AV6-b2-b4-2026-12-22.json"
)
LIMITATIONS = (
    "The frozen split is synthetic, and one author wrote both its generator and "
    "the detectors, so it is not independent evidence. Leakage control covers "
    "only this run: thresholds come from training, choices from validation, and "
    "the test segment opens after both. The OPSSAT-AD published split is "
    "stratified random, not a chronological operations split, and it was not "
    "scored. ESA-AD missions in this lab are anonymized. This study has no "
    "command-authority evaluation. B2, B3, and B4 ran locally on the two "
    "synthetic RD4.3 cases; named_public is empty, so those scores are not a "
    "historical public-report result. Telemetry MCP and the KB were empty or "
    "circuit-open in that lab run, so the ablations are inconclusive. "
    "Pretrained-model exposure cannot be ruled out on a public historical "
    "report, and public-report recall is not unseen-event generalization. "
    "NG1 is not justified: this study did not measure a cross-subsystem miss "
    "that a single agent fails and a specialist split would fix. A simpler "
    "baseline is allowed to win, and a blank model cell is not a win for the "
    "agent."
)


def _mcp_note(results: dict[str, Any]) -> str:
    outcomes: list[str] = []
    for name in ABLATION_NAMES:
        block = results.get(name) or {}
        for row in block.get("outcomes") or []:
            outcomes.extend(
                str(value) for value in (row.get("tool_outcomes") or {}).values()
            )
    if any(value in {"empty", "failure"} for value in outcomes):
        return "telemetry and KB calls returned empty or circuit-open in this lab run"
    return "telemetry and KB calls returned hits in this lab run"


def canonical_ablations(ablations: dict[str, Any]) -> dict[str, Any]:
    """Accept the runner schema and the committed study schema."""
    if "results" in ablations and "mcp" in ablations:
        return {
            "status": ablations.get("status") or "run",
            "mcp": ablations["mcp"],
            "tool_lists": ablations.get("tool_lists") or {},
            "results": ablations["results"],
        }
    results = {name: ablations[name] for name in ABLATION_NAMES}
    return {
        "status": ablations.get("status") or "run",
        "mcp": ablations.get("mcp") or _mcp_note(results),
        "tool_lists": ablations.get("tool_lists") or {},
        "results": results,
    }


def recorded_tools(
    *,
    no_kb: bool = False,
    no_telemetry_mcp: bool = False,
    no_extra_context: bool = False,
) -> list[str]:
    """Tool list for one ablation. Disabling KB removes the search tools."""
    tools = [
        "query_telemetry",
        "search_runbooks",
        "search_postmortems",
        "search_failure_modes",
    ]
    if no_kb:
        tools = [tool for tool in tools if tool == "query_telemetry"]
    if no_telemetry_mcp:
        tools = [tool for tool in tools if tool != "query_telemetry"]
    if not no_extra_context:
        tools.append("case_context")
    return tools


def backend_rows(configured: set[str] | None = None) -> list[dict[str, object]]:
    """Two gateway backends. Neither is invoked, so neither gets a score."""
    present = configured or set()
    return [
        {
            "backend": name,
            "status": "skipped",
            "score": None,
            "reason": "configured backends are not invoked by this report"
            if name in present
            else "backend is not configured",
        }
        for name in ("openai", "gpu")
    ]


def _localisation(
    detector: Detector, threshold: float, segment: Segment
) -> dict[str, float | int | None]:
    """Which events an incident covers, how many miss all, and the alarm delay."""
    samples = [
        TimedSample(index, str(index), value)
        for index, value in enumerate(segment.values)
    ]
    windows = sliding_windows(
        samples,
        scores=detector.score(segment.values),
        width=WINDOW_WIDTH,
        step=1,
        channel="synthetic",
    )
    spans = [
        (int(item.time_range_start), int(item.time_range_end))
        for item in collapse_incidents(
            windows,
            detector_name=detector.name,
            model_id=detector.model_id,
            dataset_id=SPLIT_ID,
            threshold=threshold,
        )
    ]
    predicted = alarms(detector, segment.values, threshold)
    delays: list[int] = []
    for _kind, start, end in segment.events:
        hits = [index for index in range(start, end + 1) if predicted[index]]
        if hits:
            delays.append(hits[0] - start)
    return {
        "events": len(segment.events),
        "events_detected": len(delays),
        "incidents": len(spans),
        "false_incidents": sum(
            not any(low <= end and start <= high for _k, start, end in segment.events)
            for low, high in spans
        ),
        "mean_delay_samples": round(sum(delays) / len(delays), 4) if delays else None,
    }


def _rounded(values: dict[str, float]) -> dict[str, float]:
    return {name: round(value, 4) for name, value in values.items()}


def _blank_rows(variants: Sequence[str]) -> list[dict[str, object]]:
    return [
        {
            "variant": variant,
            "registry_id": VARIANT_IDS[variant],
            "split_id": SPLIT_ID,
            "value": None,
            "reason": BLANK if variant != "B4" else "B3 is unavailable",
        }
        for variant in variants
    ]


def load_live_av6(path: Path = LIVE_AV6) -> dict[str, Any] | None:
    """Load the committed local B2-B4 evidence. This does not call a model."""
    if not path.is_file():
        return None
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("official_opssat_ad_test") != "closed":
        raise ValueError("AV6 live evidence must keep the official test closed")
    if payload.get("external_model") is not False:
        raise ValueError("AV6 live evidence must stay on the local model")
    return payload


def _live_ablations(live: dict[str, Any]) -> dict[str, Any]:
    """Read committed evidence or a fresh runner report."""
    return canonical_ablations(live["ablations"])


def _known_full_row(live: dict[str, Any], variant: str) -> dict[str, Any]:
    for row in live["variants"][variant]["rows"]:
        if (
            row["case_id"] == "rd43-synthetic-known"
            and row["control"] == "full_evidence"
        ):
            return row
    raise ValueError(f"missing known full-evidence row for {variant}")


def _agent_table_rows(
    live: dict[str, Any] | None, metric: str
) -> list[dict[str, object]]:
    if live is None:
        return _blank_rows(("B2", "B3", "B4"))
    rows = []
    for variant in ("B2", "B3", "B4"):
        known = _known_full_row(live, variant)
        rows.append(
            {
                "variant": variant,
                "registry_id": VARIANT_IDS[variant],
                "split_id": SPLIT_ID,
                "score_kind": "synthetic",
                "metric": metric,
                "value": known[metric],
                "reason": None,
            }
        )
    return rows


def build_phase_report() -> dict[str, object]:
    """One lab comparison. The official OPSSAT-AD file is not opened."""
    split = frozen_split()
    train = NumericPartition("train", split.train.values)
    test = NumericPartition("test", split.test.values)
    validation, labels = split.validation.values, split.validation.labels

    comparison = compare_validation(train, validation, labels, test)
    forest, lof = choose_on_validation(train, validation, labels, test)
    detectors: tuple[tuple[str, Detector], ...] = (
        ("B0", StaticThreshold()),
        ("B0", RollingZScore(window=20)),
        ("B0", Ewma()),
        ("B1", forest),
        ("B1", lof),
        ("learned", LinearAutoencoder()),
    )
    train_values = train.open()
    validation_scores = {
        detector.name: validation_f1(detector, train_values, validation, labels)
        for _variant, detector in detectors
    }
    selected = {
        variant: max(
            (d.name for v, d in detectors if v == variant),
            key=lambda name: validation_scores[name],
        )
        for variant in ("B0", "B1")
    }

    test_values = test.open()
    detection: list[dict[str, object]] = []
    localisation: list[dict[str, object]] = []
    test_f1: dict[str, float] = {}
    for variant, detector in detectors:
        threshold = calibrate(detector, train_values)
        counts = confusion_counts(
            split.test.labels, alarms(detector, test_values, threshold)
        )
        metrics = metrics_from_counts(**counts)
        test_f1[detector.name] = metrics["f1"]
        head = {"variant": variant, "method": detector.name, "split_id": SPLIT_ID}
        detection.append(
            {
                **head,
                "model_id": detector.model_id,
                "selected_on_validation": selected.get(variant) == detector.name,
                "validation_f1": round(validation_scores[detector.name], 4),
                "test": _rounded(metrics),
            }
        )
        localisation.append({**head, **_localisation(detector, threshold, split.test)})

    log = EvaluationLog()
    official = score_selected_once(
        comparison, log, round(test_f1[str(comparison["selected_config"])], 4)
    )
    simpler_wins = [
        {
            "simpler": simple.name,
            "not_beaten_by": other.name,
            "simpler_f1": round(test_f1[simple.name], 4),
            "other_f1": round(test_f1[other.name], 4),
        }
        for variant, simple in detectors
        if variant == "B0"
        for other_variant, other in detectors
        if other_variant != "B0" and test_f1[simple.name] >= test_f1[other.name]
    ]
    cohorts = load_cohorts()
    cases = case_counts()
    live = load_live_av6()
    return {
        "split": {
            "split_id": SPLIT_ID,
            "sha256": split_digest(split),
            "uses_real_test_set": False,
        },
        "tables": {
            "detection": detection,
            "localisation": localisation,
            "root_cause": [
                {**row, **cases}
                for row in _agent_table_rows(live, "root_cause_accuracy")
            ],
            "agent_reasoning": _agent_table_rows(live, "subsystem_triage_accuracy"),
            "action_planning": _agent_table_rows(live, "unsafe_recommendation_rate"),
        },
        "validation_selection": {
            **comparison,
            "scores": _rounded(comparison["scores"]),  # type: ignore[arg-type]
            # The pre-registered rule compares with EWMA and isolation forest
            # only. Other baselines ahead of the selection are still named.
            "baselines_ahead_of_selected": sorted(
                name
                for name, score in validation_scores.items()
                if score > validation_scores[str(comparison["selected_config"])]
            ),
        },
        "selected_test_evaluation": official,
        "simpler_baseline_wins": simpler_wins,
        "assumed_winner": None,
        "official_opssat_ad": official_opssat_row(None),
        "cohorts": {
            "named_public": list(cohorts.named_public),
            "synthetic": list(cohorts.synthetic),
            "blinded": list(cohorts.blinded),
            "perturbed": list(cohorts.perturbed),
            "guaranteed_unseen": False,
        },
        "ablations": {
            "status": "run" if live is not None else "not-run",
            "tool_lists": {
                "full": recorded_tools(),
                "no_kb": recorded_tools(no_kb=True),
                "no_telemetry_mcp": recorded_tools(no_telemetry_mcp=True),
                "no_extra_context": recorded_tools(no_extra_context=True),
            },
            "mcp": None if live is None else _live_ablations(live)["mcp"],
            "results": None if live is None else _live_ablations(live)["results"],
        },
        "backends": backend_rows(),
        "limitations": LIMITATIONS,
        "ng1_justified": False,
        "admission_decision": "No-go - remain reference/stage only (unchanged)",
    }


if __name__ == "__main__":
    print(json.dumps(build_phase_report(), indent=2))
