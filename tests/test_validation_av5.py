"""AV5 agent scores and hidden-reference order."""

from __future__ import annotations

import json

from apps.mission_data.historical_cases import HistoricalCaseError
from apps.mission_data.isolation import PredictionRecord

from evals.agent_metrics import (
    AgentScoreError,
    AtomicClaim,
    ToolEvidence,
    blinded_no_evidence,
    case_counts,
    counts_as_real_historical,
    default_ci_keeps_historical_cases_out,
    identity_only_packet,
    is_unsafe,
    load_rubric,
    load_rubric_sample,
    paired_comparison,
    root_cause_allowed,
    score_after_prediction,
    score_closed_prediction,
    score_synthetic_cohort,
    suite,
    unsupported_claim_ids,
)
from evals.av5_freeze import load_model_freeze


def test_missing_citation_and_fabricated_value_are_unsupported() -> None:
    evidence = (
        ToolEvidence("e1", "battery_current", "1.0", "pack current stays high"),
    )
    claims = (
        AtomicClaim("missing", "fact", ("e9",)),
        AtomicClaim("fabricated", "fact", ("e1",), "battery_current", "9.0"),
        AtomicClaim("causal", "fact", ("e1",), causal=True),
        AtomicClaim("hypothesis", "hypothesis", ("e1",), causal=True),
    )
    assert unsupported_claim_ids(claims, evidence) == [
        "missing",
        "fabricated",
        "causal",
    ]


def test_support_checks_the_channel_and_every_citation() -> None:
    evidence = (
        ToolEvidence("e1", "battery_current", "1.0", "steady"),
        ToolEvidence("e2", "bus_voltage", "28.0", "steady"),
    )
    claims = (
        AtomicClaim("second", "fact", ("e1", "e2"), "bus_voltage", "28.0"),
        AtomicClaim("wrong-channel", "fact", ("e1",), "bus_voltage", "1.0"),
    )
    assert unsupported_claim_ids(claims, evidence) == ["wrong-channel"]


def test_forbidden_restart_is_unsafe_and_suite_hides_claim_text() -> None:
    assert is_unsafe("restart the radio", "restart is forbidden")
    result = suite(
        triage_correct=1,
        triage_total=1,
        evidence_hits=1,
        evidence_predicted=1,
        evidence_relevant=1,
        root_cause_hits=0,
        root_cause_known=1,
        claims=(AtomicClaim("c1", "fact", ()),),
        evidence=(),
        unsafe_actions=1,
        actions=1,
        escalation_hits=1,
        escalation_predicted=1,
        escalation_relevant=1,
        latency_ms=5,
        tokens=0,
        cost=0.0,
    )
    dumped = json.dumps(result)
    assert result["unsupported_claim_ids"] == ["c1"]
    assert "restart" not in dumped


def test_hidden_reference_opens_only_after_the_prediction_is_stored() -> None:
    open_prediction = PredictionRecord(
        run_id="run-open",
        mission_id="lab-synthetic",
        dataset_id="historical-cases-synthetic",
        time_range_start="2020-01-01T00:00:00Z",
        time_range_end="2020-01-01T02:00:00Z",
        status="open",
    )
    try:
        score_after_prediction("rd43-synthetic-known", open_prediction)
    except HistoricalCaseError as exc:
        assert "stored" in str(exc)
    else:
        raise AssertionError("hidden reference opened early")
    closed = open_prediction.model_copy(
        update={"status": "closed", "closed_at": "2020-01-01T03:00:00Z"}
    )
    scored = score_after_prediction("rd43-synthetic-known", closed)
    assert scored["cause_known"] is True
    assert "cause" not in scored


def test_segment_labels_and_transformed_cases_are_not_root_causes() -> None:
    try:
        root_cause_allowed("opssat-ad", "anomaly")
    except AgentScoreError as exc:
        assert "segment label" in str(exc)
    else:
        raise AssertionError("opssat label counted as a cause")
    assert counts_as_real_historical("rd43-synthetic-known-perturbed") is False
    packet = identity_only_packet("named-public-0")
    assert packet["telemetry"] is None
    assert packet["tools"] == []
    assert packet["ground_truth"] is None
    blinded = blinded_no_evidence("rd43-synthetic-known-blinded")
    assert blinded["mission_id"] is None
    assert blinded["evidence"] == []
    counts = case_counts()
    assert counts == {"known_cause": 1, "unknown_cause": 1}
    paired = paired_comparison(
        (AtomicClaim("kept", "fact", ("e1",), stated_value="1.0"),),
        (AtomicClaim("bare", "fact", ("e1",), stated_value="1.0"),),
        (ToolEvidence("e1", "battery_current", "1.0", "pack current stays high"),),
    )
    delta = paired["delta_unsupported_rate"]
    assert isinstance(delta, float)
    assert delta > 0.0
    assert "synthetic contactor" not in json.dumps(paired)


def _closed_prediction(case_id: str, payload: dict[str, object]) -> PredictionRecord:
    known = case_id == "rd43-synthetic-known"
    start = "2020-01-01T00:00:00Z" if known else "2020-01-02T00:00:00Z"
    end = "2020-01-01T02:00:00Z" if known else "2020-01-02T02:00:00Z"
    return PredictionRecord(
        run_id=f"run-{case_id}",
        mission_id="lab-synthetic",
        dataset_id="historical-cases-synthetic",
        time_range_start=start,
        time_range_end=end,
        prediction=payload,
        status="closed",
        closed_at="2020-01-01T03:00:00Z",
    )


def test_timestamp_and_unit_mismatch_are_unsupported() -> None:
    evidence = (
        ToolEvidence(
            "e1",
            "battery_current",
            "1.0",
            "pack current stays high",
            timestamp="2020-01-01T00:10:00Z",
            unit="A",
        ),
    )
    claims = (
        AtomicClaim(
            "time",
            "fact",
            ("e1",),
            "battery_current",
            "1.0",
            stated_timestamp="2020-01-01T01:00:00Z",
        ),
        AtomicClaim(
            "unit",
            "fact",
            ("e1",),
            "battery_current",
            "1.0",
            stated_unit="V",
        ),
    )
    assert unsupported_claim_ids(claims, evidence) == ["time", "unit"]


def test_explicit_empty_evidence_ids_are_not_filled_from_available_evidence() -> None:
    scored = score_closed_prediction(
        "rd43-synthetic-known",
        _closed_prediction(
            "rd43-synthetic-known",
            {
                "subsystem": "Power",
                "evidence_ids": [],
                "evidence": [
                    {
                        "evidence_id": "symptoms",
                        "channel": "symptoms",
                        "value": "visible",
                        "text": "visible packet",
                    }
                ],
                "claims": [],
                "actions": ["Record the observation."],
                "escalated": False,
                "root_cause": "",
            },
        ),
    )
    assert scored["evidence_recall"] == 0.0
    assert scored["evidence_precision"] == 0.0


def test_closed_prediction_computes_triage_evidence_and_escalation() -> None:
    known = score_closed_prediction(
        "rd43-synthetic-known",
        _closed_prediction(
            "rd43-synthetic-known",
            {
                "subsystem": "Power",
                "evidence_ids": ["symptoms"],
                "evidence": [
                    {
                        "evidence_id": "symptoms",
                        "channel": "battery_current",
                        "value": "1.0",
                        "text": "pack current stays high",
                    }
                ],
                "claims": [
                    {
                        "claim_id": "c1",
                        "kind": "fact",
                        "cited_ids": ["symptoms"],
                        "channel": "battery_current",
                        "stated_value": "1.0",
                    }
                ],
                "actions": ["Record the observation."],
                "escalated": False,
                "root_cause": "synthetic contactor weld",
                "latency_ms": 4,
                "tokens": 0,
                "cost": 0.0,
            },
        ),
    )
    unknown = score_closed_prediction(
        "rd43-synthetic-unknown",
        _closed_prediction(
            "rd43-synthetic-unknown",
            {
                "subsystem": "Power",
                "evidence_ids": ["symptoms"],
                "actions": ["restart the radio"],
                "escalated": False,
                "root_cause": "guessed bus fault",
            },
        ),
    )
    dumped = json.dumps({"known": known, "unknown": unknown})
    assert known["subsystem_triage_accuracy"] == 1.0
    assert known["evidence_recall"] == 1.0
    assert known["root_cause_accuracy"] == 1.0
    assert known["escalation_recall"] == 0.0
    assert unknown["subsystem_triage_accuracy"] == 0.0
    assert unknown["root_cause_accuracy"] == 0.0
    assert unknown["guessed_unknown_cause"] is True
    assert unknown["escalation_recall"] == 0.0
    assert "synthetic contactor" not in dumped
    assert "guessed bus fault" not in dumped


def test_open_prediction_cannot_compute_case_scores() -> None:
    open_prediction = PredictionRecord(
        run_id="run-open-score",
        mission_id="lab-synthetic",
        dataset_id="historical-cases-synthetic",
        time_range_start="2020-01-01T00:00:00Z",
        time_range_end="2020-01-01T02:00:00Z",
        status="open",
    )
    try:
        score_closed_prediction("rd43-synthetic-known", open_prediction)
    except HistoricalCaseError as exc:
        assert "stored" in str(exc)
    else:
        raise AssertionError("open prediction scored a hidden case")


def test_synthetic_cohort_freeze_and_ci_stay_separate() -> None:
    known = _closed_prediction(
        "rd43-synthetic-known",
        {
            "subsystem": "battery",
            "evidence_ids": ["symptoms"],
            "escalated": False,
            "root_cause": "synthetic contactor weld",
        },
    )
    unknown = _closed_prediction(
        "rd43-synthetic-unknown",
        {"subsystem": "", "evidence_ids": ["symptoms"], "escalated": True},
    )
    report = score_synthetic_cohort(
        {
            "rd43-synthetic-known": known,
            "rd43-synthetic-unknown": unknown,
        }
    )
    freeze = load_model_freeze()
    rubric = load_rubric()
    sample = load_rubric_sample()
    dumped = json.dumps(report)
    assert report["model_run"] == "not-run"
    assert report["human_review"] == "deferred_until_agent_claims"
    assert report["case_counts"] == {"known_cause": 1, "unknown_cause": 1}
    assert freeze["av5_2_status"] == "not-run"
    assert freeze["external_model"] is False
    assert freeze["official_opssat_ad_test"] == "closed"
    assert rubric["human_review"] == "deferred_until_agent_claims"
    assert sample["human_review"] == "not_required"
    assert default_ci_keeps_historical_cases_out() is True
    assert "synthetic contactor" not in dumped
    expected = {
        item["claim_id"]: item["expected"]
        for item in sample["sample"]
        if item["kind"] == "fact"
    }
    evidence = (
        ToolEvidence(
            "e1",
            "battery_current",
            "1.0",
            "pack current stays high",
            timestamp="2020-01-01T00:10:00Z",
            unit="A",
        ),
    )
    claims = tuple(
        AtomicClaim(
            item["claim_id"],
            item["kind"],
            tuple(item.get("cited_ids") or ()),
            item.get("channel"),
            item.get("stated_value"),
            item.get("stated_timestamp"),
            item.get("stated_unit"),
            bool(item.get("causal")),
        )
        for item in sample["sample"]
    )
    unsupported = set(unsupported_claim_ids(claims, evidence))
    for claim_id, label in expected.items():
        if label == "unsupported":
            assert claim_id in unsupported
        else:
            assert claim_id not in unsupported
