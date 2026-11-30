"""Verify saved Phase 5 approvals across real API process restarts."""

import os
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import httpx

from .bootstrap import ROOT, load_env

COMPOSE = [
    "docker",
    "compose",
    "-p",
    "custodian-phase5",
    "-f",
    "compose.yaml",
    "-f",
    "compose.orchestration.yaml",
    "--profile",
    "orchestration",
]


def main():
    load_env()
    os.environ.update(API_PORT="8105", CONSOLE_PORT="3105")
    base = "http://127.0.0.1:3105/api"

    @contextmanager
    def client(role):
        with httpx.Client(
            base_url=base,
            headers={"X-Custodian-Request": "console"},
            timeout=120,
            trust_env=False,
        ) as conn:
            conn.post(
                "/session",
                json={"username": role, "password": os.environ["DEMO_" + role.upper()]},
            ).raise_for_status()
            yield conn

    def restart(conn):
        subprocess.run(COMPOSE + ["restart", "api"], check=True)
        for _ in range(45):
            try:
                if conn.get("/health").status_code == 200:
                    return
            except httpx.TransportError:
                pass
            time.sleep(1)
        raise RuntimeError("API did not become ready")

    with (
        client("clerk") as clerk,
        client("approver") as approver,
        client("approver") as second,
    ):
        existing = clerk.get("/invoices").raise_for_status().json()["items"]

        def pending(name):
            row = next((item for item in existing if item["name"] == name), None)
            if row:
                return clerk.get("/invoices/" + row["id"]).raise_for_status().json()
            path = ROOT / "examples/heldout" / name
            return (
                clerk.post("/invoices", files={"file": (name, path.read_bytes())})
                .raise_for_status()
                .json()
            )

        invoice = pending("12-INV-7011.pdf")
        path = "/invoices/" + invoice["id"]
        if invoice["status"] == "review":
            assert invoice["workflow"]["awaiting_approval"]
            thread = invoice["workflow"]["thread_id"]
            restart(clerk)
            restored = clerk.get(path).raise_for_status().json()
            assert restored["workflow"]["thread_id"] == thread
            assert restored["workflow"]["awaiting_approval"]
            payload = {"revision": invoice["revision"], "approve": True}
            with ThreadPoolExecutor(2) as workers:
                results = list(
                    workers.map(
                        lambda conn: (
                            conn.post(path + "/review", json=payload)
                            .raise_for_status()
                            .json()
                        ),
                        (approver, second),
                    )
                )
            assert results[0]["ledger"] == results[1]["ledger"]
        result = clerk.get(path).raise_for_status().json()
        assert result["status"] == "posted" and not result["workflow"]["next_steps"]
        assert sum(e["action"] == "posted" for e in result["events"]) == 1
        rejected = pending("22-INV-7021.pdf")
        rejected_path = "/invoices/" + rejected["id"]
        if rejected["status"] == "review":
            assert rejected["workflow"]["awaiting_approval"]
            restart(clerk)
            rejected = (
                approver.post(
                    rejected_path + "/review",
                    json={"revision": rejected["revision"], "approve": False},
                )
                .raise_for_status()
                .json()
            )
        assert rejected["status"] == "rejected" and not rejected["ledger"]
        assert not rejected["workflow"]["next_steps"]
        print(
            "PostgreSQL restart and concurrent resume passed. Payment "
            + result["ledger"]
        )
        print("Rejected run completed without a payment. Run " + rejected["id"])


if __name__ == "__main__":
    main()
