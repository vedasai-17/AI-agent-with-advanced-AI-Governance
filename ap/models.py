"""Hosted models receive only validated field snippets and closed-set finding codes."""

import hashlib
import json
import os
import re
import time

import httpx
from prometheus_client import Counter, Histogram
from .db import ROOT
from .documents import normalize

FAILURES = Counter("custodian_provider_failures", "Provider failures", ["agent"])
LATENCY = Histogram("custodian_provider_seconds", "Model call latency", ["agent"])
EXTRACTION_FIELDS = (
    "vendor",
    "number",
    "date",
    "po",
    "currency",
    "amount",
    "line_amount",
)


def hosted_provider(agent):
    if os.getenv("HOSTED_MODEL_PROVIDER") == "gemini":
        return "Gemini"
    return "OpenAI" if agent == "extraction" else "Groq"


def configured_model(agent):
    if hosted_provider(agent) == "Gemini":
        return os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    return (
        os.getenv("OPENAI_MODEL", "openai/gpt-4o-mini")
        if agent == "extraction"
        else os.getenv("GROQ_MODEL", "openai/gpt-oss-20b")
    )


def prompt(agent):
    if os.getenv("MLFLOW_TRACKING_URI"):
        import mlflow

        mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
        candidate = os.getenv("EVAL_" + agent.upper() + "_VERSION")
        uri = (
            f"prompts:/ap-{agent}/{int(candidate)}"
            if candidate
            else f"prompts:/ap-{agent}@approved"
        )
        entry = mlflow.genai.load_prompt(
            uri,
            allow_missing=False,
            cache_ttl_seconds=3600 if candidate else 0,
            link_to_model=False,
        )
        if not candidate and (
            entry.tags.get("approved_model") != configured_model(agent)
            or entry.tags.get("approved_provider") != hosted_provider(agent)
        ):
            raise ValueError(
                "Approved prompt was not certified for the configured provider and model"
            )
        return entry.template, str(entry.version)
    value = (ROOT / "prompts" / (agent + ".txt")).read_text(encoding="utf-8")
    return value, hashlib.sha256(value.encode()).hexdigest()[:12]


def safe_payload(evidence, account=None):
    # Revalidate values and reconstruct the wire object so arbitrary evidence metadata stays local.
    payload = {}
    for field in EXTRACTION_FIELDS:
        for item in evidence.get(field, []):
            page, value = item.get("page"), item.get("text")
            if (
                type(page) is not int
                or not 1 <= page <= 6
                or not isinstance(value, str)
            ):
                continue
            if normalize(field, value) is None:
                continue
            if account and account in re.sub(r"\D", "", value):
                continue
            payload.setdefault(field, []).append({"page": page, "text": value})
    body = json.dumps(payload)
    analyzer = os.getenv("PRESIDIO_ANALYZER")
    anonymizer = os.getenv("PRESIDIO_ANONYMIZER")
    if bool(analyzer) != bool(anonymizer):
        raise ValueError("Configure both Presidio services")
    if analyzer:
        params = {
            "text": body,
            "language": "en",
            "entities": ["EMAIL_ADDRESS", "PHONE_NUMBER", "CREDIT_CARD", "IBAN_CODE"],
        }
        found = httpx.post(analyzer + "/analyze", json=params, timeout=15)
        found.raise_for_status()
        sanitized = httpx.post(
            anonymizer + "/anonymize",
            json={"text": body, "analyzer_results": found.json()},
            timeout=15,
        )
        sanitized.raise_for_status()
        body = sanitized.json()["text"]
    return body


def call(agent, body, run):
    endpoint = os.environ["LITELLM_URL"]
    alias = "ap-extract" if agent == "extraction" else "ap-risk"
    template, version = prompt(agent)
    provider = hosted_provider(agent)
    request = {
        "model": alias,
        "max_tokens": 500 if agent == "extraction" and provider != "Gemini" else 1024,
        "messages": [
            {"role": "system", "content": template},
            {"role": "user", "content": body},
        ],
    }
    if agent == "extraction":
        request["response_format"] = {"type": "json_object"}
    start = time.monotonic()
    try:
        with LATENCY.labels(agent).time():
            response = httpx.post(
                endpoint.rstrip("/") + "/chat/completions",
                json=request,
                headers={"Authorization": "Bearer " + os.environ["LITELLM_KEY"]},
                timeout=40,
            )
            response.raise_for_status()
            output = response.json()
            content = output["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ValueError("Empty model response")
    except Exception:
        FAILURES.labels(agent).inc()
        raise
    meta = dict(
        provider=provider,
        model=output.get("model", alias)
        if output.get("model", alias) != alias
        else configured_model(agent),
        configured_model=configured_model(agent),
        gateway_model=output.get("model", alias),
        alias=alias,
        prompt=version,
        prompt_sha256=hashlib.sha256(template.encode()).hexdigest(),
        latency_ms=round((time.monotonic() - start) * 1000),
    )
    if os.getenv("LANGFUSE_PUBLIC_KEY"):
        from langfuse import get_client

        client = get_client()
        with client.start_as_current_observation(
            name=agent,
            as_type="generation",
            model=meta["model"],
            trace_context={"trace_id": run},
            input={"payload_sha256": hashlib.sha256(body.encode()).hexdigest()},
            metadata={"prompt_version": version, "run_id": run},
        ) as span:
            span.update(output={"status": "completed"})
    return content, meta


def extract(fields, evidence, run):
    from .runtime import require

    require("extract_fields")
    if not os.getenv("LITELLM_URL"):
        return {"provider": "local", "model": "label-reader", "prompt": "1"}
    answer, meta = call(
        "extraction", safe_payload(evidence, fields.get("account")), run
    )
    try:
        proposed = json.loads(answer)
    except json.JSONDecodeError:
        proposed = None
    if not isinstance(proposed, dict):
        fields["ambiguous"] = True
        meta["mismatches"] = list(EXTRACTION_FIELDS)
        return meta
    # Accept only output grounded in independent local evidence. Disagreement pauses the run.
    mismatches = [
        k
        for k in EXTRACTION_FIELDS
        if type(proposed.get(k)) is not type(fields.get(k))
        or proposed.get(k) != fields.get(k)
    ]
    meta["mismatches"] = mismatches
    if mismatches:
        fields["ambiguous"] = True
    else:
        fields.update(
            {k: proposed[k] for k in EXTRACTION_FIELDS if proposed.get(k) is not None}
        )
    return meta


def explain(findings, run):
    from .runtime import require

    require("explain_checks")
    summary_input = [
        {
            "code": finding.get("reason", finding["code"]),
            "passed": finding["passed"],
            "level": finding["level"],
        }
        for finding in findings
    ]
    failed = [v["code"] for v in summary_input if not v["passed"]]
    if not os.getenv("LITELLM_URL"):
        return (
            "Review " + ", ".join(failed) if failed else "All reference checks passed."
        ), {"provider": "local", "model": "reason-codes", "prompt": "1"}
    return call(
        "risk",
        json.dumps(summary_input),
        run,
    )
