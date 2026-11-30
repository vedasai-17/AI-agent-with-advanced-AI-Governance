"""Load the five sample invoices once using the normal HTTP upload endpoint."""

import os

import httpx
from .bootstrap import ROOT, load_env


def main():
    load_env()
    url = os.getenv("AP_URL", "http://127.0.0.1:3100/api")
    with httpx.Client(
        base_url=url,
        headers={"X-Custodian-Request": "console"},
        timeout=240,
        trust_env=False,
    ) as c:
        c.post(
            "/session", json={"username": "clerk", "password": os.environ["DEMO_CLERK"]}
        ).raise_for_status()
        response = c.get("/invoices")
        response.raise_for_status()
        existing = {r["name"]: r for r in response.json()["items"]}
        for p in sorted((ROOT / "examples/demo").glob("*")):
            if p.suffix not in (".pdf", ".png"):
                continue
            row = existing.get(p.name)
            if not row:
                row = (
                    c.post("/invoices", files={"file": (p.name, p.read_bytes())})
                    .raise_for_status()
                    .json()
                )
            if row["status"] in ("received", "extracted", "verified", "ready"):
                c.post(
                    "/session",
                    json={
                        "username": "operator",
                        "password": os.environ["DEMO_OPERATOR"],
                    },
                ).raise_for_status()
                row = (
                    c.post(
                        "/invoices/" + row["id"] + "/retry",
                        json={"revision": row["revision"]},
                    )
                    .raise_for_status()
                    .json()
                )
                c.post(
                    "/session",
                    json={"username": "clerk", "password": os.environ["DEMO_CLERK"]},
                ).raise_for_status()
            print(p.name, row["status"], row.get("ledger") or "", flush=True)


if __name__ == "__main__":
    main()
