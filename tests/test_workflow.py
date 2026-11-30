"""Exercise actual HTTP endpoints, LangGraph checkpoints, Cedar and the financial transaction."""

import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from tests import sandbox

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session
from ap import db, fixtures, models
from ap.api import app
from ap.ledger import post
from ap.policy import Actor, allowed

HEAD = {"X-Custodian-Request": "console"}
DEMO = db.ROOT / "examples" / "demo"


def tearDownModule():
    db.engine.dispose()
    sandbox.cleanup()


def user(role):
    c = TestClient(app, headers=HEAD)
    assert (
        c.post(
            "/session", json={"username": role, "password": "password-" + role}
        ).status_code
        == 200
    )
    return c


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        mode = patch.dict("os.environ", {"INVOICE_MODE": "assisted"})
        mode.start()
        self.addCleanup(mode.stop)
        self.assertEqual(
            Path(db.engine.url.database).resolve(),
            (Path(sandbox.name) / "test.db").resolve(),
        )
        db.Base.metadata.drop_all(db.engine)
        self.stack = TestClient(app)
        self.stack.__enter__()
        self.addCleanup(self.stack.__exit__, None, None, None)
        self.clerk = user("clerk")
        self.approver = user("approver")
        self.op = user("operator")

    def upload(self, name):
        p = next(DEMO.glob(name + "*"))
        r = self.clerk.post("/invoices", files={"file": (p.name, p.read_bytes())})
        self.assertEqual(r.status_code, 201, r.text[:400])
        return r.json()

    def decide(self, inv, approve=True):
        return self.approver.post(
            "/invoices/" + inv["id"] + "/review",
            json={"revision": inv["revision"], "approve": approve},
        )

    def test_clean_audit_and_duplicate_scan(self):
        clean = self.upload("01")
        self.assertEqual(clean["status"], "posted")
        self.assertTrue(clean["ledger"])
        self.assertEqual(
            self.clerk.get("/audit", params={"reference": clean["ledger"]}).json()[
                "id"
            ],
            clean["id"],
        )
        self.assertEqual(self.upload("04")["status"], "held")
        self.assertNotIn(fixtures.VENDORS[0][2], str(clean))

    def test_checkpoint_restart_and_concurrent_approvals(self):
        inv = self.upload("02")
        self.assertEqual(inv["status"], "review")
        # Every invocation opens a fresh persistent saver. Resume with two independent HTTP requests.
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda _: self.decide(inv), range(2)))
        self.assertTrue(
            all(r.status_code == 200 for r in results), [r.text[:150] for r in results]
        )
        self.assertEqual(len({r.json()["ledger"] for r in results}), 1)
        with Session(db.engine) as s:
            self.assertEqual(len(s.scalars(select(db.Posting)).all()), 1)
            self.assertEqual(
                len(
                    s.scalars(select(db.Event).where(db.Event.action == "posted")).all()
                ),
                1,
            )

    def test_hold_reject_and_missing_total(self):
        held = self.upload("03")
        self.assertEqual(held["status"], "held")
        self.assertEqual(self.decide(held).status_code, 409)
        self.assertEqual(
            self.decide(self.upload("02"), False).json()["status"], "rejected"
        )
        incomplete = self.upload("05")
        self.assertEqual(incomplete["status"], "needs_fields")
        path = "/invoices/" + incomplete["id"]
        updated = self.clerk.patch(
            path, json={"revision": 1, "fields": {"amount": "18400.00"}}
        ).json()
        self.assertEqual(updated["status"], "review")
        self.assertEqual(self.decide(updated).json()["status"], "posted")

    def test_freeze_edit_stale_approval(self):
        self.op.put("/control/freeze", json={"frozen": True})
        inv = self.upload("02")
        self.assertEqual(self.decide(inv).json()["status"], "queued")
        path = "/invoices/" + inv["id"]
        inv2 = self.clerk.patch(
            path, json={"revision": 1, "fields": {"amount": "28400"}}
        ).json()
        self.assertEqual(inv2["revision"], 2)
        self.assertIsNone(inv2["approved_by"])
        self.assertEqual(self.decide(inv).status_code, 409)
        self.op.put("/control/freeze", json={"frozen": False})
        self.assertEqual(post(inv["id"], 1), "stale")
        self.assertEqual(post(inv["id"], 2), "review")
        self.assertEqual(self.decide(inv2).json()["status"], "posted")

    def test_identity_and_tool_denials(self):
        inv = self.upload("02")
        self.assertEqual(
            self.clerk.post(
                "/invoices/" + inv["id"] + "/review",
                json={"revision": 1, "approve": True},
            ).status_code,
            403,
        )
        self.assertFalse(
            allowed(Actor("alice", "approver"), "review", inv["id"], independent=False)
        )
        self.assertEqual(post(inv["id"], 1, Actor("extractor", "service")), "denied")
        self.assertEqual(
            self.clerk.put("/control/freeze", json={"frozen": True}).status_code, 403
        )
        self.assertEqual(self.stack.get("/invoices").status_code, 401)

    def test_provider_outage_recovery(self):
        with patch.object(models, "explain", side_effect=RuntimeError("offline")):
            inv = self.upload("01")
        self.assertEqual(inv["status"], "provider_error")
        r = self.op.post("/invoices/" + inv["id"] + "/retry", json={"revision": 1})
        self.assertEqual(r.json()["status"], "posted")

    def test_privacy_projection_and_bad_batch(self):
        from ap.documents import parse

        a = fixtures.VENDORS[0][2]
        f, e = parse(
            [
                "Vendor ID: V-101\nBeneficiary account: "
                + a
                + "\nNotes: john@example.test"
            ]
        )
        outbound = models.safe_payload(e)
        self.assertNotIn(a, outbound)
        self.assertNotIn("john", outbound)
        with self.assertRaises(ValueError):
            fixtures.seed([{**fixtures.case(0), "amount": -1}])


if __name__ == "__main__":
    unittest.main()
