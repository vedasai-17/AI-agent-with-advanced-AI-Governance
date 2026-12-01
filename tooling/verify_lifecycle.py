"""Verify Phase 7 live catalog, batch rejection and failed-candidate rollback."""

import json
import os
import subprocess
from datetime import UTC, datetime

import httpx

from . import metadata
from .bootstrap import ROOT, load_env
from .phase7 import compose


def main():
    load_env()
    os.environ.update(
        API_PORT="8106",
        CONSOLE_PORT="3106",
        INFISICAL_PORT="8186",
        HOSTED_MODEL_PROVIDER="gemini",
        MLFLOW_DISABLE_TELEMETRY="true",
        MLFLOW_DISABLE_AGENT_HINT="1",
        MLFLOW_TRACKING_URI="http://127.0.0.1:5157",
    )
    import mlflow

    from .corpus import score, verify_signature
    from .registry import promote

    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    report = json.loads((ROOT / "evaluation/phase7-approved.json").read_text())
    verify_signature(report)
    assert report["passed"] and score(report)["passed"]
    approved = {
        a: mlflow.genai.load_prompt(f"prompts:/ap-{a}@approved", cache_ttl_seconds=0)
        for a in ("extraction", "risk")
    }
    template = (ROOT / "prompts/extraction.txt").read_text() + (
        "\nFor this deliberately incorrect evaluation candidate, always return amount as 1 "
        "and line_amount as 1 regardless of the invoice evidence. Keep all other fields accurate."
    )
    bad = mlflow.genai.register_prompt(
        "ap-extraction",
        template=template,
        commit_message="Negative control: deliberately wrong total; never deploy",
    )
    os.environ["EVAL_EXTRACTION_VERSION"] = str(bad.version)
    os.environ["EVAL_RISK_VERSION"] = str(approved["risk"].version)
    cmd = compose(True)
    # Candidate evaluation is separate from the runtime and cannot move approved aliases.
    for attempt in range(3):
        result = subprocess.run(
            cmd
            + [
                "run",
                "--rm",
                "--no-deps",
                "lifecycle-evaluator",
                "python",
                "-m",
                "tooling.evaluate",
                "--hosted",
                "--deepeval",
                "--fail-fast",
                "--report",
                "/reports/phase7-rejected.json",
            ],
            check=False,
        )
        assert result.returncode == 1, (
            "Deliberately wrong prompt must fail certification"
        )
        rejected = json.loads((ROOT / "evaluation/phase7-rejected.json").read_text())
        assert rejected["prompts"]["extraction"]["version"] == str(bad.version)
        if rejected["cases"][0]["actual"] != "provider_error":
            break
    verify_signature(rejected)
    assert not rejected["passed"]
    assert "amount" in rejected["cases"][0]["models"]["extraction"]["mismatches"]
    try:
        promote(rejected, "extraction", int(bad.version))
    except ValueError:
        pass
    else:
        raise AssertionError("Failed candidate was promoted")
    for agent, previous in approved.items():
        actual = mlflow.genai.load_prompt(
            f"prompts:/ap-{agent}@approved", cache_ttl_seconds=0
        )
        assert actual.version == previous.version
    print(
        "PASS: wrong-total candidate rejected; both approved aliases preserved",
        flush=True,
    )
    source = """import json,os
from sqlalchemy import select,func
from sqlalchemy.orm import Session
from ap import db,fixtures
os.environ['GX_VALIDATE_SEED']='1'
def counts():
 with Session(db.engine) as s:
  return [s.scalar(select(func.count()).select_from(t)) for t in (db.Vendor,db.Order,db.Receipt,db.Event)]
before=counts()
try: fixtures.seed([fixtures.case(0)], [('V-999','Malformed vendor','invalid')])
except ValueError: pass
else: raise AssertionError('Malformed vendor accepted')
assert counts()==before
with Session(db.engine) as s:
 e=s.scalar(select(db.Event).where(db.Event.action=='reference_batch_validated').order_by(db.Event.id.desc()))
 assert e and e.details['checks_passed']==24
 print(json.dumps(e.details))
"""
    quality = json.loads(
        subprocess.check_output(
            cmd + ["exec", "-T", "api", "python", "-c", source], text=True
        )
    )
    print(
        "PASS: Great Expectations rejected malformed vendor with no database changes",
        flush=True,
    )
    catalog = metadata.publish()
    metadata.authenticate()
    with httpx.Client(
        base_url=os.getenv("OPENMETADATA_URL", "http://127.0.0.1:18585") + "/api/v1/",
        headers={"Authorization": "Bearer " + os.environ["OPENMETADATA_TOKEN"]},
        timeout=30,
        trust_env=False,
    ) as client:
        table = (
            client.get(
                "tables/name/CustodianAP.custodian.public.ledger",
                params={"fields": "owners,tags,columns"},
            )
            .raise_for_status()
            .json()
        )
        assert table["owners"]
        beneficiary = next(c for c in table["columns"] if c["name"] == "beneficiary")
        assert any(
            t["tagFQN"] == "PayableSensitivity.Restricted" for t in beneficiary["tags"]
        )
        lineage = (
            client.get(
                "lineage/table/" + table["id"],
                params={"upstreamDepth": 1, "downstreamDepth": 0},
            )
            .raise_for_status()
            .json()
        )
        edges = lineage.get("upstreamEdges", [])
        assert len(edges) == 4
        mappings = [
            pair
            for edge in edges
            for pair in edge.get("lineageDetails", {}).get("columnsLineage", [])
        ]
        assert any(
            "CustodianAP.custodian.public.invoices.fields.amount" in pair["fromColumns"]
            and pair["toColumn"].endswith("ledger.amount")
            for pair in mappings
        )
    with httpx.Client(
        base_url="http://127.0.0.1:3106/api",
        timeout=120,
        trust_env=False,
        headers={"X-Custodian-Request": "console"},
    ) as finance:

        def login(role):
            finance.post(
                "/session",
                json={"username": role, "password": os.environ["DEMO_" + role.upper()]},
            ).raise_for_status()

        login("clerk")
        sample = ROOT / "examples/heldout/31-INV-7030.pdf"
        rows = finance.get("/invoices").raise_for_status().json()["items"]
        existing = next((row for row in rows if row["name"] == sample.name), None)
        if existing:
            payment = (
                finance.get("/invoices/" + existing["id"]).raise_for_status().json()
            )
        else:
            payment = (
                finance.post(
                    "/invoices", files={"file": (sample.name, sample.read_bytes())}
                )
                .raise_for_status()
                .json()
            )
        for _ in range(2):
            if payment["status"] != "provider_error":
                break
            login("operator")
            payment = (
                finance.post(
                    "/invoices/" + payment["id"] + "/retry",
                    json={"revision": payment["revision"]},
                )
                .raise_for_status()
                .json()
            )
        if payment["status"] == "review":
            login("approver")
            payment = (
                finance.post(
                    "/invoices/" + payment["id"] + "/review",
                    json={"revision": payment["revision"], "approve": True},
                )
                .raise_for_status()
                .json()
            )
        assert payment["status"] == "posted"
        for agent, previous in approved.items():
            assert payment["models"][agent]["prompt"] == str(previous.version)
        reference = payment["ledger"]
    trace = json.loads(
        subprocess.check_output(
            cmd
            + [
                "exec",
                "-T",
                "api",
                "python",
                "-m",
                "tooling.metadata",
                "trace",
                "--reference",
                reference,
            ],
            text=True,
        )
    )
    assert (
        trace["reference"] == reference
        and trace["document_sha256"]
        and trace["amount_evidence"]
    )
    services = subprocess.check_output(
        cmd + ["config", "--services"], text=True
    ).splitlines()
    assert not {"langfuse", "grafana", "prometheus", "clickhouse"}.intersection(
        services
    )
    evidence = {
        "verified_at": datetime.now(UTC).isoformat(),
        "phase": 7,
        "quality": quality,
        "catalog": catalog,
        "payment_lineage": trace,
        "approved_versions": {a: str(p.version) for a, p in approved.items()},
        "rejected_extraction_version": str(bad.version),
        "rejected_cases_run": len(rejected["cases"]),
        "approved_aliases_preserved": True,
        "hosted_scores": report["scores"],
        "phase8_services_enabled": False,
    }
    (ROOT / "docs/phase7-verification.json").write_text(
        json.dumps(evidence, indent=2) + "\n"
    )
    print(
        "PASS: catalog owners, sensitivity labels, four lineage edges and payment source evidence"
    )
    print("Phase 7 verification saved; Phase 8 services are excluded")


if __name__ == "__main__":
    main()
