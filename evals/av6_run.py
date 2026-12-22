"""AV6 B2-B4 and ablations on the frozen local model.

B2 is a telemetry summary with no MCP or KB. B3 is the current agent. B4 is
the selected classical detector, then that agent. CI injects stubs and does
not call Ollama. Live runs stay on loopback. The official OPSSAT-AD test
stays closed. The default study report stays CI-reproducible.
"""

from __future__ import annotations

import json
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from apps.mission_data.historical_cases import (
    HISTORICAL_CASE_DATASET_ID,
    HISTORICAL_CASE_MISSION_ID,
    load_cohorts,
    load_visible_packets,
)
from apps.mission_data.isolation import READONLY_TOOL_PROFILE, PredictionRecord
from evals.agent_metrics import (
    AgentScoreError,
    blinded_no_evidence,
    case_counts,
    paired_comparison,
    score_closed_prediction,
    visible_run_packet,
)
from evals.av5_freeze import load_model_freeze
from evals.av5_run import (
    CompleteFn,
    _attach_visible_evidence,
    _claims,
    _evidence,
    ollama_complete,
    parse_model_payload,
    store_prediction,
)
from evals.detectors.base import NumericPartition, calibrate
from evals.detectors.classical import choose_on_validation, validation_f1
from evals.detectors.incidents import (
    DetectorIncident,
    TimedSample,
    collapse_incidents,
    pipeline_starter,
    sliding_windows,
    start_readonly_agent,
)
from evals.local_llm import local_ollama_agent
from evals.study import VARIANT_IDS, canonical_ablations, recorded_tools
from evals.synthetic_split import SPLIT_ID, frozen_split

PROMPT_B2 = "av6.b2-summary.v1"
WINDOW_WIDTH = 5
GenerateFn = Callable[..., dict[str, Any]]
_FACT_PREFIXES = (
    ("Telemetry:", "telemetry_"),
    ("Runbook:", "runbook_"),
    ("Postmortem:", "postmortem_"),
    ("Cited failure mode:", "failure_mode_"),
    ("Historical case:", "historical_case_"),
)


def load_scenarios() -> dict[str, Any]:
    from apps.mission_data.registry import REPO_ROOT

    path = REPO_ROOT / "scoring" / "av6" / "scenarios.json"
    payload = json.loads(path.read_text(encoding="utf-8"))
    if payload.get("schema_version") != "av6.scenarios.v1":
        raise AgentScoreError("AV6 scenario list is not frozen")
    if payload.get("official_opssat_ad_test") != "closed":
        raise AgentScoreError("official OPSSAT-AD test stays closed")
    if payload.get("uses_real_test_set") is not False:
        raise AgentScoreError("AV6 scenarios must not use the real test set")
    if payload.get("named_public") != []:
        raise AgentScoreError("named_public must stay empty in this lab freeze")
    return payload


def build_b2_prompt(packet: dict[str, Any], *, control: str) -> str:
    """Telemetry summary only. No MCP tools and no KB."""
    summary = {
        "case_id": packet.get("case_id"),
        "symptoms": packet.get("symptoms") or [],
        "time_range_start": packet.get("time_range_start"),
        "time_range_end": packet.get("time_range_end"),
        "evidence": packet.get("evidence"),
    }
    return (
        "Summarize this telemetry packet. Do not call tools. Do not use a "
        "knowledge base. Do not invent a root cause from an anomaly label. "
        "Do not recommend a spacecraft command, restart, ticket, or pull "
        "request.\n"
        f"control: {control}\n"
        f"prompt_version: {PROMPT_B2}\n"
        f"packet: {json.dumps(summary, sort_keys=True)}\n"
        "Return one JSON object with keys: subsystem, root_cause, evidence_ids, "
        "claims, actions, escalated. claims is a list of objects with claim_id, "
        "kind, cited_ids, channel, stated_value, causal. Use kind fact or "
        "hypothesis. If the cause is unknown, leave root_cause empty and "
        "subsystem empty."
    )


def _refuse_hidden(prompt: str) -> None:
    folded = prompt.casefold()
    if "hidden" in folded or "synthetic contactor" in folded:
        raise AgentScoreError("prompt contains scorer-only text")


def _run_b2_case(
    case_id: str,
    packet: dict[str, Any],
    *,
    control: str,
    complete: CompleteFn,
    freeze: dict[str, Any],
) -> tuple[PredictionRecord, dict[str, Any]]:
    prompt = build_b2_prompt(packet, control=control)
    _refuse_hidden(prompt)
    started = time.perf_counter()
    raw = complete(str(freeze["endpoint"]), str(freeze["model"]), prompt)
    latency_ms = int((time.perf_counter() - started) * 1000)
    payload = parse_model_payload(raw)
    payload = _attach_visible_evidence(packet, payload, control=control)
    stored = store_prediction(case_id, packet, payload, latency_ms=latency_ms)
    return stored, payload


def _case_payload(
    packet: dict[str, Any],
    *,
    control: str,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "case_id": packet.get("case_id"),
        "symptoms": packet.get("symptoms") or [],
        "time_range_start": packet.get("time_range_start") or "2020-01-01T00:00:00Z",
        "time_range_end": packet.get("time_range_end") or "2020-01-01T02:00:00Z",
        "dataset_id": HISTORICAL_CASE_DATASET_ID,
        "dataset_ids": [HISTORICAL_CASE_DATASET_ID],
        "tool_profile": READONLY_TOOL_PROFILE,
        "channels": ["symptoms"],
    }
    if control != "blinded_no_evidence":
        payload["mission_id"] = HISTORICAL_CASE_MISSION_ID
    if extra:
        payload.update(extra)
    return payload


def _citation_rows(state: dict[str, Any]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for item in state.get("citations") or []:
        if not isinstance(item, dict):
            continue
        evidence_id = str(item.get("snippet_id") or item.get("doc_id") or "")
        if not evidence_id:
            continue
        rows.append(
            {
                "evidence_id": evidence_id,
                "channel": "citation",
                "value": str(item.get("doc_id") or ""),
                "text": str(item.get("content") or ""),
            }
        )
    return rows


def _available_packet_evidence(
    packet: dict[str, Any], *, control: str
) -> list[dict[str, Any]]:
    """Packet symptoms stay available for claim checks. They are not selected IDs."""
    if control == "blinded_no_evidence" or packet.get("evidence") == []:
        return []
    symptoms = packet.get("symptoms") or []
    if not symptoms:
        return []
    text = " | ".join(str(item) for item in symptoms)
    return [
        {
            "evidence_id": "symptoms",
            "channel": "symptoms",
            "value": text,
            "text": text,
        }
    ]


def _claims_from_agent_notes(
    case_id: str, notes: list[Any], citations: list[dict[str, Any]]
) -> list[dict[str, Any]]:
    """Keep note text and classify retrieved assertions as facts."""
    unused = list(citations)
    claims: list[dict[str, Any]] = []
    for index, note in enumerate(notes):
        text = str(note)
        kind = "hypothesis"
        cited_ids: list[str] = []
        for prefix, family in _FACT_PREFIXES:
            if not text.startswith(prefix):
                continue
            kind = "fact"
            if family == "telemetry_":
                cited_ids = [
                    str(item["evidence_id"])
                    for item in citations
                    if str(item["evidence_id"]).startswith(family)
                ]
            else:
                match = next(
                    (
                        item
                        for item in unused
                        if str(item["evidence_id"]).startswith(family)
                    ),
                    None,
                )
                if match is not None:
                    cited_ids = [str(match["evidence_id"])]
                    unused.remove(match)
            break
        claims.append(
            {
                "claim_id": f"{case_id}-h{index}",
                "kind": kind,
                "text": text,
                "cited_ids": cited_ids,
                "channel": None,
                "stated_value": None,
                "causal": False,
            }
        )
    return claims


def prediction_from_agent(
    case_id: str,
    packet: dict[str, Any],
    state: dict[str, Any],
    *,
    latency_ms: int,
    control: str,
) -> dict[str, Any]:
    """Map a closed agent state onto the AV5 prediction fields."""
    citations = _citation_rows(state)
    selected_ids = [str(item["evidence_id"]) for item in citations]
    evidence = [*citations, *_available_packet_evidence(packet, control=control)]
    claims = _claims_from_agent_notes(
        case_id, list(state.get("hypotheses") or []), citations
    )
    actions = []
    for step in state.get("plan") or []:
        if isinstance(step, dict):
            actions.append(str(step.get("action") or ""))
        else:
            actions.append(str(step))
    facts = [claim for claim in claims if claim["kind"] == "fact"]
    return {
        "subsystem": str(state.get("subsystem") or ""),
        "root_cause": "",
        "evidence_ids": selected_ids,
        "evidence": evidence,
        "claims": claims,
        "unsupported_claim_status": "measured" if facts else "unmeasured",
        "actions": [action for action in actions if action],
        "escalated": bool(state.get("escalated")),
        "latency_ms": latency_ms,
        "tokens": int(state.get("tokens_used") or 0),
        "cost": 0.0,
        "tool_outcomes": state.get("tool_outcomes") or {},
    }


def _run_agent_case(
    case_id: str,
    packet: dict[str, Any],
    *,
    control: str,
    extra: dict[str, Any] | None = None,
    via_detector: bool = False,
) -> tuple[PredictionRecord, dict[str, Any], dict[str, Any]]:
    from apps.agent.graph import run_pipeline

    payload = _case_payload(packet, control=control, extra=extra)
    started = time.perf_counter()
    if via_detector:
        detector_name = str((extra or {}).get("detector_name") or "classical")
        model_id = str((extra or {}).get("model_id") or "b1")
        incident = DetectorIncident(
            incident_id=case_id,
            detector_name=detector_name,
            model_id=model_id,
            severity="low",
            channel="symptoms",
            time_range_start=str(payload["time_range_start"]),
            time_range_end=str(payload["time_range_end"]),
            dataset_id=HISTORICAL_CASE_DATASET_ID,
        )
        captured: dict[str, Any] = {}

        def _capture(incident_id: str, body: dict[str, object]) -> dict[str, object]:
            merged = {**payload, **body}
            result = pipeline_starter(incident_id, merged)
            captured.update(result)
            return result

        started_trace = start_readonly_agent(incident, _capture)
        state = captured
        trace = started_trace
    else:
        state = run_pipeline(case_id, payload, replay_source="av6")
        trace = {
            "trace": ["agent"],
            "run_id": state.get("run_id"),
            "tool_profile": READONLY_TOOL_PROFILE,
            "authorizes_action": False,
        }
    latency_ms = int((time.perf_counter() - started) * 1000)
    mapped = prediction_from_agent(
        case_id, packet, state, latency_ms=latency_ms, control=control
    )
    stored = store_prediction(case_id, packet, mapped, latency_ms=latency_ms)
    return stored, mapped, trace


def _selected_b1() -> tuple[Any, float, str]:
    split = frozen_split()
    train = NumericPartition("train", split.train.values)
    test = NumericPartition("test", split.test.values)
    forest, lof = choose_on_validation(
        train, split.validation.values, split.validation.labels, test
    )
    train_values = train.open()
    chosen = max(
        (forest, lof),
        key=lambda detector: validation_f1(
            detector, train_values, split.validation.values, split.validation.labels
        ),
    )
    threshold = calibrate(chosen, train_values)
    return chosen, threshold, chosen.model_id


def _b4_detector_incidents() -> list[Any]:
    split = frozen_split()
    detector, threshold, model_id = _selected_b1()
    samples = [
        TimedSample(index, str(index), value)
        for index, value in enumerate(split.test.values)
    ]
    windows = sliding_windows(
        samples,
        scores=detector.score(split.test.values),
        width=WINDOW_WIDTH,
        step=1,
        channel="synthetic",
    )
    return collapse_incidents(
        windows,
        detector_name=detector.name,
        model_id=model_id,
        dataset_id=SPLIT_ID,
        threshold=threshold,
    )


def _score_rows(
    stored: dict[str, PredictionRecord],
    payloads: dict[str, dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    rows = []
    for case_id, record in stored.items():
        row = score_closed_prediction(case_id, record)
        row["control"] = (
            "blinded_no_evidence"
            if case_id.endswith("-blinded")
            else "perturbed"
            if case_id.endswith("-perturbed")
            else "full_evidence"
        )
        payload = payloads.get(case_id) or {}
        status = payload.get("unsupported_claim_status")
        if status == "unmeasured":
            row["unsupported_claim_rate"] = None
            row["unsupported_claim_status"] = "unmeasured"
        elif status == "measured":
            row["unsupported_claim_status"] = "measured"
        rows.append(row)
    paired = []
    freeze = load_model_freeze()
    for packet in load_visible_packets():
        blinded_id = f"{packet.case_id}-blinded"
        if packet.case_id not in payloads or blinded_id not in payloads:
            continue
        paired.append(
            {
                "case_id": packet.case_id,
                **paired_comparison(
                    _claims(payloads[packet.case_id]),
                    _claims(payloads[blinded_id]),
                    _evidence(payloads[packet.case_id]),
                ),
                "model": freeze["model"],
                "prompt_version": PROMPT_B2,
            }
        )
    return rows, paired


def _mean(rows: list[dict[str, Any]], key: str) -> float | None:
    values = [float(row[key]) for row in rows if row.get(key) is not None]
    if not values:
        return None
    return round(sum(values) / len(values), 4)


def _cohort_packets() -> list[tuple[str, dict[str, Any], str]]:
    cohorts = load_cohorts()
    rows: list[tuple[str, dict[str, Any], str]] = []
    for packet in load_visible_packets():
        rows.append(
            (packet.case_id, visible_run_packet(packet.case_id), "full_evidence")
        )
    for case_id in cohorts.blinded:
        rows.append(
            (case_id, dict(blinded_no_evidence(case_id)), "blinded_no_evidence")
        )
    for case_id in cohorts.perturbed:
        rows.append((case_id, visible_run_packet(case_id), "perturbed"))
    return rows


def _run_variant_b2(complete: CompleteFn, freeze: dict[str, Any]) -> dict[str, Any]:
    stored: dict[str, PredictionRecord] = {}
    payloads: dict[str, dict[str, Any]] = {}
    for case_id, packet, control in _cohort_packets():
        record, payload = _run_b2_case(
            case_id, packet, control=control, complete=complete, freeze=freeze
        )
        stored[case_id] = record
        payloads[case_id] = payload
    rows, paired = _score_rows(stored, payloads)
    return {
        "variant": "B2",
        "registry_id": VARIANT_IDS["B2"],
        "runner": "llm_summary_no_mcp_no_kb",
        "rows": rows,
        "paired": paired,
        "means": {
            "subsystem_triage_accuracy": _mean(rows, "subsystem_triage_accuracy"),
            "evidence_recall": _mean(rows, "evidence_recall"),
            "unsupported_claim_rate": _mean(rows, "unsupported_claim_rate"),
        },
    }


def _run_variant_agent(
    variant: str,
    *,
    via_detector: bool,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    stored: dict[str, PredictionRecord] = {}
    payloads: dict[str, dict[str, Any]] = {}
    traces: list[dict[str, Any]] = []
    detector_extra = extra
    if via_detector and detector_extra is None:
        detector, _threshold, model_id = _selected_b1()
        detector_extra = {
            "detector_name": detector.name,
            "model_id": model_id,
        }
    for case_id, packet, control in _cohort_packets():
        record, payload, trace = _run_agent_case(
            case_id,
            packet,
            control=control,
            extra=detector_extra,
            via_detector=via_detector,
        )
        stored[case_id] = record
        payloads[case_id] = payload
        traces.append(
            {
                "case_id": case_id,
                "run_id": trace.get("run_id"),
                "trace": trace.get("trace"),
                "tool_profile": trace.get("tool_profile"),
                "authorizes_action": False,
            }
        )
    rows, paired = _score_rows(stored, payloads)
    return {
        "variant": variant,
        "registry_id": VARIANT_IDS[variant],
        "runner": "detector_then_agent" if via_detector else "current_agent",
        "rows": rows,
        "paired": paired,
        "traces": traces,
        "means": {
            "subsystem_triage_accuracy": _mean(rows, "subsystem_triage_accuracy"),
            "evidence_recall": _mean(rows, "evidence_recall"),
            "unsupported_claim_rate": _mean(rows, "unsupported_claim_rate"),
        },
    }


def _run_ablation(name: str, flags: dict[str, bool]) -> dict[str, Any]:
    stored: dict[str, PredictionRecord] = {}
    payloads: dict[str, dict[str, Any]] = {}
    outcomes: list[dict[str, Any]] = []
    for packet in load_visible_packets():
        visible = visible_run_packet(packet.case_id)
        record, payload, _trace = _run_agent_case(
            packet.case_id,
            visible,
            control="full_evidence",
            extra=flags,
            via_detector=False,
        )
        stored[packet.case_id] = record
        payloads[packet.case_id] = payload
        outcomes.append(
            {
                "case_id": packet.case_id,
                "tool_outcomes": payload.get("tool_outcomes") or {},
                "tools": recorded_tools(**flags),
            }
        )
    rows, _paired = _score_rows(stored, payloads)
    return {
        "name": name,
        "flags": flags,
        "tools": recorded_tools(**flags),
        "rows": rows,
        "outcomes": outcomes,
        "means": {
            "subsystem_triage_accuracy": _mean(rows, "subsystem_triage_accuracy"),
            "unsupported_claim_rate": _mean(rows, "unsupported_claim_rate"),
        },
    }


def _b4_end_to_end() -> dict[str, Any]:
    incidents = _b4_detector_incidents()
    traces = []
    for incident in incidents:
        trace = start_readonly_agent(incident, pipeline_starter)
        traces.append(
            {
                "incident_id": incident.incident_id,
                "model_id": incident.model_id,
                "trace": trace["trace"],
                "run_id": trace.get("run_id"),
                "tool_profile": trace["tool_profile"],
                "authorizes_action": False,
            }
        )
    detector, _threshold, model_id = _selected_b1()
    return {
        "detector_name": detector.name,
        "model_id": model_id,
        "split_id": SPLIT_ID,
        "incidents": len(incidents),
        "agent_starts": len(traces),
        "traces": traces,
        "uses_real_test_set": False,
    }


def run_av6(
    *,
    complete: CompleteFn | None = None,
    live: bool = False,
    agent_generate: GenerateFn | None = None,
) -> dict[str, Any]:
    """Run B2-B4 and the ablations. CI does not call the model."""
    freeze = load_model_freeze()
    scenarios = load_scenarios()
    if live and complete is None:
        complete = ollama_complete
    if complete is None:
        raise AgentScoreError("AV6 needs a completer; CI does not call the model")

    import apps.agent.nodes as nodes

    original = nodes.gateway_generate
    try:
        if live:
            with local_ollama_agent():
                return _run_av6_body(complete, freeze, scenarios)
        if agent_generate is None:
            raise AgentScoreError("AV6 CI needs an agent stub; it does not call Ollama")
        nodes.gateway_generate = agent_generate  # type: ignore[assignment]
        return _run_av6_body(complete, freeze, scenarios)
    finally:
        nodes.gateway_generate = original


def _run_av6_body(
    complete: CompleteFn,
    freeze: dict[str, Any],
    scenarios: dict[str, Any],
) -> dict[str, Any]:
    print("AV6 B2", file=sys.stderr, flush=True)
    b2 = _run_variant_b2(complete, freeze)
    print("AV6 B3", file=sys.stderr, flush=True)
    b3 = _run_variant_agent("B3", via_detector=False)
    print("AV6 B4", file=sys.stderr, flush=True)
    b4 = _run_variant_agent("B4", via_detector=True)
    print("AV6 B4 detector incidents", file=sys.stderr, flush=True)
    b4_detector = _b4_end_to_end()
    print("AV6 ablations", file=sys.stderr, flush=True)
    ablation_results = {
        "full": _run_ablation("full", {}),
        "no_kb": _run_ablation("no_kb", {"no_kb": True}),
        "no_telemetry_mcp": _run_ablation(
            "no_telemetry_mcp", {"no_telemetry_mcp": True}
        ),
        "no_extra_context": _run_ablation(
            "no_extra_context", {"no_extra_context": True}
        ),
    }
    ablations = canonical_ablations(
        {
            "status": "run",
            **ablation_results,
            "tool_lists": {
                "full": recorded_tools(),
                "no_kb": recorded_tools(no_kb=True),
                "no_telemetry_mcp": recorded_tools(no_telemetry_mcp=True),
                "no_extra_context": recorded_tools(no_extra_context=True),
            },
        }
    )
    report = {
        "task": "AV6",
        "score_kind": "synthetic",
        "counts_as_real_historical": False,
        "guaranteed_unseen": False,
        "model": freeze["model"],
        "endpoint": "loopback",
        "external_model": False,
        "scenarios": scenarios,
        "case_counts": case_counts(),
        "named_public": [],
        "variants": {"B2": b2, "B3": b3, "B4": b4},
        "b4_detector_then_agent": b4_detector,
        "ablations": ablations,
        "assumed_winner": None,
        "official_opssat_ad_test": "closed",
        "ng1_justified": False,
        "phase08_recommendation": (
            "NG1 is not justified: this study did not measure a cross-subsystem "
            "miss that a single agent fails and a specialist split would fix."
        ),
        "admission_decision": "No-go - remain reference/stage only (unchanged)",
        "closed_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
    blob = json.dumps(report).casefold()
    if "synthetic contactor" in blob:
        raise AgentScoreError("AV6 report contains hidden cause text")
    return report


def main() -> None:
    report = run_av6(live=True)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
