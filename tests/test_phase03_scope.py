"""Phase 03 review gaps that can be closed without a second real archive."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from apps.agent.nodes import investigate
from apps.mission_data.adapter import AdapterError
from apps.mission_data.esa_ad import (
    import_lookalike_annotations,
    iter_lookalike_events,
)
from apps.mission_data.historical_cases import (
    HISTORICAL_CASE_DATASET_ID,
    HISTORICAL_CASE_MISSION_ID,
    evidence_for_scope,
)
from apps.mission_data.isolation import (
    GroundTruthRecord,
    GroundTruthStore,
    PredictionRecord,
)
from apps.mission_data.opssat_ad import load_opssat_ad_manifest, published_version
from apps.mission_data.readonly_pass import CitationError, require_report_channels

HIDDEN_CAUSE = "synthetic contactor weld"


def test_wrong_mission_returns_no_historical_case_evidence() -> None:
    assert evidence_for_scope(mission_id="ops-sat", dataset_ids=["opssat-ad"]) == []
    assert evidence_for_scope(mission_id=None, dataset_ids=None) == []
    rows = evidence_for_scope(
        mission_id=HISTORICAL_CASE_MISSION_ID,
        dataset_ids=[HISTORICAL_CASE_DATASET_ID],
    )
    assert {row["case_id"] for row in rows} == {
        "rd43-synthetic-known",
        "rd43-synthetic-unknown",
    }
    dumped = json.dumps(rows)
    assert HIDDEN_CAUSE not in dumped
    assert "cause" not in dumped


def test_report_must_name_a_queried_channel() -> None:
    with pytest.raises(CitationError, match="does not cite a queried channel"):
        require_report_channels(
            "The window was reviewed.",
            queried_channels={"CADC0872"},
            known_channels={"CADC0872", "CADC0873"},
        )


def test_partial_ground_truth_scope_returns_nothing() -> None:
    store = GroundTruthStore(
        [
            GroundTruthRecord(
                mission_id="ops-sat",
                dataset_id="opssat-ad",
                segment_id="seg-1",
                label_kind="anomaly",
                label_value=True,
                split="train",
                annotation_source="test",
                provenance_version="v1",
            )
        ]
    )
    prediction = PredictionRecord(
        run_id="run-scope",
        mission_id="ops-sat",
        dataset_id="opssat-ad",
        segment_id="seg-1",
        prediction={"score": 1},
        status="closed",
        closed_at="2026-11-27T00:00:00Z",
    )
    assert (
        store.join_predictions_to_labels(
            role="evaluator",
            run_id="run-scope",
            predictions=[prediction],
            dataset_ids=["opssat-ad"],
        )
        == []
    )
    assert (
        store.join_predictions_to_labels(
            role="evaluator",
            run_id="run-scope",
            predictions=[prediction],
            mission_id="ops-sat",
        )
        == []
    )


def test_investigate_forwards_scope_and_keeps_unscoped_calls(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    seen: list[dict] = []

    def _telemetry(*_args, **kwargs):
        seen.append(kwargs)
        return []

    monkeypatch.setattr("apps.agent.nodes.call_telemetry", _telemetry)
    monkeypatch.setattr("apps.agent.nodes.call_search_runbooks", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "apps.agent.nodes.call_search_postmortems", lambda *_a, **_k: []
    )
    base = {
        "incident_id": "scope-inc",
        "trace_id": "scope-inc",
        "subsystem": "Power",
        "risk": "low",
    }
    investigate({**base, "payload": {}})
    investigate(
        {
            **base,
            "payload": {
                "mission_id": "ops-sat",
                "metadata": {"dataset_id": "opssat-ad"},
            },
        }
    )
    assert seen[0]["mission_id"] is None
    assert seen[0]["dataset_ids"] is None
    assert seen[1]["mission_id"] == "ops-sat"
    assert seen[1]["dataset_ids"] == ["opssat-ad"]
    scoped = investigate(
        {
            **base,
            "payload": {
                "mission_id": HISTORICAL_CASE_MISSION_ID,
                "dataset_ids": [HISTORICAL_CASE_DATASET_ID],
            },
        }
    )
    assert "rd43-synthetic-known" in " ".join(scoped["hypotheses"])
    assert HIDDEN_CAUSE not in json.dumps(scoped["citations"])


def test_published_version_uses_the_zenodo_record_id() -> None:
    manifest = load_opssat_ad_manifest()
    version = published_version(manifest.zenodo_record_id)
    assert version == "zenodo-12588359"
    assert manifest.zenodo_doi not in version


def test_annotation_records_keep_the_channel() -> None:
    _report, records = import_lookalike_annotations()
    assert records
    assert {item.channel for item in records} == {"channel_1"}


def test_numeric_slice_uses_the_row_channel(tmp_path: Path) -> None:
    mission = tmp_path / "mission1"
    mission.mkdir()
    (mission / "telemetry.csv").write_text(
        "timestamp,channel,value\n2020-01-01 00:00:00,channel_status,NOMINAL\n",
        encoding="utf-8",
    )
    with pytest.raises(AdapterError, match="not a numeric"):
        list(iter_lookalike_events("mission1", source_dir=tmp_path))


def test_scoped_investigation_cites_a_failure_mode_without_a_procedure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("apps.agent.nodes.call_telemetry", lambda *_a, **_k: [])
    monkeypatch.setattr("apps.agent.nodes.call_search_runbooks", lambda *_a, **_k: [])
    monkeypatch.setattr(
        "apps.agent.nodes.call_search_postmortems", lambda *_a, **_k: []
    )
    out = investigate(
        {
            "incident_id": "battery-inc",
            "trace_id": "battery-inc",
            "subsystem": "battery",
            "risk": "low",
            "payload": {
                "mission_id": "ops-sat",
                "dataset_ids": ["opssat-ad"],
            },
        }
    )
    dumped = json.dumps(out["citations"])
    assert "nasa-llis-2046" in dumped
    assert "No public corrective action is stored" not in dumped
    assert "change_config" not in dumped
