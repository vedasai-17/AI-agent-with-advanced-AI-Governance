"""Live Phase 8 outage, alert, freeze, restart, archive and trace acceptance test."""

import json
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime

import httpx

from .bootstrap import ROOT
from .phase8 import compose, configure


def until(fn, attempts=60):
    for _ in range(attempts):
        try:
            value = fn()
        except httpx.TransportError:
            value = None
        if value:
            return value
        time.sleep(2)
    raise RuntimeError("Timed out waiting for operational evidence")


def main():
    configure()
    cmd = compose()

    def docker(*args):
        return subprocess.check_output(cmd + list(args), text=True)

    with (
        httpx.Client(
            base_url="http://127.0.0.1:3106/api",
            timeout=150,
            trust_env=False,
            headers={"X-Custodian-Request": "console"},
        ) as app,
        httpx.Client(timeout=20, trust_env=False) as web,
    ):

        def login(role):
            app.post(
                "/session",
                json={"username": role, "password": os.environ["DEMO_" + role.upper()]},
            ).raise_for_status()

        def alerts():
            return (
                web.get("http://127.0.0.1:9190/api/v1/alerts")
                .raise_for_status()
                .json()["data"]["alerts"]
            )

        login("clerk")
        inbox = app.get("/invoices").raise_for_status().json()
        assert not inbox["frozen"], "Unfreeze existing sandbox before verification"
        manifest = json.loads((ROOT / "examples/heldout/manifest.json").read_text())
        used = {i["name"] for i in inbox["items"]}
        resumable = next(
            (
                i
                for i in inbox["items"]
                if i["status"] == "provider_error"
                and any(
                    x["file"] == i["name"] and x["case"] in ("clean", "above-limit")
                    for x in manifest
                )
            ),
            None,
        )
        sample = (
            next(x for x in manifest if x["file"] == resumable["name"])
            if resumable
            else next(
                x
                for x in manifest
                if x["case"] in ("clean", "above-limit") and x["file"] not in used
            )
        )
        source = ROOT / "examples/heldout" / sample["file"]
        # Stop the local gateway, never a real external provider.
        docker("stop", "litellm")
        try:
            inv = (
                app.get("/invoices/" + resumable["id"]).raise_for_status().json()
                if resumable
                else (
                    app.post(
                        "/invoices", files={"file": (source.name, source.read_bytes())}
                    )
                    .raise_for_status()
                    .json()
                )
            )
            assert inv["status"] == "provider_error" and not inv["ledger"]
            outage_alert = until(
                lambda: next(
                    (
                        a
                        for a in alerts()
                        if a["labels"]["alertname"] == "ModelProviderFailure"
                        and a["state"] == "firing"
                    ),
                    None,
                )
            )
        finally:
            docker("start", "litellm")
        path = "/invoices/" + inv["id"]
        login("operator")
        for _ in range(30):
            time.sleep(5)
            inv = (
                app.post(path + "/retry", json={"revision": inv["revision"]})
                .raise_for_status()
                .json()
            )
            if inv["status"] != "provider_error":
                break
        assert inv["status"] == "review", inv["status"]
        for _ in range(3):
            if inv["models"].get("risk"):
                break
            inv = (
                app.post(path + "/retry", json={"revision": inv["revision"]})
                .raise_for_status()
                .json()
            )
        assert inv["models"].get("risk"), (
            "Risk explanation must recover before the demo approval"
        )
        app.put("/control/freeze", json={"frozen": True}).raise_for_status()
        try:
            freeze_alert = until(
                lambda: next(
                    (
                        a
                        for a in alerts()
                        if a["labels"]["alertname"] == "PaymentsFrozen"
                        and a["state"] == "firing"
                    ),
                    None,
                )
            )
            login("approver")
            inv = (
                app.post(
                    path + "/review",
                    json={"revision": inv["revision"], "approve": True},
                )
                .raise_for_status()
                .json()
            )
            assert inv["status"] == "queued" and not inv["ledger"]
            docker("restart", "api")
            until(lambda: web.get("http://127.0.0.1:8106/health").is_success)
            assert app.get(path).raise_for_status().json()["status"] == "queued"
        finally:
            login("operator")
            app.put("/control/freeze", json={"frozen": False}).raise_for_status()
        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda _: (
                        app.post(path + "/retry", json={"revision": inv["revision"]})
                        .raise_for_status()
                        .json()
                    ),
                    range(2),
                )
            )
        assert all(r["status"] == "posted" for r in results)
        reference = results[0]["ledger"]
        assert all(r["ledger"] == reference for r in results)
        login("auditor")

        def archived():
            result = (
                app.get("/audit", params={"reference": reference})
                .raise_for_status()
                .json()
            )
            return result if all(e["archived"] for e in result["events"]) else None

        timeline = until(archived)
        assert len([e for e in timeline["events"] if e["action"] == "posted"]) == 1
        reconstruction = json.loads(
            docker("exec", "-T", "api", "python", "-m", "tooling.audit", reference)
        )
        # Version-specific delete must be rejected; no delete marker is created.
        event = reconstruction["events"][-1]
        code = """from ap.storage import client
from botocore.exceptions import ClientError
try:
 client().delete_object(Bucket='custodian-audit', Key=KEY, VersionId=VERSION)
except ClientError as e:
 assert e.response['ResponseMetadata']['HTTPStatusCode'] in (400, 403)
 assert e.response['Error']['Code'] in ('AccessDenied', 'InvalidRequest')
 print('retained version deletion denied')
else:
 raise RuntimeError('Retention did not prevent deletion')
""".replace("KEY", repr(inv["id"] + "/" + str(event["id"]) + ".json")).replace(
            "VERSION", repr(event["archive"]["version"])
        )
        assert "deletion denied" in docker("exec", "-T", "api", "python", "-c", code)
        auth = (os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"])

        def trace():
            response = web.get(
                "http://127.0.0.1:3181/api/public/traces/" + inv["id"], auth=auth
            )
            return (
                response.json()
                if response.is_success and response.json().get("observations")
                else None
            )

        traced = until(trace)
        encoded = json.dumps(traced)
        from ap.fixtures import VENDORS

        assert all(v[2] not in encoded for v in VENDORS)
        assert "payload_sha256" in encoded
        assert {o["name"] for o in traced["observations"]} >= {"extraction", "risk"}
        dashboard = (
            web.get(
                "http://127.0.0.1:3180/api/dashboards/uid/custodian-payable",
                auth=("admin", os.environ["GRAFANA_PASSWORD"]),
            )
            .raise_for_status()
            .json()
        )
        assert len(dashboard["dashboard"]["panels"]) == 7
        evidence = {
            "phase": 8,
            "verified_at": datetime.now(UTC).isoformat(),
            "checks": [
                "gateway outage pauses invoice",
                "provider alert fired",
                "freeze alert fired",
                "freeze blocks approved payment",
                "restart preserves queued run",
                "concurrent retries post once",
                "every event verified against retained object version",
                "locked version deletion denied",
                "Langfuse trace contains both agents and no seeded account identifiers",
                "Grafana seven panels provisioned",
            ],
            "reference": reference,
            "run_id": inv["id"],
            "trace_id": traced["id"],
            "trace_observations": len(traced["observations"]),
            "reconstruction": reconstruction,
            "alerts": [
                outage_alert["labels"]["alertname"],
                freeze_alert["labels"]["alertname"],
            ],
        }
        (ROOT / "docs/phase8-verification.json").write_text(
            json.dumps(evidence, indent=2), encoding="utf-8"
        )
        print(
            json.dumps(
                {
                    "passed": True,
                    "reference": reference,
                    "checks": len(evidence["checks"]),
                }
            )
        )


if __name__ == "__main__":
    main()
