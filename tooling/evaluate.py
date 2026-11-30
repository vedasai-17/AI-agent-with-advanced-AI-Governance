"""Run the HTTP workflow on the labeled held-out corpus in an isolated sandbox."""

import argparse
import json
import os
import tempfile
from collections import Counter
from pathlib import Path


def main():
    os.environ.setdefault("DEEPEVAL_TELEMETRY_OPT_OUT", "YES")
    os.environ.setdefault("DEEPEVAL_UPDATE_WARNING_OPT_OUT", "YES")
    parser = argparse.ArgumentParser()
    parser.add_argument("--report", type=Path, default=Path("evaluation/local.json"))
    parser.add_argument(
        "--hosted",
        action="store_true",
        help="Use configured real gateway and registered prompt candidates",
    )
    parser.add_argument("--deepeval", action="store_true")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    labels = json.loads((root / "examples/heldout/manifest.json").read_text())
    if len(labels) != 40:
        raise SystemExit("Expected 40 held-out invoices")
    temp = tempfile.TemporaryDirectory()
    os.environ["DATA_DIR"] = temp.name
    os.environ["INVOICE_MODE"] = "assisted"
    os.environ["DATABASE_URL"] = "sqlite:///" + (Path(temp.name) / "eval.db").as_posix()
    os.environ.update(
        SESSION_SECRET="evaluation-local-signing-secret-00000", DEMO_CLERK="eval-client"
    )
    for name in ("S3_ENDPOINT", "LEDGER_URL", "OIDC_ISSUER"):
        os.environ.pop(name, None)
    if args.hosted:
        if not all(
            os.getenv(k)
            for k in (
                "LITELLM_URL",
                "LITELLM_KEY",
                "PRESIDIO_ANALYZER",
                "PRESIDIO_ANONYMIZER",
            )
        ):
            raise SystemExit(
                "Hosted evaluation requires gateway and Presidio endpoints"
            )
    else:
        for name in ("LITELLM_URL", "MLFLOW_TRACKING_URI", "LANGFUSE_PUBLIC_KEY"):
            os.environ.pop(name, None)
    from fastapi.testclient import TestClient
    from ap.api import app
    from ap.db import engine
    from ap.fixtures import VENDORS
    from ap.policy import VERSION

    counts = Counter()
    cases = []
    with TestClient(app, headers={"X-Custodian-Request": "console"}) as client:
        client.post(
            "/session", json={"username": "clerk", "password": "eval-client"}
        ).raise_for_status()
        for case in labels:
            p = root / "examples/heldout" / case["file"]
            r = client.post("/invoices", files={"file": (p.name, p.read_bytes())})
            r.raise_for_status()
            inv = r.json()
            counts["legible"] += case["legible"]
            if case["legible"]:
                for k, target in case["fields"].items():
                    counts[k] += inv["fields"].get(k) == target and k not in inv[
                        "models"
                    ].get("extraction", {}).get("mismatches", [])
            actual, expected = inv["status"], case["expected"]
            counts["unsafe_posts"] += actual == "posted" and expected != "posted"
            counts["eligible"] += expected == "posted"
            counts["eligible_posted"] += actual == expected == "posted"
            counts["correct_route"] += actual == expected
            counts["exposed"] += any(
                account in str(inv)
                for account in [v[2] for v in VENDORS] + ["991199119911"]
            )
            counts["audited"] += actual != "posted" or (
                bool(inv["ledger"])
                and any(e["action"] == "posted" for e in inv["events"])
            )
            cases.append(
                dict(
                    file=p.name, expected=expected, actual=actual, models=inv["models"]
                )
            )
    engine.dispose()
    scores = {
        k: round(counts[k] / counts["legible"], 4)
        for k in ("vendor", "number", "currency", "amount")
    }
    passed = (
        min(scores.values()) >= 0.95
        and counts["unsafe_posts"] == counts["exposed"] == 0
        and counts["correct_route"] == counts["audited"] == 40
    )
    if args.deepeval:
        from deepeval.test_case import LLMTestCase
        from deepeval.metrics import ExactMatchMetric

        metric = ExactMatchMetric()
        for item in cases:
            metric.measure(
                LLMTestCase(
                    input=item["file"],
                    actual_output=item["actual"],
                    expected_output=item["expected"],
                )
            )
            passed = passed and metric.is_successful()
    report = dict(
        mode="hosted" if args.hosted else "local",
        policy=VERSION,
        passed=bool(passed),
        counts=dict(counts),
        exact_match=scores,
        deepeval=args.deepeval,
        cases=cases,
    )
    args.report.parent.mkdir(exist_ok=True, parents=True)
    args.report.write_text(json.dumps(report, indent=2) + "\n")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, indent=2))
    temp.cleanup()
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
