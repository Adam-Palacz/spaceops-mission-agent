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
    identity_only_packet,
    is_unsafe,
    paired_comparison,
    root_cause_allowed,
    score_after_prediction,
    suite,
    unsupported_claim_ids,
)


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
    assert paired["delta_unsupported_rate"] > 0.0
    assert "synthetic contactor" not in json.dumps(paired)
