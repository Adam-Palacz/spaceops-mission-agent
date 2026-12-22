"""AV5 freezes written before any agent score.

The model freeze records the local Ollama choice. It does not call the model
and it does not open the official OPSSAT-AD test partition.
"""

from __future__ import annotations

import json
from typing import Any
from urllib.parse import urlparse

from apps.mission_data.egress import is_loopback_endpoint
from evals.agent_metrics import AV5_ROOT, AgentScoreError

MODEL_FREEZE_PATH = AV5_ROOT / "model-freeze.json"


def load_model_freeze() -> dict[str, Any]:
    """Return the pre-run model freeze. AV5.2 stays not-run."""
    payload = json.loads(MODEL_FREEZE_PATH.read_text(encoding="utf-8"))
    if payload.get("schema_version") != "av5.2-model-freeze.v1":
        raise AgentScoreError("AV5.2 model freeze schema is missing")
    if payload.get("frozen_before_run") is not True:
        raise AgentScoreError("model choice must be frozen before the run")
    if payload.get("av5_2_status") != "not-run":
        raise AgentScoreError("AV5.2 freeze cannot record a completed score")
    if payload.get("external_model") is not False:
        raise AgentScoreError("AV5.2 freeze requires a local model")
    if payload.get("official_opssat_ad_test") != "closed":
        raise AgentScoreError("official OPSSAT-AD test stays closed")
    endpoint = str(payload.get("endpoint") or "")
    host = urlparse(endpoint).hostname or ""
    if not is_loopback_endpoint(endpoint) and host not in {"127.0.0.1", "localhost"}:
        raise AgentScoreError("AV5.2 freeze requires a loopback endpoint")
    if payload.get("model") != "qwen2.5-coder:7b":
        raise AgentScoreError("AV5.2 freeze model is not the selected local model")
    return payload
