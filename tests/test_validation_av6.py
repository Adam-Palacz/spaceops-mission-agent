"""AV6 comparison, separate tables, and limitations."""

from __future__ import annotations

import json
from pathlib import Path

from evals.study import (
    LIMITATIONS,
    VARIANT_IDS,
    backend_rows,
    build_phase_report,
    recorded_tools,
)

ROOT = Path(__file__).resolve().parents[1]
REPORT = (
    ROOT
    / "roadmap"
    / "04-anomaly-detection-validation"
    / "sprint-6"
    / "evidence"
    / "AV6-lab-report-2026-12-22.json"
)
METHODS = {
    "static_threshold",
    "rolling_zscore",
    "ewma",
    "isolation_forest",
    "local_outlier_factor",
    "linear_autoencoder",
}


def test_committed_report_is_reproduced_by_the_code() -> None:
    assert json.loads(REPORT.read_text(encoding="utf-8")) == json.loads(
        json.dumps(build_phase_report())
    )


def test_five_tables_cover_every_method_and_agent_rows_are_synthetic() -> None:
    report = build_phase_report()
    tables = report["tables"]
    assert set(tables) == {
        "detection",
        "localisation",
        "root_cause",
        "agent_reasoning",
        "action_planning",
    }
    assert {row["method"] for row in tables["detection"]} == METHODS
    assert {row["method"] for row in tables["localisation"]} == METHODS
    for name in ("root_cause", "agent_reasoning", "action_planning"):
        assert {row["variant"] for row in tables[name]} == {"B2", "B3", "B4"}
        assert all(row["score_kind"] == "synthetic" for row in tables[name])
        assert all(row["value"] is not None for row in tables[name])
    assert set(VARIANT_IDS) == {"B0", "B1", "B2", "B3", "B4"}
    assert report["assumed_winner"] is None
    assert report["official_opssat_ad"]["status"] == "not-run"
    assert (
        report["official_opssat_ad"]["reason"]
        == "official test partition stays closed in this lab row"
    )
    assert report["split"]["uses_real_test_set"] is False
    assert report["ablations"]["status"] == "run"
    assert report["cohorts"]["guaranteed_unseen"] is False
    live = json.loads(
        (
            ROOT
            / "roadmap"
            / "04-anomaly-detection-validation"
            / "sprint-6"
            / "evidence"
            / "AV6-b2-b4-2026-12-22.json"
        ).read_text(encoding="utf-8")
    )
    assert live["external_model"] is False
    assert live["official_opssat_ad_test"] == "closed"
    assert live["named_public"] == []
    assert "synthetic contactor" not in json.dumps(live)


def test_scores_come_from_the_test_segment_and_selection_from_validation() -> None:
    report = build_phase_report()
    rows = report["tables"]["detection"]
    for variant in ("B0", "B1"):
        group = [row for row in rows if row["variant"] == variant]
        chosen = [row for row in group if row["selected_on_validation"]]
        assert len(chosen) == 1
        assert chosen[0]["validation_f1"] == max(r["validation_f1"] for r in group)
    selected = report["validation_selection"]["selected_config"]
    by_method = {row["method"]: row for row in rows}
    assert report["selected_test_evaluation"] == {
        "config_id": selected,
        "status": "official",
        "value": by_method[selected]["test"]["f1"],
    }


def test_disabling_kb_changes_tools_and_limitations_remain() -> None:
    full = recorded_tools()
    without_kb = recorded_tools(no_kb=True)
    assert full != without_kb
    assert "search_runbooks" not in without_kb
    assert "query_telemetry" not in recorded_tools(no_telemetry_mcp=True)
    assert "case_context" not in recorded_tools(no_extra_context=True)
    for phrase in ("Leakage", "stratified random", "anonymized", "command-authority"):
        assert phrase in LIMITATIONS
    report = build_phase_report()
    assert report["ng1_justified"] is False
    assert report["limitations"] == LIMITATIONS
    rows = backend_rows(set())
    assert [row["backend"] for row in rows] == ["openai", "gpu"]
    assert all(row["score"] is None and row["status"] == "skipped" for row in rows)
