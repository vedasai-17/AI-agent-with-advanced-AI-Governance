"""Live Phase 6 acceptance against the local Docker sandbox.

Uses one reserved synthetic held-out invoice. Run on a fresh Phase 6 database;
it deliberately leaves the verified posting and audit evidence for inspection.
"""

import argparse
import json
import os
import subprocess
from contextlib import ExitStack
from datetime import UTC, datetime

import httpx

from . import vault
from .bootstrap import ROOT, load_env
from .phase6 import compose


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument(
        "--sample",
        choices=("12-INV-7011.pdf", "22-INV-7021.pdf"),
        default="12-INV-7011.pdf",
        help="Reserved clean invoice; must be unused",
    )
    args = parser.parse_args()
    load_env()
    os.environ.update(API_PORT="8106", CONSOLE_PORT="3106", INFISICAL_PORT="8186")
    checks = []
    cmd = compose()

    def inside(service, source):
        subprocess.run(
            cmd + ["exec", "-T", service, "python", "-c", source], check=True
        )

    with ExitStack() as stack:
        clients = {}
        for role in ("clerk", "approver", "auditor", "operator"):
            conn = stack.enter_context(
                httpx.Client(
                    base_url="http://127.0.0.1:3106/api",
                    timeout=120,
                    trust_env=False,
                    headers={"X-Custodian-Request": "console"},
                )
            )
            conn.post(
                "/session",
                json={"username": role, "password": os.environ["DEMO_" + role.upper()]},
            ).raise_for_status()
            user = conn.get("/session").raise_for_status().json()
            assert user["role"] == role and user["user"] != role
            clients[role] = conn
        checks.append(
            "Four Keycloak roles authenticated with distinct subject identities"
        )
        clerk, approver, auditor, operator = (
            clients[r] for r in ("clerk", "approver", "auditor", "operator")
        )
        source = ROOT / "examples/heldout" / args.sample
        invoice = (
            clerk.post("/invoices", files={"file": (source.name, source.read_bytes())})
            .raise_for_status()
            .json()
        )
        assert invoice["status"] == "review", (
            "Use a fresh Phase 6 database for this reserved invoice"
        )
        run = invoice["id"]
        path = "/invoices/" + run
        assert (
            clerk.post(
                path + "/review", json={"revision": 1, "approve": True}
            ).status_code
            == 403
        )
        assert auditor.put("/control/freeze", json={"frozen": True}).status_code == 403
        checks.append("Cedar denied clerk approval and auditor freeze")
        operator.put("/control/freeze", json={"frozen": True}).raise_for_status()
        try:
            queued = (
                approver.post(path + "/review", json={"revision": 1, "approve": True})
                .raise_for_status()
                .json()
            )
            assert queued["status"] == "queued" and not queued["ledger"]
            edited = (
                clerk.patch(
                    path,
                    json={
                        "revision": 1,
                        "fields": {"amount": str(invoice["fields"]["amount"] / 100)},
                    },
                )
                .raise_for_status()
                .json()
            )
            assert (
                edited["revision"] == 2
                and edited["approved_by"] is None
                and edited["status"] == "review"
            )
            assert (
                approver.post(
                    path + "/review", json={"revision": 1, "approve": True}
                ).status_code
                == 409
            )
            checks.append(
                "Freeze blocked posting; edit cleared approval; stale approval returned 409"
            )
        finally:
            operator.put("/control/freeze", json={"frozen": False}).raise_for_status()
        assert (
            operator.post(path + "/retry", json={"revision": 2})
            .raise_for_status()
            .json()["status"]
            == "review"
        )
        inside(
            "api",
            "from ap.runtime import scope; from ap.ledger import submit\n"
            f"with scope('extractor', '{run}'):\n"
            " try: submit('" + run + "', 2)\n"
            " except PermissionError: print('Extraction node posting denied')\n"
            " else: raise AssertionError('Extraction node obtained posting tool')",
        )
        inside(
            "api",
            "import httpx\nfrom ap.workload import poster_token\n"
            f"r=httpx.post('http://ledger:8000/post',json={{'invoice':'{run}','revision':2}},headers={{'Authorization':'Bearer invalid'}}); assert r.status_code==403\n"
            "for approvals,expected in (([1],False),([1,2],True)):\n"
            f" r=httpx.post('http://dogwood:8000/authorize',json={{'invoice':'{run}','revision':2,'approvals':approvals}}); r.raise_for_status(); assert r.json()['allowed'] is expected\n"
            "print('SPIRE rejects invalid caller; Dogwood rejects stale revision and permits current revision')",
        )
        checks.append(
            "Extraction node posting denied and audited; ledger rejected invalid workload credential"
        )
        checks.append(
            "Real Dogwood replay denied revision 1 approval for revision 2 and permitted matching revision"
        )
        inside(
            "ledger",
            "import httpx\nfrom spiffe import WorkloadApiClient\n"
            "with WorkloadApiClient(default_timeout=5.0) as c:\n"
            " token=c.fetch_jwt_svid(audience={'custodian-ledger'}).token\n"
            f" r=httpx.post('http://127.0.0.1:8000/post',json={{'invoice':'{run}','revision':2}},headers={{'Authorization':'Bearer '+token}}); assert r.status_code==403\n"
            "print('Valid JWT-SVID from wrong workload denied')",
        )
        inside(
            "api",
            "import httpx\nfrom spiffe import WorkloadApiClient\n"
            "with WorkloadApiClient(default_timeout=5.0) as c:\n"
            " token=c.fetch_jwt_svid(audience={'wrong-audience'}).token\n"
            f" r=httpx.post('http://ledger:8000/post',json={{'invoice':'{run}','revision':2}},headers={{'Authorization':'Bearer '+token}}); assert r.status_code==403\n"
            "print('JWT-SVID with wrong audience denied')",
        )
        checks.append(
            "Signed SPIRE credentials with wrong workload subject or audience were denied"
        )
        paid = (
            approver.post(path + "/review", json={"revision": 2, "approve": True})
            .raise_for_status()
            .json()
        )
        assert paid["status"] == "posted", paid["status"]
        retried = (
            operator.post(path + "/retry", json={"revision": 2})
            .raise_for_status()
            .json()
        )
        assert retried["ledger"] == paid["ledger"]
        audit = (
            auditor.get("/audit", params={"reference": paid["ledger"]})
            .raise_for_status()
            .json()
        )
        events = audit["events"]
        postings = [e for e in events if e["action"] == "posted"]
        assert (
            len(postings) == 1
            and postings[0]["details"]["workload"] == "spiffe://custodian.local/poster"
        )
        assert any(
            e["action"] == "temporal_policy" and e["details"]["permitted"]
            for e in events
        )
        assert any(e["action"] == "tool_denied" for e in events)
        checks.append(
            "SPIRE-authenticated posting recorded once after fresh approval; retry returned same reference"
        )
    # Prove the API's database role cannot insert ledger rows.
    inside(
        "api",
        "from ap.db import engine\nfrom sqlalchemy import text\n"
        "with engine.connect() as c: assert c.scalar(text(\"SELECT has_table_privilege(current_user, 'ledger', 'INSERT')\")) is False\n"
        "print('Backend database role cannot insert ledger postings')",
    )
    inspection = json.loads(
        subprocess.check_output(
            ["docker", "inspect", "custodian-phase6-ocr-1"], text=True
        )
    )[0]
    config = inspection["HostConfig"]
    assert config["ReadonlyRootfs"] and "ALL" in config["CapDrop"]
    assert config["Memory"] == 768 * 1024**2 and config["PidsLimit"] == 64
    networks = inspection["NetworkSettings"]["Networks"]
    assert list(networks) == ["custodian-phase6_documents"]
    network = json.loads(
        subprocess.check_output(
            ["docker", "network", "inspect", "custodian-phase6_documents"], text=True
        )
    )[0]
    assert network["Internal"]
    checks.append(
        "OCR has read-only filesystem, no capabilities, memory/PID limits and an internal-only network"
    )
    checks.append("Backend database role has no INSERT privilege on ledger postings")
    state = json.loads(vault.STATE.read_text())
    with httpx.Client(base_url=state["url"], timeout=20, trust_env=False) as client:
        token = vault.request(
            client,
            "POST",
            "/v1/auth/universal-auth/login",
            json={
                "clientId": state["client_id"],
                "clientSecret": state["client_secret"],
            },
        )["accessToken"]
        client.headers["Authorization"] = "Bearer " + token
        result = vault.request(
            client,
            "GET",
            "/v3/secrets/raw/GEMINI_API_KEY",
            params={
                "workspaceId": state["project"],
                "environment": "dev",
                "secretPath": "/",
            },
        )
        assert result["secret"]["secretValue"] == os.environ["GEMINI_API_KEY"]
        denied = client.post(
            "/v3/secrets/raw/FORBIDDEN_WRITE",
            json={
                "workspaceId": state["project"],
                "environment": "dev",
                "secretPath": "/",
                "secretValue": "synthetic-test-value",
                "type": "shared",
            },
        )
        assert denied.status_code == 403
    checks.append(
        "Infisical gateway identity read Gemini secret and received 403 on secret creation"
    )
    report = {
        "verified_at": datetime.now(UTC).isoformat(),
        "phase": 6,
        "invoice": run,
        "ledger": paid["ledger"],
        "checks": checks,
        "models": invoice["models"],
        "scope": "Local single-host Docker sandbox; no real bank transfers",
    }
    (ROOT / "docs/phase6-verification.json").write_text(
        json.dumps(report, indent=2) + "\n"
    )
    for check in checks:
        print("PASS: " + check)


if __name__ == "__main__":
    main()
