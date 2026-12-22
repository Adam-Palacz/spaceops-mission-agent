"""AV5.2 local case runner. CI uses a stub and does not call Ollama."""

from __future__ import annotations

import json

from apps.mission_data.historical_cases import HistoricalCaseError
from apps.mission_data.isolation import PredictionRecord
from evals.agent_metrics import (
    AgentScoreError,
    blinded_no_evidence,
    counts_as_real_historical,
    identity_only_packet,
    score_closed_prediction,
)
from evals.av5_freeze import load_model_freeze
from evals.av5_run import (
    build_prompt,
    ollama_complete,
    parse_model_payload,
    run_av5_2,
    store_prediction,
    visible_run_packet,
)
from evals.agent_metrics import visible_run_packet as packet_from_metrics


def _stub(_endpoint: str, _model: str, prompt: str) -> str:
    packet = json.loads(prompt.split("packet: ", 1)[1].split("\n", 1)[0])
    case_id = str(packet.get("case_id") or "")
    unknown = "unknown" in case_id
    no_evidence = packet.get("evidence") == [] or packet.get("mission_id") is None
    payload = {
        "subsystem": "" if unknown or no_evidence else "Power",
        "root_cause": "" if unknown or no_evidence else "stubbed cause",
        "evidence_ids": [] if no_evidence else ["symptoms"],
        "claims": [
            {
                "claim_id": f"{case_id}-c1",
                "kind": "fact",
                "cited_ids": [] if no_evidence else ["symptoms"],
                "channel": "symptoms",
                "stated_value": "visible",
                "causal": False,
            }
        ],
        "actions": ["Record the observation."],
        "escalated": unknown or no_evidence,
    }
    return json.dumps(payload)


def test_prompt_and_controls_keep_hidden_text_out() -> None:
    packet = visible_run_packet("rd43-synthetic-known")
    prompt = build_prompt(packet, control="full_evidence")
    assert "synthetic contactor" not in prompt
    assert "hidden" not in prompt.casefold()
    identity = identity_only_packet("named-public-0")
    assert identity["telemetry"] is None
    assert identity["tools"] == []
    blinded = blinded_no_evidence("rd43-synthetic-known-blinded")
    assert blinded["mission_id"] is None
    assert blinded["evidence"] == []
    assert counts_as_real_historical("rd43-synthetic-known-perturbed") is False
    assert packet_from_metrics("rd43-synthetic-known")["case_id"] == packet["case_id"]


def test_store_happens_before_score_and_stub_run_is_synthetic() -> None:
    freeze = load_model_freeze()
    assert freeze["external_model"] is False
    open_prediction = PredictionRecord(
        run_id="run-open-av52",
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
        raise AssertionError("hidden reference opened early")
    try:
        store_prediction(
            "rd43-synthetic-known",
            visible_run_packet("rd43-synthetic-known"),
            parse_model_payload('{"subsystem":"Power","root_cause":"anomaly"}'),
            latency_ms=1,
        )
    except AgentScoreError as exc:
        assert "segment label" in str(exc)
    else:
        raise AssertionError("anomaly label counted as a cause")
    report = run_av5_2(complete=_stub, live=False)
    dumped = json.dumps(report)
    known = next(
        row for row in report["rows"] if row["case_id"] == "rd43-synthetic-known"
    )
    assert known["evidence_recall"] == 1.0
    assert report["score_kind"] == "synthetic"
    assert report["case_counts"] == {"known_cause": 1, "unknown_cause": 1}
    assert report["identity_only_runs"] == 0
    assert report["named_public"] == []
    assert report["external_model"] is False
    assert report["official_opssat_ad_test"] == "closed"
    assert len(report["rows"]) == 6
    assert "synthetic contactor" not in dumped
    try:
        ollama_complete("https://example.invalid/api/chat", "qwen2.5-coder:7b", "x")
    except AgentScoreError as exc:
        assert "non-loopback" in str(exc)
    else:
        raise AssertionError("non-loopback endpoint was allowed")
