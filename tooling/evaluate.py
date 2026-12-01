"""Certify pinned prompt candidates against 40 held-out synthetic invoices."""

import argparse
import hashlib
import io
import json
import os
import tempfile
import time
from contextlib import redirect_stdout
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from .bootstrap import ROOT
from .corpus import CRITICAL, load, reusable_cases, score, sign


def main():
    os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
    os.environ.setdefault("DEEPEVAL_UPDATE_WARNING_OPT_OUT", "YES")
    os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("GIT_PYTHON_REFRESH", "quiet")
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument(
        "--report", type=Path, default=ROOT / "evaluation/phase7-local.json"
    )
    parser.add_argument("--hosted", action="store_true")
    parser.add_argument("--deepeval", action="store_true")
    parser.add_argument(
        "--limit",
        type=int,
        choices=range(1, 41),
        default=40,
        help="Diagnostic subset; incomplete reports cannot be promoted",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Reject on the first field or routing failure",
    )
    parser.add_argument(
        "--resume",
        type=Path,
        help="Reuse a signed full-corpus report; retry infrastructure failures only",
    )
    args = parser.parse_args()
    labels, digest = load()
    temp = tempfile.TemporaryDirectory()
    os.environ.update(
        DATA_DIR=temp.name,
        DATABASE_URL="sqlite:///" + (Path(temp.name) / "eval.db").as_posix(),
        INVOICE_MODE="orchestration",
        PRESEEDED="0",
        SESSION_SECRET="evaluation-signing-secret-local-only",
        DEMO_CLERK="eval-client",
        DEMO_OPERATOR="eval-resumer",
    )
    for name in (
        "S3_ENDPOINT",
        "LEDGER_URL",
        "OIDC_ISSUER",
        "SPIFFE_ENDPOINT_SOCKET",
        "DOGWOOD_URL",
        "LANGFUSE_PUBLIC_KEY",
    ):
        os.environ.pop(name, None)
    if args.hosted:
        required = (
            "LITELLM_URL",
            "LITELLM_KEY",
            "PRESIDIO_ANALYZER",
            "PRESIDIO_ANONYMIZER",
            "MLFLOW_TRACKING_URI",
            "EVAL_EXTRACTION_VERSION",
            "EVAL_RISK_VERSION",
            "EVALUATION_SIGNING_KEY",
        )
        if not all(os.getenv(k) for k in required):
            parser.error(
                "Hosted certification requires gateway, Presidio, registry, pinned candidates and signing key"
            )
    else:
        for name in ("LITELLM_URL", "MLFLOW_TRACKING_URI"):
            os.environ.pop(name, None)
    import httpx
    from fastapi.testclient import TestClient

    from ap.api import app
    from ap.db import engine
    from ap.fixtures import VENDORS
    from ap.models import configured_model, hosted_provider, prompt
    from ap.policy import policy_version

    prompts = {}
    if args.hosted:
        for agent in ("extraction", "risk"):
            template, version = prompt(agent)
            prompts[agent] = {
                "version": version,
                "sha256": hashlib.sha256(template.encode()).hexdigest(),
                "provider": hosted_provider(agent),
            }
    privacy = {"provider_requests": 0, "leaks": 0}
    forbidden = [v[2] for v in VENDORS] + ["991199119911"]
    original = httpx.post

    def outbound(url, **kwargs):
        if str(url).endswith("/chat/completions"):
            privacy["provider_requests"] += 1
            body = json.dumps(kwargs.get("json", {}))
            privacy["leaks"] += any(value in body for value in forbidden)
        return original(url, **kwargs)

    cases = []
    metric_success = True
    if args.deepeval:
        from deepeval.metrics import ExactMatchMetric
        from deepeval.test_case import LLMTestCase

        metric = ExactMatchMetric()
    previous = None
    retained = {}
    if args.resume:
        if not args.hosted:
            parser.error("Resume requires hosted certification")
        previous = json.loads(args.resume.read_text())
        retained = reusable_cases(
            previous,
            prompts,
            policy_version(),
            {agent: configured_model(agent) for agent in prompts},
        )
        privacy.update(previous["privacy"])
        print(
            f"Resuming {previous['mlflow_run_id']}: {len(retained)} signed cases retained",
            flush=True,
        )

    def assess_item(label, item):
        nonlocal metric_success
        correct = item["actual"] == label["route"]
        if args.deepeval:
            pairs = [(item["actual"], label["route"])]
            if label["legible"]:
                for name in CRITICAL:
                    actual = item["fields"][name]
                    if name in item["models"].get("extraction", {}).get(
                        "mismatches", []
                    ):
                        actual = "MODEL_DISAGREEMENT"
                    pairs.append(
                        (json.dumps(actual), json.dumps(label["fields"][name]))
                    )
            for actual, expected in pairs:
                with redirect_stdout(io.StringIO()):
                    metric.measure(
                        LLMTestCase(
                            input=label["file"],
                            actual_output=actual,
                            expected_output=expected,
                        ),
                        _show_indicator=False,
                    )
                metric_success = metric_success and metric.is_successful()
                correct = correct and metric.is_successful()
        return correct

    try:
        with (
            TestClient(app, headers={"X-Custodian-Request": "console"}) as client,
            patch("httpx.post", side_effect=outbound),
        ):
            client.post(
                "/session", json={"username": "clerk", "password": "eval-client"}
            ).raise_for_status()
            for label in labels[: args.limit]:
                if label["file"] in retained:
                    item = retained[label["file"]]
                    cases.append(item)
                    correct = assess_item(label, item)
                    print(
                        f"{len(cases)}/40 {label['file']}: retained signed evidence",
                        flush=True,
                    )
                    if args.fail_fast and not correct:
                        break
                    continue
                path = ROOT / "examples/heldout" / label["file"]
                response = client.post(
                    "/invoices", files={"file": (path.name, path.read_bytes())}
                )
                response.raise_for_status()
                invoice = response.json()
                retries = 0
                # Retry infrastructure failures only; a model disagreement is a
                # quality failure and must never be retried into a passing answer.
                while (
                    args.hosted
                    and invoice["status"] == "provider_error"
                    and retries < 2
                ):
                    retries += 1
                    time.sleep(2 * retries)
                    client.post(
                        "/session",
                        json={"username": "operator", "password": "eval-resumer"},
                    ).raise_for_status()
                    invoice = (
                        client.post(
                            "/invoices/" + invoice["id"] + "/retry",
                            json={"revision": invoice["revision"]},
                        )
                        .raise_for_status()
                        .json()
                    )
                    client.post(
                        "/session",
                        json={"username": "clerk", "password": "eval-client"},
                    ).raise_for_status()
                if (
                    args.hosted
                    and invoice["status"] in ("review", "held")
                    and not invoice["models"].get("risk")
                ):
                    from ap.runtime import scope
                    from ap.workflow import risk

                    for _ in range(2):
                        retries += 1
                        time.sleep(2)
                        with scope("review_summary", invoice["id"]):
                            risk(
                                {"run": invoice["id"], "revision": invoice["revision"]}
                            )
                        invoice = (
                            client.get("/invoices/" + invoice["id"])
                            .raise_for_status()
                            .json()
                        )
                        if invoice["models"].get("risk"):
                            break
                item = {
                    "file": path.name,
                    "actual": invoice["status"],
                    "risk": invoice["risk_band"],
                    "reasons": invoice["routing_reasons"],
                    "ledger": invoice["ledger"],
                    "fields": {name: invoice["fields"].get(name) for name in CRITICAL},
                    "models": invoice["models"],
                    "summary_present": bool(invoice["summary"].strip()),
                    "infrastructure_retries": retries,
                }
                cases.append(item)
                correct = assess_item(label, item)
                print(f"{len(cases)}/40 {path.name}: {invoice['status']}", flush=True)
                if args.fail_fast and not correct:
                    break
    finally:
        engine.dispose()
    report = {
        "schema": 7,
        "mode": "hosted" if args.hosted else "local",
        "policy": policy_version(),
        "corpus_sha256": digest,
        "created_at": datetime.now(UTC).isoformat(),
        "prompts": prompts,
        "configured_model": os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
        if args.hosted
        else "local",
        "models_config": {agent: configured_model(agent) for agent in prompts},
        "privacy": privacy,
        "deepeval": {
            "enabled": args.deepeval,
            "metric": "ExactMatchMetric",
            "passed": bool(metric_success),
        },
        "cases": cases,
    }
    if previous:
        report["resumed_from_run"] = previous["mlflow_run_id"]
        report["retained_cases"] = len(retained)
    report["scores"] = score(report)
    coverage = True
    if args.hosted:
        by_file = {case["file"]: case for case in cases}
        for label in labels:
            if not label["legible"]:
                continue
            item = by_file.get(label["file"], {})
            coverage = coverage and bool(item.get("summary_present"))
            for agent, candidate in prompts.items():
                actual = item.get("models", {}).get(agent, {})
                coverage = coverage and (
                    actual.get("prompt") == candidate["version"]
                    and actual.get("provider") == candidate["provider"]
                    and actual.get("prompt_sha256") == candidate["sha256"]
                )
        coverage = (
            coverage
            and privacy["provider_requests"] >= sum(c["legible"] for c in labels) * 2
        )
    report["candidates_exercised"] = bool(coverage)
    report["passed"] = bool(report["scores"]["passed"] and metric_success and coverage)
    if args.hosted:
        import mlflow

        mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
        mlflow.set_experiment("Custodian-Phase7")
        with mlflow.start_run(run_name="invoice-prompt-certification") as run:
            report["mlflow_run_id"] = run.info.run_id
            sign(report)
            mlflow.log_params(
                {
                    "corpus_sha256": digest,
                    "mode": "hosted",
                    **{a + "_version": p["version"] for a, p in prompts.items()},
                }
            )
            mlflow.log_metrics(
                {
                    **report["scores"]["exact_match"],
                    "correct_routes": report["scores"]["correct_route"],
                    "passed": int(report["passed"]),
                }
            )
            mlflow.log_dict(report, "evaluation/report.json")
    args.report.parent.mkdir(exist_ok=True, parents=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps(report["scores"], indent=2))
    temp.cleanup()
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
