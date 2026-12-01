"""Phase 5 durable graph and approval acceptance tests."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests import test_phase4
from ap import db, models
from ap.api import app
from ap.ledger import submit
from ap.workflow import drive, progress


def tearDownModule():
    db.engine.dispose()


class OrchestrationTests(test_phase4.ReconciliationTests):
    def test_optional_summary_recovers_without_changing_approval_or_posting(self):
        with patch.object(models, "explain", side_effect=RuntimeError("outage")):
            invoice = self.upload(db.ROOT / "examples/demo/01-clean.pdf")
        self.assertEqual(invoice["status"], "review")
        self.assertNotIn("risk", invoice["models"])
        result = (
            self.login("operator")
            .post("/invoices/" + invoice["id"] + "/retry", json={"revision": 1})
            .raise_for_status()
            .json()
        )
        self.assertEqual(result["status"], "review")
        self.assertIn("risk", result["models"])
        self.assertIsNone(result["ledger"])
        self.assertIsNone(result["approved_by"])
        self.assertTrue(result["workflow"]["awaiting_approval"])

    def setUp(self):
        super().setUp()
        self.enterContext(patch.dict("os.environ", {"INVOICE_MODE": "orchestration"}))

    def test_saved_review_resumes_with_new_graph_and_application(self):
        invoice = self.upload(db.ROOT / "examples/demo/01-clean.pdf")
        self.assertEqual(invoice["status"], "review")
        self.assertTrue(invoice["workflow"]["awaiting_approval"])
        thread = invoice["workflow"]["thread_id"]
        self.assertEqual(progress(invoice["id"], 1)["next_steps"], ["review"])
        # Reopen the API lifespan and its saver before resolving the interrupt.
        with TestClient(app) as restarted:
            self.assertEqual(restarted.get("/health").status_code, 200)
        result = self.decision(invoice).raise_for_status().json()
        self.assertEqual(result["status"], "posted")
        self.assertEqual(result["workflow"]["thread_id"], thread)
        self.assertFalse(result["workflow"]["awaiting_approval"])
        self.assertEqual(result["workflow"]["next_steps"], [])

    def test_rejected_graph_finishes_without_posting(self):
        invoice = self.upload(db.ROOT / "examples/demo/02-above-limit.pdf")
        rejected = self.decision(invoice, approve=False).raise_for_status().json()
        self.assertEqual(rejected["status"], "rejected")
        self.assertFalse(rejected["workflow"]["awaiting_approval"])
        drive(invoice["id"], 1)
        with Session(db.engine) as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(db.Posting)), 0
            )

    def test_crash_after_ledger_commit_replays_post_once(self):
        invoice = self.upload(db.ROOT / "examples/demo/01-clean.pdf")

        def lost_response(run, revision):
            submit(run, revision)
            raise httpx.ReadTimeout("Ledger committed but response was lost")

        with patch("ap.workflow.submit", side_effect=lost_response):
            self.assertEqual(self.decision(invoice).status_code, 503)
        self.assertEqual(progress(invoice["id"], 1)["next_steps"], ["post"])
        recovered = self.decision(invoice).raise_for_status().json()
        self.assertEqual(recovered["status"], "posted")
        self.assertEqual(recovered["workflow"]["next_steps"], [])
        self.assertEqual(sum(e["action"] == "posted" for e in recovered["events"]), 1)

    def test_extraction_outage_retry_and_concurrent_approval(self):
        with patch.object(models, "extract", side_effect=RuntimeError("outage")):
            invoice = self.upload(db.ROOT / "examples/demo/01-clean.pdf")
        self.assertEqual(invoice["status"], "provider_error")
        operator = self.login("operator")
        pending = (
            operator.post("/invoices/" + invoice["id"] + "/retry", json={"revision": 1})
            .raise_for_status()
            .json()
        )
        self.assertTrue(pending["workflow"]["awaiting_approval"])
        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda _: self.decision(pending).raise_for_status().json(), range(2)
                )
            )
        self.assertEqual(results[0]["ledger"], results[1]["ledger"])
        self.assertEqual(sum(e["action"] == "posted" for e in results[1]["events"]), 1)

    def test_revision_requires_new_interrupt_and_stale_decision_is_rejected(self):
        invoice = self.upload(db.ROOT / "examples/demo/02-above-limit.pdf")
        revised = (
            self.clerk.patch(
                "/invoices/" + invoice["id"],
                json={"revision": 1, "fields": {"amount": "28400"}},
            )
            .raise_for_status()
            .json()
        )
        self.assertEqual(revised["revision"], 2)
        self.assertTrue(revised["workflow"]["awaiting_approval"])
        self.assertNotEqual(
            invoice["workflow"]["thread_id"], revised["workflow"]["thread_id"]
        )
        self.assertEqual(self.decision(invoice).status_code, 409)
        drive(invoice["id"], 1)
        self.assertEqual(
            self.decision(revised).raise_for_status().json()["status"], "posted"
        )
