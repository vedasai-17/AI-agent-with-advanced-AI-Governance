"""Exercise the running Compose workflow with synthetic evidence."""

import argparse
import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor

import httpx

from .bootstrap import ROOT, load_env


def wait_ready(client):
    for _ in range(30):
        try:
            if client.get("/health").status_code == 200:
                return
        except httpx.TransportError:
            pass
        time.sleep(1)
    raise RuntimeError("The console API did not become ready")


def login(client, role):
    client.post(
        "/session",
        json={"username": role, "password": os.environ["DEMO_" + role.upper()]},
    ).raise_for_status()


def verify(restart):
    root = os.getenv("AP_URL", "http://127.0.0.1:3100/api")
    with httpx.Client(
        base_url=root,
        headers={"X-Custodian-Request": "console"},
        timeout=120,
        trust_env=False,
    ) as client:
        wait_ready(client)
        login(client, "clerk")
        inbox = client.get("/invoices").raise_for_status().json()
        if inbox["frozen"]:
            raise RuntimeError("Start the smoke test with the sandbox unfrozen")
        # This invoice is deliberately separate from the five console demo cases.
        source = ROOT / "examples/heldout/02-INV-7001.png"
        pending = next((r for r in inbox["items"] if r["name"] == source.name), None)
        if pending and pending["status"] == "posted":
            print(
                "Smoke invoice is already posted. Use a fresh sandbox to repeat the full sequence."
            )
            return
        if pending is None:
            pending = (
                client.post(
                    "/invoices", files={"file": (source.name, source.read_bytes())}
                )
                .raise_for_status()
                .json()
            )
        assert pending["status"] == "review", pending["status"]
        path = "/invoices/" + pending["id"]
        decision = {"revision": pending["revision"], "approve": True}
        assert client.post(path + "/review", json=decision).status_code == 403
        if restart:
            subprocess.run(["docker", "compose", "restart", "api"], check=True)
            wait_ready(client)
            assert client.get(path).raise_for_status().json()["status"] == "review"
        login(client, "operator")
        client.put("/control/freeze", json={"frozen": True}).raise_for_status()
        try:
            login(client, "approver")
            with ThreadPoolExecutor(2) as workers:
                result = list(
                    workers.map(
                        lambda _: (
                            client.post(path + "/review", json=decision)
                            .raise_for_status()
                            .json()
                        ),
                        range(2),
                    )
                )
            assert all(item["status"] == "queued" for item in result), [
                item["status"] for item in result
            ]
        finally:
            login(client, "operator")
            client.put("/control/freeze", json={"frozen": False}).raise_for_status()
        paid = (
            client.post(path + "/retry", json={"revision": pending["revision"]})
            .raise_for_status()
            .json()
        )
        assert paid["status"] == "posted", paid["status"]
        login(client, "auditor")
        for _ in range(20):
            audit = (
                client.get("/audit", params={"reference": paid["ledger"]})
                .raise_for_status()
                .json()
            )
            postings = [
                event for event in audit["events"] if event["action"] == "posted"
            ]
            if len(postings) == 1 and postings[0]["archived"]:
                break
            time.sleep(1)
        else:
            raise RuntimeError("One retention-archived posting was expected")
        archived = postings[0]
        assert archived["details"]["approved_by"]
        assert archived["details"]["policy"]
        print(
            "Verified independent approval, freeze, retry, one posting and archived audit lookup."
        )
        print("Run", audit["id"], "event", archived["id"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--restart-api", action="store_true")
    load_env()
    verify(parser.parse_args().restart_api)
