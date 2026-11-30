"""Phase 3 acceptance for document extraction and the approval handoff."""

import io
import json
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from reportlab.pdfgen.canvas import Canvas

from ap import db, models
from ap.api import app
from tests import sandbox


FAKE_ACCOUNT = "990011220011"
HEADERS = {"X-Custodian-Request": "console"}
SAMPLES = db.ROOT / "examples/demo"


class ExtractionTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(
            Path(db.engine.url.database).resolve(),
            (Path(sandbox.name) / "test.db").resolve(),
        )
        db.Base.metadata.drop_all(db.engine)
        self.enterContext(
            patch.dict("os.environ", {"INVOICE_MODE": "extraction", "PRESEEDED": "0"})
        )
        self.api = self.enterContext(TestClient(app, headers=HEADERS))
        self.api.post(
            "/session", json={"username": "clerk", "password": "password-clerk"}
        ).raise_for_status()

    def upload(self, filename, content=None):
        content = (SAMPLES / filename).read_bytes() if content is None else content
        response = self.api.post("/invoices", files={"file": (filename, content)})
        self.assertEqual(response.status_code, 201, response.text[:300])
        return response.json()

    def assert_populated(self, invoice):
        expected = {
            "vendor": "V-101",
            "number": "INV-1000",
            "po": "PO-1000",
            "amount": 1840000,
            "line_amount": 1840000,
            "currency": "INR",
            "date": "2026-04-15",
        }
        self.assertEqual({k: invoice["fields"].get(k) for k in expected}, expected)
        self.assertEqual(invoice["status"], "review")
        self.assertIsNone(invoice["ledger"])
        self.assertEqual(invoice["evidence"]["amount"][0]["page"], 1)
        self.assertEqual(invoice["evidence"]["account"][0]["text"], "[masked]")
        self.assertNotIn(FAKE_ACCOUNT, json.dumps(invoice))
        self.assertFalse(any(e["action"] == "posted" for e in invoice["events"]))

    def test_digital_pdf_uses_embedded_text_and_waits_for_approval(self):
        with patch(
            "ap.documents.ocr", side_effect=AssertionError("OCR on digital document")
        ) as ocr:
            self.assert_populated(self.upload("01-clean.pdf"))
            ocr.assert_not_called()

    def test_png_scan_is_read_with_tesseract(self):
        self.assert_populated(self.upload("04-duplicate.png"))

    def test_scanned_pdf_with_text_footer_uses_tesseract(self):
        data = io.BytesIO()
        pdf = Canvas(data, pagesize=(595, 748))
        pdf.drawImage(str(SAMPLES / "04-duplicate.png"), 0, 28, 595, 720)
        pdf.drawString(30, 12, "A digitally added footer on an image-based invoice")
        pdf.showPage()
        pdf.save()
        self.assert_populated(self.upload("image-invoice.pdf", data.getvalue()))

    def test_unreadable_total_requires_correction(self):
        with (
            patch.object(
                models, "extract", side_effect=AssertionError("Extraction called")
            ),
            patch.object(
                models, "explain", side_effect=AssertionError("Summary called")
            ),
        ):
            invoice = self.upload("05-unreadable.png")
        self.assertEqual(invoice["status"], "needs_fields")
        self.assertNotIn("amount", invoice["fields"])
        self.assertEqual(invoice["fields"]["number"], "INV-1004")
        self.assertIsNone(invoice["ledger"])

    def test_summary_retry_keeps_extracted_fields(self):
        with patch.object(
            models, "explain", side_effect=RuntimeError("provider unavailable")
        ):
            invoice = self.upload("01-clean.pdf")
        self.assertEqual(invoice["status"], "provider_error")
        self.assertEqual(invoice["fields"]["amount"], 1840000)
        self.api.post(
            "/session", json={"username": "operator", "password": "password-operator"}
        ).raise_for_status()
        with patch(
            "ap.intake.read_document",
            side_effect=AssertionError("existing evidence rescanned"),
        ):
            result = (
                self.api.post(
                    "/invoices/" + invoice["id"] + "/retry",
                    json={"revision": invoice["revision"]},
                )
                .raise_for_status()
                .json()
            )
        self.assert_populated(result)


def tearDownModule():
    db.engine.dispose()
