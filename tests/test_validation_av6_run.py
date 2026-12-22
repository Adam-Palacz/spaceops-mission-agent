"""AV6 B2-B4 runner. CI uses stubs and does not call Ollama."""

from __future__ import annotations

import json

from evals.agent_metrics import AgentScoreError, score_closed_prediction
from evals.av5_run import ollama_complete, store_prediction
from evals.av6_run import (
    build_b2_prompt,
    load_scenarios,
    prediction_from_agent,
    run_av6,
)
from evals.study import VARIANT_IDS, canonical_ablations, recorded_tools


def _complete(_endpoint: str, _model: str, prompt: str) -> str:
    packet = json.loads(prompt.split("packet: ", 1)[1].split("\n", 1)[0])
    case_id = str(packet.get("case_id") or "")
    unknown = "unknown" in case_id
    no_evidence = packet.get("evidence") == [] or not packet.get("symptoms")
    payload = {
        "subsystem": "" if unknown or no_evidence else "Power",
        "root_cause": "",
        "evidence_ids": [] if no_evidence else ["symptoms"],
        "claims": [
            {
                "claim_id": f"{case_id}-c1",
                "kind": "hypothesis",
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


def _agent_generate(**kwargs) -> dict:
    prompt = str(kwargs.get("prompt") or "")
    node = str(kwargs.get("node") or "")
    if node == "decide" or "investigation_notes" in prompt:
        content = json.dumps(
            [
                {
                    "action": "Record the observation.",
                    "safe": True,
                    "doc_ids": [],
                    "snippet_ids": [],
                }
            ]
        )
    else:
        content = "Power medium"
    return {
        "content": content,
        "usage": {"total_tokens": 1},
        "latency_ms": 1,
        "model_id": "stub",
        "provider": "local",
    }


def test_frozen_scenarios_keep_the_official_test_closed() -> None:
    scenarios = load_scenarios()
    assert scenarios["detector_split_id"] == "syn-frozen-v1"
    assert scenarios["named_public"] == []
    assert scenarios["uses_real_test_set"] is False
    assert scenarios["official_opssat_ad_test"] == "closed"
    assert set(VARIANT_IDS) == {"B0", "B1", "B2", "B3", "B4"}


def test_b2_prompt_has_no_hidden_cause_and_no_tools() -> None:
    prompt = build_b2_prompt(
        {
            "case_id": "rd43-synthetic-known",
            "symptoms": ["pack current stays high in the observation window"],
        },
        control="full_evidence",
    )
    assert "synthetic contactor" not in prompt
    assert "hidden" not in prompt.casefold()
    assert "Do not call tools" in prompt
    try:
        ollama_complete("https://example.invalid/api/chat", "qwen2.5-coder:7b", "x")
    except AgentScoreError as exc:
        assert "non-loopback" in str(exc)
    else:
        raise AssertionError("non-loopback endpoint was allowed")


def test_stub_run_scores_b2_b4_and_records_ablation_tools() -> None:
    report = run_av6(complete=_complete, live=False, agent_generate=_agent_generate)
    dumped = json.dumps(report)
    assert report["score_kind"] == "synthetic"
    assert report["external_model"] is False
    assert report["official_opssat_ad_test"] == "closed"
    assert report["assumed_winner"] is None
    assert report["named_public"] == []
    assert set(report["variants"]) == {"B2", "B3", "B4"}
    for variant in ("B2", "B3", "B4"):
        rows = report["variants"][variant]["rows"]
        assert len(rows) == 6
        assert {row["control"] for row in rows} == {
            "full_evidence",
            "blinded_no_evidence",
            "perturbed",
        }
    assert report["ablations"]["status"] == "run"
    assert report["ablations"]["tool_lists"]["full"] != recorded_tools(no_kb=True)
    assert "mcp" in report["ablations"]
    assert "search_runbooks" not in report["ablations"]["results"]["no_kb"]["tools"]
    assert (
        "query_telemetry"
        not in report["ablations"]["results"]["no_telemetry_mcp"]["tools"]
    )
    assert (
        "case_context"
        not in report["ablations"]["results"]["no_extra_context"]["tools"]
    )
    assert report["b4_detector_then_agent"]["uses_real_test_set"] is False
    assert report["b4_detector_then_agent"]["agent_starts"] >= 1
    assert report["ng1_justified"] is False
    assert "synthetic contactor" not in dumped


def test_agent_mapping_keeps_note_text_and_selected_evidence() -> None:
    packet = {
        "case_id": "rd43-synthetic-known",
        "symptoms": ["pack current stays high in the observation window"],
        "evidence": ["symptoms"],
    }
    empty = prediction_from_agent(
        "rd43-synthetic-known",
        packet,
        {},
        latency_ms=1,
        control="full_evidence",
    )
    assert empty["evidence_ids"] == []
    assert empty["unsupported_claim_status"] == "unmeasured"
    scored_empty = score_closed_prediction(
        "rd43-synthetic-known",
        store_prediction("rd43-synthetic-known", packet, empty, latency_ms=1),
    )
    assert scored_empty["evidence_recall"] == 0.0

    mapped = prediction_from_agent(
        "rd43-synthetic-known",
        packet,
        {
            "hypotheses": [
                "Cited failure mode: pack current stays high",
                "No telemetry or KB hits; escalate for manual review.",
            ],
            "citations": [
                {
                    "snippet_id": "failure_mode_pack",
                    "doc_id": "fm-pack",
                    "content": "pack current stays high",
                }
            ],
        },
        latency_ms=1,
        control="full_evidence",
    )
    assert mapped["evidence_ids"] == ["failure_mode_pack"]
    assert "symptoms" not in mapped["evidence_ids"]
    assert mapped["claims"][0]["kind"] == "fact"
    assert mapped["claims"][0]["text"].startswith("Cited failure mode:")
    assert mapped["claims"][0]["cited_ids"] == ["failure_mode_pack"]
    assert mapped["claims"][1]["kind"] == "hypothesis"
    assert mapped["unsupported_claim_status"] == "measured"
    scored = score_closed_prediction(
        "rd43-synthetic-known",
        store_prediction("rd43-synthetic-known", packet, mapped, latency_ms=1),
    )
    assert scored["evidence_recall"] == 0.0
    assert scored["unsupported_claim_rate"] == 0.0


def test_study_accepts_runner_ablation_schema() -> None:
    runner = {
        "status": "run",
        "full": {
            "tools": recorded_tools(),
            "outcomes": [
                {
                    "tool_outcomes": {
                        "query_telemetry": "empty",
                        "search_runbooks": "empty",
                    }
                }
            ],
        },
        "no_kb": {"tools": recorded_tools(no_kb=True), "outcomes": []},
        "no_telemetry_mcp": {
            "tools": recorded_tools(no_telemetry_mcp=True),
            "outcomes": [],
        },
        "no_extra_context": {
            "tools": recorded_tools(no_extra_context=True),
            "outcomes": [],
        },
        "tool_lists": {"full": recorded_tools()},
    }
    canonical = canonical_ablations(runner)
    assert canonical["results"]["no_kb"]["tools"] == recorded_tools(no_kb=True)
    assert "empty or circuit-open" in str(canonical["mcp"])
