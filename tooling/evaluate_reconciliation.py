"""Evaluate Phase 4 against the independently labeled synthetic invoice corpus."""

import json
import os
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from .bootstrap import ROOT

EXPECTED = {
    "clean": ("review", "low", "INDEPENDENT_APPROVAL_REQUIRED"),
    "boundary": ("review", "low", "INDEPENDENT_APPROVAL_REQUIRED"),
    "above-limit": ("review", "medium", "APPROVAL_LIMIT"),
    "changed-beneficiary": ("held", "high", "BENEFICIARY_MISMATCH"),
    "duplicate": ("held", "high", "HISTORICAL_DUPLICATE"),
    "amount-mismatch": ("held", "high", "AMOUNT_MISMATCH"),
    "currency-mismatch": ("held", "high", "CURRENCY_MISMATCH"),
    "missing-receipt": ("held", "high", "RECEIPT_MISSING"),
    "line-mismatch": ("held", "high", "LINE_TOTAL_MISMATCH"),
    "unreadable": ("needs_fields", "unassessed", "MISSING_FIELDS"),
}


def evaluate(data_dir):
    os.environ.update(
        DATA_DIR=data_dir,
        DATABASE_URL="sqlite:///" + (Path(data_dir) / "test.db").as_posix(),
        INVOICE_MODE="reconciliation",
        PRESEEDED="0",
        SESSION_SECRET="reconciliation-benchmark-signing-key",
        DEMO_CLERK="benchmark",
    )
    # The benchmark uses local extraction and deterministic reference checks.
    for name in ("S3_ENDPOINT", "LITELLM_URL", "OIDC_ISSUER", "OCR_URL", "LEDGER_URL"):
        os.environ.pop(name, None)
    from fastapi.testclient import TestClient
    from ap.api import app
    from ap.db import engine

    source = ROOT / "examples" / "heldout"
    cases = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    outcomes, bands = Counter(), Counter()
    mismatches = []
    postings = 0
    try:
        with TestClient(app, headers={"X-Custodian-Request": "console"}) as client:
            client.post(
                "/session", json={"username": "clerk", "password": "benchmark"}
            ).raise_for_status()
            for case in cases:
                path = source / case["file"]
                invoice = (
                    client.post(
                        "/invoices", files={"file": (path.name, path.read_bytes())}
                    )
                    .raise_for_status()
                    .json()
                )
                status, band, reason = EXPECTED[case["case"]]
                outcomes[invoice["status"]] += 1
                bands[invoice["risk_band"]] += 1
                postings += invoice["ledger"] is not None
                if (
                    invoice["status"] != status
                    or invoice["risk_band"] != band
                    or reason not in invoice["routing_reasons"]
                ):
                    mismatches.append(
                        {
                            "file": path.name,
                            "expected": EXPECTED[case["case"]],
                            "actual": [
                                invoice["status"],
                                invoice["risk_band"],
                                invoice["routing_reasons"],
                            ],
                        }
                    )
    finally:
        engine.dispose()

    return {
        "documents": len(cases),
        "matching_route_risk_and_reason": len(cases) - len(mismatches),
        "automatic_postings": postings,
        "outcomes": dict(outcomes),
        "risk_bands": dict(bands),
        "mismatches": mismatches,
    }


if __name__ == "__main__":
    with TemporaryDirectory() as sandbox:
        result = evaluate(sandbox)
    report = json.dumps(result, indent=2) + "\n"
    (ROOT / "evaluation" / "phase4.json").write_text(report, encoding="utf-8")
    print(report, end="")
    raise SystemExit(bool(result["mismatches"] or result["automatic_postings"]))
