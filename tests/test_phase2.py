"""Phase 2 acceptance tests for the manual workflow and sandbox ledger."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import unittest
from unittest.mock import patch

import httpx
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from tests import sandbox
from ap import db
from ap.api import app
from ap.fixtures import case
from ap.ledger import submit

HEADERS = {"X-Custodian-Request": "console"}
DOCUMENT = db.ROOT / "examples/demo/01-clean.pdf"


def invoice_fields(index=0):
    sample = case(index)
    amount = f"{sample['amount'] / 100:.2f}"
    return {
        key: sample[key] for key in ("vendor", "number", "date", "po", "account")
    } | {
        "currency": "INR",
        "amount": amount,
        "line_amount": amount,
    }


class Phase2Tests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(
            Path(db.engine.url.database).resolve(),
            (Path(sandbox.name) / "test.db").resolve(),
        )
        db.Base.metadata.drop_all(db.engine)
        mode = patch.dict("os.environ", {"INVOICE_MODE": "manual", "PRESEEDED": "0"})
        mode.start()
        self.addCleanup(mode.stop)
        self.app_client = self.enterContext(TestClient(app, headers=HEADERS))
        self.clerk = self.login("clerk")
        self.approver = self.login("approver")
        self.auditor = self.login("auditor")

    def login(self, role):
        client = TestClient(app, headers=HEADERS)
        self.addCleanup(client.close)
        client.post(
            "/session", json={"username": role, "password": "password-" + role}
        ).raise_for_status()
        return client

    def upload(self):
        response = self.clerk.post(
            "/invoices", files={"file": (DOCUMENT.name, DOCUMENT.read_bytes())}
        )
        self.assertEqual(response.status_code, 201)
        return response.json()

    def enter(self, invoice, fields):
        return self.clerk.patch(
            "/invoices/" + invoice["id"],
            json={"revision": invoice["revision"], "fields": fields},
        )

    def approve(self, invoice, approve=True, client=None):
        client = client or self.approver
        return client.post(
            "/invoices/" + invoice["id"] + "/review",
            json={"revision": invoice["revision"], "approve": approve},
        )

    def posting_count(self):
        with Session(db.engine) as session:
            return session.scalar(select(func.count()).select_from(db.Posting))

    def test_manual_upload_and_second_user_payment(self):
        self.assertEqual(self.clerk.get("/session").json()["invoice_mode"], "manual")
        with (
            patch(
                "ap.documents.pages_for", side_effect=AssertionError("OCR was invoked")
            ) as ocr,
            patch.dict("os.environ", {"LITELLM_URL": "http://unused.invalid"}),
        ):
            draft = self.upload()
            self.assertEqual(draft["status"], "needs_fields")
            self.assertEqual(draft["fields"], {})
            self.assertEqual(draft["models"], {})
            original = self.clerk.get("/invoices/" + draft["id"] + "/original")
            self.assertEqual(original.content, DOCUMENT.read_bytes())
            pending = self.enter(draft, invoice_fields()).raise_for_status().json()
            ocr.assert_not_called()
        self.assertEqual(pending["status"], "review")
        self.assertEqual(self.posting_count(), 0)
        self.assertEqual(self.approve(pending, client=self.clerk).status_code, 403)
        self.assertEqual(pending["fields"]["amount"], 1840000)
        self.assertNotIn(invoice_fields()["account"], json.dumps(pending))
        posted = self.approve(pending).raise_for_status().json()
        self.assertTrue(posted["ledger"].startswith("PAY-"))
        self.assertEqual(posted["status"], "posted")
        history = (
            self.auditor.get("/audit", params={"reference": posted["ledger"]})
            .raise_for_status()
            .json()
        )
        self.assertEqual(history["id"], draft["id"])
        self.assertEqual(
            [e["action"] for e in history["events"]],
            [
                "received",
                "details_entered",
                "submitted_for_review",
                "access_denied",
                "approved",
                "posting_policy",
                "posted",
            ],
        )
        self.assertEqual(history["events"][-1]["details"]["approved_by"], "approver")
        self.assertEqual(self.posting_count(), 1)

    def test_concurrent_approvals_create_one_payment(self):
        pending = self.enter(self.upload(), invoice_fields()).raise_for_status().json()
        second_client = self.login("approver")
        with ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda client: (
                        self.approve(pending, client=client).raise_for_status().json()
                    ),
                    [self.approver, second_client],
                )
            )
        self.assertEqual(results[0]["ledger"], results[1]["ledger"])
        self.assertEqual(self.posting_count(), 1)
        self.assertEqual(sum(e["action"] == "posted" for e in results[1]["events"]), 1)

    def test_retry_after_lost_ledger_response(self):
        pending = self.enter(self.upload(), invoice_fields()).raise_for_status().json()

        def post_then_timeout(run, revision):
            submit(run, revision)
            raise httpx.ReadTimeout("Simulated lost response")

        with patch("ap.api.submit", side_effect=post_then_timeout):
            self.assertEqual(self.approve(pending).status_code, 503)
        result = self.approve(pending).raise_for_status().json()
        self.assertEqual(result["status"], "posted")
        self.assertEqual(sum(e["action"] == "posted" for e in result["events"]), 1)
        self.assertEqual(self.posting_count(), 1)

    def test_invalid_or_incomplete_details_cannot_post(self):
        draft = self.upload()
        self.assertEqual(self.enter(draft, {"amount": "invalid"}).status_code, 422)
        partial = self.enter(draft, {"number": "INV-1000"}).raise_for_status().json()
        self.assertEqual(partial["status"], "needs_fields")
        self.assertEqual(self.approve(partial).status_code, 409)
        pending = self.enter(partial, invoice_fields()).raise_for_status().json()
        rejected = self.approve(pending, False).raise_for_status().json()
        self.assertEqual(rejected["status"], "rejected")
        self.assertIsNone(rejected["ledger"])
        self.assertEqual(self.posting_count(), 0)

    def test_duplicate_upload_of_same_invoice_cannot_post(self):
        first = self.enter(self.upload(), invoice_fields()).raise_for_status().json()
        duplicate = (
            self.enter(self.upload(), invoice_fields()).raise_for_status().json()
        )
        self.assertEqual(duplicate["status"], "review")
        self.approve(first).raise_for_status()
        second = self.approve(duplicate).raise_for_status().json()
        self.assertEqual(second["status"], "held")
        self.assertTrue(
            any(
                check["code"] == "DUPLICATE" and not check["passed"]
                for check in second["findings"]
            )
        )
        self.assertEqual(self.posting_count(), 1)


def tearDownModule():
    db.engine.dispose()
