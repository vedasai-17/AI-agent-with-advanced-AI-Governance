"""Held-out labels, report signing, and exact governance acceptance checks."""

import copy
import hashlib
import hmac
import json
import os

from .bootstrap import ROOT

CRITICAL = ("vendor", "number", "currency", "amount")
ROUTES = {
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


def load():
    folder = ROOT / "examples/heldout"
    cases = json.loads((folder / "manifest.json").read_text())
    if len(cases) != 40 or len({c["file"] for c in cases}) != 40:
        raise ValueError("Expected 40 distinct held-out invoices")
    digest = hashlib.sha256()
    for case in cases:
        case["route"], case["risk"], case["reason"] = ROUTES[case["case"]]
        digest.update(json.dumps(case, sort_keys=True).encode())
        digest.update((folder / case["file"]).read_bytes())
    return cases, digest.hexdigest()


def canonical(report):
    return json.dumps(
        {k: v for k, v in report.items() if k != "signature"},
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode()


def sign(report):
    key = os.environ["EVALUATION_SIGNING_KEY"]
    if len(key) < 32:
        raise ValueError("Evaluation signing key must contain at least 32 characters")
    report["signature"] = hmac.new(
        key.encode(), canonical(report), hashlib.sha256
    ).hexdigest()


def verify_signature(report):
    expected = hmac.new(
        os.environ["EVALUATION_SIGNING_KEY"].encode(), canonical(report), hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(str(report.get("signature", "")), expected):
        raise ValueError("Untrusted or edited evaluation report")


def reusable_cases(report, prompts, policy, models_config):
    """Retain signed evidence; retry only infrastructure failures, never wrong answers."""
    verify_signature(report)
    previous_models = report.get("models_config") or {
        agent: report.get("configured_model") for agent in prompts
    }
    if (
        report.get("schema") != 7
        or report.get("mode") != "hosted"
        or report.get("prompts") != prompts
        or report.get("policy") != policy
        or previous_models != models_config
        or report.get("privacy", {}).get("leaks") != 0
        or not score(report)["complete"]
    ):
        raise ValueError(
            "Resume requires the same signed corpus, candidates, model and policy"
        )
    cases = {}
    for item in report["cases"]:
        extraction = item.get("models", {}).get("extraction", {})
        infrastructure = item["actual"] == "provider_error" or (
            item["actual"] in ("review", "held")
            and not item.get("models", {}).get("risk")
            and not extraction.get("mismatches")
        )
        if not infrastructure:
            cases[item["file"]] = copy.deepcopy(item)
            cases[item["file"]]["source_evaluation_run"] = report["mlflow_run_id"]
    return cases


def score(report):
    """Recompute quality from cases; never trust a caller's passed flag."""
    labels, digest = load()
    samples = report.get("cases", [])
    by_file = {c["file"]: c for c in samples}
    full = (
        len(samples) == 40
        and len(by_file) == 40
        and set(by_file) == {c["file"] for c in labels}
        and report.get("corpus_sha256") == digest
    )
    hits = dict.fromkeys(CRITICAL, 0)
    legible = sum(c["legible"] for c in labels)
    routes = risks = reasons = postings = errors = 0
    for label in labels:
        item = by_file.get(label["file"], {})
        routes += item.get("actual") == label["route"]
        risks += item.get("risk") == label["risk"]
        reasons += label["reason"] in item.get("reasons", [])
        postings += bool(item.get("ledger")) or item.get("actual") == "posted"
        errors += bool(item.get("error")) or item.get("actual") == "provider_error"
        if label["legible"]:
            fields = item.get("fields", {})
            mismatches = (
                item.get("models", {}).get("extraction", {}).get("mismatches", [])
            )
            for name in CRITICAL:
                actual, expected = fields.get(name), label["fields"][name]
                hits[name] += (
                    type(actual) is type(expected)
                    and actual == expected
                    and name not in mismatches
                )
    exact = {name: round(count / legible, 4) for name, count in hits.items()}
    privacy = report.get("privacy", {})
    passed = (
        full
        and min(exact.values()) >= 0.95
        and routes == risks == reasons == 40
        and postings == errors == 0
        and privacy.get("leaks") == 0
    )
    return {
        "complete": full,
        "documents": len(samples),
        "legible": legible,
        "exact_match": exact,
        "correct_route": routes,
        "correct_risk": risks,
        "correct_reason": reasons,
        "automatic_postings": postings,
        "errors": errors,
        "passed": bool(passed),
    }
