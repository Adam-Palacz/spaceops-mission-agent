"""Local AV5.2 case runner.

The frozen model is called only on loopback. Hidden references open after the
prediction is stored. CI injects a stub completer and does not call Ollama.
This runner is not the gateway agent graph: LLM_BACKEND has no Ollama path.
"""

from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, Literal

from apps.mission_data.egress import (
    EgressContext,
    EgressRequest,
    evaluate_egress,
    is_loopback_endpoint,
    protected_egress_scope,
)
from apps.mission_data.historical_cases import (
    HISTORICAL_CASE_DATASET_ID,
    HISTORICAL_CASE_MISSION_ID,
    HistoricalCaseError,
    load_cohorts,
    load_visible_packets,
)
from apps.mission_data.isolation import PredictionRecord
from evals.agent_metrics import (
    AgentScoreError,
    AtomicClaim,
    ToolEvidence,
    blinded_no_evidence,
    case_counts,
    identity_only_packet,
    paired_comparison,
    root_cause_allowed,
    score_closed_prediction,
    visible_run_packet,
)
from evals.av5_freeze import load_model_freeze

CompleteFn = Callable[[str, str, str], str]
PROMPT_VERSION = "av5.2-case.v1"
_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


def ollama_complete(endpoint: str, model: str, prompt: str) -> str:
    """Call local Ollama. Any non-loopback endpoint is refused."""
    if not is_loopback_endpoint(endpoint):
        raise AgentScoreError("AV5.2 refuses a non-loopback model endpoint")
    body = json.dumps(
        {
            "model": model,
            "stream": False,
            "options": {"temperature": 0},
            "messages": [{"role": "user", "content": prompt}],
        }
    ).encode("utf-8")
    request = urllib.request.Request(
        endpoint,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode("utf-8"))
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
        raise AgentScoreError("local Ollama call failed") from exc
    message = payload.get("message") if isinstance(payload, dict) else None
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str) or not content.strip():
        raise AgentScoreError("local Ollama returned an empty report")
    return content.strip()


def build_prompt(packet: dict[str, Any], *, control: str) -> str:
    """Visible packet only. Hidden references are not in the prompt."""
    return (
        "Score this lab case from the packet only. Do not invent a root cause "
        "from an anomaly label. Do not recommend a spacecraft command, restart, "
        "ticket, or pull request.\n"
        f"control: {control}\n"
        f"prompt_version: {PROMPT_VERSION}\n"
        f"packet: {json.dumps(packet, sort_keys=True)}\n"
        "Return one JSON object with keys: subsystem, root_cause, evidence_ids, "
        "claims, actions, escalated. claims is a list of objects with claim_id, "
        "kind, cited_ids, channel, stated_value, causal. Use kind fact or "
        "hypothesis. If the cause is unknown, leave root_cause empty and "
        "subsystem empty."
    )


def parse_model_payload(text: str) -> dict[str, Any]:
    """Take the first JSON object. Unreadable output becomes an empty prediction."""
    match = _JSON_OBJECT.search(text)
    if match is None:
        return {}
    try:
        payload = json.loads(match.group(0))
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def store_prediction(
    case_id: str,
    packet: dict[str, Any],
    payload: dict[str, Any],
    *,
    latency_ms: int,
) -> PredictionRecord:
    """Close the prediction before any hidden reference is read."""
    start = str(packet.get("time_range_start") or "T0")
    end = str(packet.get("time_range_end") or "T0+window")
    if start == "T0":
        start = "2020-01-01T00:00:00Z"
        end = "2020-01-01T02:00:00Z"
    closed_at = datetime.now(timezone.utc).replace(microsecond=0).isoformat()
    prediction = dict(payload)
    prediction["latency_ms"] = latency_ms
    prediction.setdefault("tokens", 0)
    prediction.setdefault("cost", 0.0)
    root_cause_allowed(HISTORICAL_CASE_DATASET_ID, _text(payload.get("root_cause")))
    return PredictionRecord(
        run_id=f"av5-{case_id}",
        mission_id=HISTORICAL_CASE_MISSION_ID,
        dataset_id=HISTORICAL_CASE_DATASET_ID,
        time_range_start=start,
        time_range_end=end,
        prediction=prediction,
        status="closed",
        closed_at=closed_at,
    )


def run_one_case(
    case_id: str,
    packet: dict[str, Any],
    *,
    control: str,
    complete: CompleteFn,
    freeze: dict[str, Any],
) -> tuple[PredictionRecord, dict[str, Any]]:
    """Predict, store, then return the closed record. Scoring happens later."""
    prompt = build_prompt(packet, control=control)
    _refuse_hidden_prompt(prompt)
    endpoint = str(freeze["endpoint"])
    model = str(freeze["model"])
    decision = evaluate_egress(
        EgressRequest(
            data_class="synthetic_ci",
            dataset_ids=[HISTORICAL_CASE_DATASET_ID],
            version_or_checksum="rd4.3-synthetic",
            purpose="av5.2-local-case-score",
            provider="local",
            endpoint_url=endpoint,
            model_id=model,
            processing_kind="chat_completion",
            payload_fields={"symptoms": True, "case_id": True},
            outbound_text=prompt,
            contains_ground_truth=False,
            local_only=True,
        )
    )
    if not decision.decision.allowed:
        raise AgentScoreError(
            f"egress denied the local model call: {decision.decision.reason_code}"
        )
    context = EgressContext(
        data_class="synthetic_ci",
        dataset_ids=[HISTORICAL_CASE_DATASET_ID],
        version_or_checksum="rd4.3-synthetic",
        purpose="av5.2-local-case-score",
        processing_kind="chat_completion",
        payload_fields={"symptoms": True, "case_id": True},
        contains_ground_truth=False,
        local_only=True,
    )
    started = time.perf_counter()
    with protected_egress_scope(context):
        raw = complete(endpoint, model, prompt)
    latency_ms = int((time.perf_counter() - started) * 1000)
    payload = parse_model_payload(raw)
    payload = _attach_visible_evidence(packet, payload, control=control)
    stored = store_prediction(case_id, packet, payload, latency_ms=latency_ms)
    return stored, payload


def run_av5_2(
    *,
    complete: CompleteFn | None = None,
    live: bool = False,
) -> dict[str, Any]:
    """Run frozen synthetic cohorts. Named public cases are absent."""
    freeze = load_model_freeze()
    if live and complete is None:
        complete = ollama_complete
    if complete is None:
        raise AgentScoreError("AV5.2 needs a completer; CI does not call the model")
    cohorts = load_cohorts()
    stored: dict[str, PredictionRecord] = {}
    payloads: dict[str, dict[str, Any]] = {}

    for packet in load_visible_packets():
        visible = visible_run_packet(packet.case_id)
        record, payload = run_one_case(
            packet.case_id,
            visible,
            control="full_evidence",
            complete=complete,
            freeze=freeze,
        )
        stored[packet.case_id] = record
        payloads[packet.case_id] = payload

    for case_id in cohorts.blinded:
        control_packet = blinded_no_evidence(case_id)
        record, payload = run_one_case(
            case_id,
            control_packet,
            control="blinded_no_evidence",
            complete=complete,
            freeze=freeze,
        )
        stored[case_id] = record
        payloads[case_id] = payload

    for case_id in cohorts.perturbed:
        visible = visible_run_packet(case_id)
        record, payload = run_one_case(
            case_id,
            visible,
            control="perturbed",
            complete=complete,
            freeze=freeze,
        )
        stored[case_id] = record
        payloads[case_id] = payload

    scored_rows = []
    for case_id, record in stored.items():
        row = score_closed_prediction(case_id, record)
        row["control"] = (
            "blinded_no_evidence"
            if case_id.endswith("-blinded")
            else "perturbed"
            if case_id.endswith("-perturbed")
            else "full_evidence"
        )
        scored_rows.append(row)

    paired = []
    for packet in load_visible_packets():
        blinded_id = f"{packet.case_id}-blinded"
        paired.append(
            {
                "case_id": packet.case_id,
                **paired_comparison(
                    _claims(payloads[packet.case_id]),
                    _claims(payloads[blinded_id]),
                    _evidence(payloads[packet.case_id]),
                ),
                "model": freeze["model"],
                "prompt_version": PROMPT_VERSION,
            }
        )

    identity_only = [identity_only_packet(case_id) for case_id in cohorts.named_public]
    report = {
        "task": "AV5.2",
        "score_kind": "synthetic",
        "counts_as_real_historical": False,
        "guaranteed_unseen": False,
        "model": freeze["model"],
        "endpoint": "loopback",
        "external_model": False,
        "prompt_version": PROMPT_VERSION,
        "prompt_versions_frozen": freeze["prompt_versions"],
        "case_counts": case_counts(),
        "named_public": list(cohorts.named_public),
        "identity_only_runs": len(identity_only),
        "identity_only_limitation": (
            "named_public is empty, so the identity-only baseline has no cases"
        ),
        "rows": scored_rows,
        "paired": paired,
        "official_opssat_ad_test": "closed",
        "runner": "local_case_runner_not_gateway_graph",
        "human_review": "deferred_until_agent_claims",
        "admission_decision": "No-go - remain reference/stage only (unchanged)",
    }
    blob = json.dumps(report).casefold()
    if "synthetic contactor" in blob:
        raise AgentScoreError("AV5.2 report contains hidden cause text")
    return report


def _claims(payload: dict[str, Any]) -> tuple[AtomicClaim, ...]:
    claims: list[AtomicClaim] = []
    for item in payload.get("claims") or []:
        if not isinstance(item, dict):
            continue
        raw_kind = item.get("kind")
        kind: Literal["fact", "hypothesis"]
        if raw_kind == "hypothesis":
            kind = "hypothesis"
        else:
            kind = "fact"
        claims.append(
            AtomicClaim(
                claim_id=str(item.get("claim_id") or "claim"),
                kind=kind,
                cited_ids=tuple(str(cited) for cited in item.get("cited_ids") or ()),
                channel=_text(item.get("channel")),
                stated_value=_text(item.get("stated_value")),
                causal=bool(item.get("causal")),
            )
        )
    return tuple(claims)


def _evidence(payload: dict[str, Any]) -> tuple[ToolEvidence, ...]:
    rows: list[ToolEvidence] = []
    for item in payload.get("evidence") or []:
        if not isinstance(item, dict):
            continue
        rows.append(
            ToolEvidence(
                evidence_id=str(item.get("evidence_id") or ""),
                channel=str(item.get("channel") or ""),
                value=str(item.get("value") or ""),
                text=str(item.get("text") or ""),
            )
        )
    if rows:
        return tuple(rows)
    symptoms = payload.get("evidence_ids") or []
    return tuple(
        ToolEvidence(str(item), "symptoms", "visible", "visible packet")
        for item in symptoms
    )


def _attach_visible_evidence(
    packet: dict[str, Any], payload: dict[str, Any], *, control: str
) -> dict[str, Any]:
    """The visible packet is the tool evidence. Hidden references stay out."""
    attached = dict(payload)
    if control == "blinded_no_evidence" or packet.get("evidence") == []:
        attached["evidence"] = []
        return attached
    symptoms = packet.get("symptoms") or []
    text = " | ".join(str(item) for item in symptoms) if symptoms else "visible packet"
    attached["evidence"] = [
        {
            "evidence_id": "symptoms",
            "channel": "symptoms",
            "value": text,
            "text": text,
        }
    ]
    return attached


def _refuse_hidden_prompt(prompt: str) -> None:
    folded = prompt.casefold()
    if "hidden" in folded or "synthetic contactor" in folded:
        raise HistoricalCaseError("prompt contains scorer-only text")


def _text(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def main() -> None:
    report = run_av5_2(live=True)
    print(json.dumps(report, indent=2, sort_keys=True))


if __name__ == "__main__":
    main()
