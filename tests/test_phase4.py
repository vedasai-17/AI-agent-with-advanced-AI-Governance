"""Phase 4 acceptance for deterministic matching and independent approval."""

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ap import db, fixtures, models
from ap.api import app
from tests import sandbox

HEADERS = {"X-Custodian-Request": "console"}
DEMO = db.ROOT / "examples" / "demo"
HELDOUT = db.ROOT / "examples" / "heldout"
CASES = json.loads((HELDOUT / "manifest.json").read_text(encoding="utf-8"))


class ReconciliationTests(TestCase):
    def setUp(self):
        self.assertEqual(
            Path(db.engine.url.database).resolve(),
            (Path(sandbox.name) / "test.db").resolve(),
        )
        db.Base.metadata.drop_all(db.engine)
        self.enterContext(
            patch.dict(
                "os.environ", {"INVOICE_MODE": "reconciliation", "PRESEEDED": "0"}
            )
        )
        self.enterContext(TestClient(app))
        self.clerk = self.login("clerk")

    def login(self, role):
        client = TestClient(app, headers=HEADERS)
        self.addCleanup(client.close)
        client.post(
            "/session", json={"username": role, "password": "password-" + role}
        ).raise_for_status()
        return client

    def upload(self, path, client=None):
        response = (client or self.clerk).post(
            "/invoices", files={"file": (path.name, path.read_bytes())}
        )
        self.assertEqual(response.status_code, 201, response.text[:300])
        return response.json()

    def sample(self, scenario):
        return HELDOUT / next(
            item["file"] for item in CASES if item["case"] == scenario
        )

    def decision(self, invoice, approve=True):
        return self.login("approver").post(
            "/invoices/" + invoice["id"] + "/review",
            json={"revision": invoice["revision"], "approve": approve},
        )

    def test_pdf_and_rescan_hold_pending_and_already_paid_copies(self):
        original = self.upload(DEMO / "01-clean.pdf")
        copy = self.upload(DEMO / "04-duplicate.png")
        self.assertEqual((original["status"], original["risk_band"]), ("review", "low"))
        self.assertIsNone(original["ledger"])
        self.assertEqual((copy["status"], copy["risk_band"]), ("held", "high"))
        self.assertIn("PENDING_DUPLICATE", copy["routing_reasons"])
        self.assertNotEqual(
            original["events"][0]["details"]["sha256"],
            copy["events"][0]["details"]["sha256"],
        )
        payment = self.decision(original).raise_for_status().json()
        self.assertIsNotNone(payment["ledger"])
        retry = (
            self.login("operator")
            .post(
                "/invoices/" + copy["id"] + "/retry",
                json={"revision": copy["revision"]},
            )
            .raise_for_status()
            .json()
        )
        self.assertEqual(retry["status"], "held")
        self.assertIn("LEDGER_DUPLICATE", retry["routing_reasons"])
        with Session(db.engine) as session:
            self.assertEqual(
                session.scalar(select(func.count()).select_from(db.Posting)), 1
            )

    def test_concurrent_uploads_claim_one_review_slot(self):
        second = self.login("clerk")
        work = [
            (DEMO / "01-clean.pdf", self.clerk),
            (DEMO / "04-duplicate.png", second),
        ]
        with ThreadPoolExecutor(2) as pool:
            invoices = list(pool.map(lambda item: self.upload(*item), work))
        self.assertEqual(sorted(row["status"] for row in invoices), ["held", "review"])
        held = next(row for row in invoices if row["status"] == "held")
        self.assertIn("PENDING_DUPLICATE", held["routing_reasons"])

    def test_rejected_original_releases_pending_copy_for_review(self):
        original = self.upload(DEMO / "01-clean.pdf")
        copy = self.upload(DEMO / "04-duplicate.png")
        self.assertIn("PENDING_DUPLICATE", copy["routing_reasons"])
        self.assertEqual(
            self.decision(original, approve=False).raise_for_status().json()["status"],
            "rejected",
        )
        retry = (
            self.login("operator")
            .post(
                "/invoices/" + copy["id"] + "/retry",
                json={"revision": copy["revision"]},
            )
            .raise_for_status()
            .json()
        )
        self.assertEqual((retry["status"], retry["risk_band"]), ("review", "low"))
        self.assertIsNone(retry["ledger"])

    def test_reference_failures_have_specific_reason_codes(self):
        expected = {
            "duplicate": "HISTORICAL_DUPLICATE",
            "missing-receipt": "RECEIPT_MISSING",
            "amount-mismatch": "AMOUNT_MISMATCH",
            "currency-mismatch": "CURRENCY_MISMATCH",
            "line-mismatch": "LINE_TOTAL_MISMATCH",
            "changed-beneficiary": "BENEFICIARY_MISMATCH",
        }
        for scenario, reason in expected.items():
            with self.subTest(scenario=scenario):
                result = self.upload(self.sample(scenario))
                self.assertEqual(
                    (result["status"], result["risk_band"]), ("held", "high")
                )
                self.assertIn(reason, result["routing_reasons"])
                self.assertIsNone(result["ledger"])

    def test_limit_and_missing_evidence_are_deterministic(self):
        for case_name, status, band, code in (
            ("boundary", "review", "low", "INDEPENDENT_APPROVAL_REQUIRED"),
            ("above-limit", "review", "medium", "APPROVAL_LIMIT"),
            ("unreadable", "needs_fields", "unassessed", "MISSING_FIELDS"),
        ):
            with self.subTest(scenario=case_name):
                result = self.upload(self.sample(case_name))
                self.assertEqual(
                    (result["status"], result["risk_band"]), (status, band)
                )
                self.assertIn(code, result["routing_reasons"])

    def test_model_text_and_outage_cannot_change_a_hold(self):
        for behavior in (
            {"return_value": ("Safe to pay.", {"provider": "test"})},
            {"side_effect": RuntimeError("provider unavailable")},
        ):
            with patch.object(models, "explain", **behavior):
                result = self.upload(DEMO / "03-changed-beneficiary.pdf")
            self.assertEqual(result["status"], "held")
            self.assertIn("BENEFICIARY_MISMATCH", result["routing_reasons"])
            self.assertIsNone(result["ledger"])
        revised = self.clerk.patch(
            "/invoices/" + result["id"],
            json={
                "revision": result["revision"],
                "fields": {"account": fixtures.VENDORS[0][2]},
            },
        )
        self.assertEqual(revised.status_code, 409)

    def test_summary_receives_reason_codes_without_reference_values(self):
        with (
            patch.dict("os.environ", {"LITELLM_URL": "http://gateway"}),
            patch.object(
                models, "call", return_value=("Review the beneficiary.", {})
            ) as call,
        ):
            models.explain(
                [
                    {
                        "code": "BENEFICIARY",
                        "passed": False,
                        "level": "hold",
                        "reason": "BENEFICIARY_MISMATCH",
                        "reference": "V-101",
                    }
                ],
                "phase4-test",
            )
        self.assertEqual(
            json.loads(call.call_args.args[1]),
            [{"code": "BENEFICIARY_MISMATCH", "passed": False, "level": "hold"}],
        )

    def test_ledger_rechecks_and_seed_reruns_preserve_reference_state(self):
        pending = self.upload(DEMO / "01-clean.pdf")
        with db.transaction() as session:
            session.get(db.Receipt, "SR-1000").accepted = False
        fixtures.seed()
        reviewed = self.decision(pending).raise_for_status().json()
        self.assertEqual(reviewed["status"], "held")
        self.assertIn("RECEIPT_UNACCEPTED", reviewed["routing_reasons"])
        self.assertIsNone(reviewed["ledger"])
        posting_check = next(
            event for event in reviewed["events"] if event["action"] == "posting_policy"
        )
        self.assertTrue(
            any(
                item.get("reason") == "RECEIPT_UNACCEPTED"
                for item in posting_check["details"]["checks"]
            )
        )


def tearDownModule():
    db.engine.dispose()
