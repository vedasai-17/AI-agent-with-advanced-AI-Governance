"""Allowlisted trace metadata; telemetry availability never changes finance decisions."""

import hashlib
import logging
import os

from prometheus_client import Counter

FAILURES = Counter("custodian_trace_failures", "Trace export setup failures")


def generation(agent, run, body, meta, failure=None):
    if not os.getenv("LANGFUSE_PUBLIC_KEY"):
        return
    try:
        from langfuse import get_client

        with get_client().start_as_current_observation(
            name=agent,
            as_type="generation",
            model=meta["model"],
            trace_context={"trace_id": run},
            input={"payload_sha256": hashlib.sha256(body.encode()).hexdigest()},
            metadata={
                "prompt_version": meta["prompt"],
                "run_id": run,
                "prompt_sha256": meta.get("prompt_sha256", ""),
                "latency_ms": meta.get("latency_ms", 0),
            },
        ) as span:
            span.update(
                output={"status": "failed" if failure else "completed"},
                level="ERROR" if failure else "DEFAULT",
            )
    except Exception:  # noqa: BLE001 - optional telemetry must not change finance outcomes
        FAILURES.inc()
        logging.getLogger(__name__).warning(
            "Trace unavailable; financial audit remains durable"
        )
