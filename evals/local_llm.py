"""Lab-only local model hook.

The gateway has no Ollama backend. AV4 and AV6 lab runs patch the agent
generate call to the frozen loopback model. Default gateway routing is
unchanged. External endpoints stay refused.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from evals.av5_freeze import load_model_freeze
from evals.av5_run import ollama_complete


@contextmanager
def local_ollama_agent() -> Iterator[dict[str, str]]:
    """Route agent LLM calls to the frozen local model for one lab run."""
    import apps.agent.nodes as nodes

    freeze = load_model_freeze()
    original = nodes.gateway_generate

    def _generate(
        *,
        prompt: str,
        node: str,
        model_id: str | None = None,
        temperature: float = 0,
        trace_context: dict[str, Any] | None = None,
        egress_context: Any = None,
    ) -> dict[str, Any]:
        del node, model_id, temperature, trace_context, egress_context
        started = time.perf_counter()
        content = ollama_complete(freeze["endpoint"], freeze["model"], prompt)
        return {
            "content": content,
            "model_id": freeze["model"],
            "provider": "local",
            "latency_ms": int((time.perf_counter() - started) * 1000),
            "usage": {"total_tokens": 0},
            "backend_requested": "local",
            "backend_actual": "local",
            "fallback_used": False,
            "fallback_reason": "",
        }

    nodes.gateway_generate = _generate  # type: ignore[assignment]
    try:
        yield {"model": freeze["model"], "endpoint": "loopback"}
    finally:
        nodes.gateway_generate = original
