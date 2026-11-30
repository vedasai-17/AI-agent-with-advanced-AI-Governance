"""Generate fictional reference documents and independently labeled evaluation invoices."""

import argparse
import json
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageFilter
from reportlab.lib.colors import HexColor
from reportlab.pdfgen.canvas import Canvas

from ap.db import ROOT
from ap.fixtures import case

EXPECTED = {
    "clean": "posted",
    "above-limit": "review",
    "changed-beneficiary": "held",
    "duplicate": "held",
    "unreadable": "needs_fields",
    "amount-mismatch": "held",
    "currency-mismatch": "held",
    "missing-receipt": "held",
    "line-mismatch": "held",
    "boundary": "posted",
}


def money(paise):
    return f"{paise // 100:,}.{paise % 100:02}"


def values(r):
    amount = r["amount"] + (200000 if r["kind"] == "amount-mismatch" else 0)
    return {
        "vendor": r["vendor"],
        "number": r["number"],
        "date": r["date"],
        "po": r["po"],
        "currency": "USD" if r["kind"] == "currency-mismatch" else "INR",
        "amount": amount,
        "line_amount": amount + (10000 if r["kind"] == "line-mismatch" else 0),
        "account": "991199119911"
        if r["kind"] == "changed-beneficiary"
        else r["account"],
    }


def render(path, r, layout, scan):
    f = values(r)
    labels = [
        (
            "Vendor ID",
            "Invoice no",
            "Invoice date",
            "Purchase order",
            "Currency",
            "Service amount",
            "Total due",
            "Beneficiary account",
        ),
        (
            "Supplier ID",
            "Bill number",
            "Bill date",
            "Order reference",
            "Currency",
            "Item amount",
            "Amount due",
            "Account number",
        ),
        (
            "Vendor ID",
            "Invoice number",
            "Bill date",
            "PO reference",
            "Currency",
            "Line amount",
            "Invoice total",
            "Beneficiary account",
        ),
    ][layout % 3]
    with tempfile.TemporaryDirectory() as tmp:
        pdf = Path(tmp) / "invoice.pdf" if scan else path
        c = Canvas(str(pdf), pagesize=(595, 720), invariant=1)
        color = ("#13594f", "#274778", "#634b6b")[layout % 3]
        c.setFillColor(HexColor(color))
        c.rect(0, 584, 595, 136, fill=1, stroke=0)
        c.setFillColorRGB(1, 1, 1)
        c.setFont("Helvetica", 13)
        c.drawString(44, 670, r["name"])
        c.setFont("Helvetica-Bold", 30)
        c.drawString(44, 618, "Service invoice")
        c.setFillColor(HexColor("#233b43"))
        c.setFont("Helvetica", 13)
        c.drawString(44, 548, "Bill to  |  Rivergate Bank, Facilities Division")
        c.drawString(44, 518, "Branch maintenance service")
        fields = list(f)
        if layout % 3 == 1:
            fields = [
                "number",
                "date",
                "vendor",
                "po",
                "currency",
                "line_amount",
                "amount",
                "account",
            ]
        label_map = dict(
            zip(
                (
                    "vendor",
                    "number",
                    "date",
                    "po",
                    "currency",
                    "line_amount",
                    "amount",
                    "account",
                ),
                labels,
            )
        )
        for index, key in enumerate(fields):
            y = 458 - index * 42
            value = money(f[key]) if key in ("amount", "line_amount") else f[key]
            if key == "amount" and r["kind"] == "unreadable":
                value = " "
            c.setFont("Helvetica-Bold" if key == "amount" else "Helvetica", 16)
            c.drawString(46, y, f"{label_map[key]}: {value}")
            if key == "amount" and r["kind"] == "unreadable":
                c.setFillColor(HexColor("#a1a8aa"))
                c.roundRect(180, y - 2, 78, 12, 3, fill=1, stroke=0)
                c.setFillColor(HexColor("#233b43"))
        c.setFont("Helvetica", 10)
        c.drawString(44, 49, "Fictional training document  |  Accounts payable sandbox")
        c.showPage()
        c.save()
        if scan:
            prefix = Path(tmp) / "scan"
            subprocess.run(
                [
                    "pdftoppm",
                    "-scale-to",
                    "1800",
                    "-gray",
                    "-singlefile",
                    "-png",
                    str(pdf),
                    str(prefix),
                ],
                check=True,
            )
            with Image.open(prefix.with_suffix(".png")) as img:
                img.filter(
                    ImageFilter.GaussianBlur(1.0 if r["kind"] == "unreadable" else 0.35)
                ).save(path)


def generate(dest, heldout=False):
    dest.mkdir(parents=True, exist_ok=True)
    labels = []
    for i in range(40 if heldout else 5):
        r = case(i, heldout)
        scan = i % 3 == 1 if heldout else i in (3, 4)
        scan = scan or r["kind"] == "unreadable"
        output = dest / (
            f"{i + 1:02d}-"
            + (r["number"] if heldout else r["kind"])
            + (".png" if scan else ".pdf")
        )
        # The demo duplicate is a rescan of the first invoice. Submit in manifest order.
        doc = case(0) if not heldout and i == 3 else r
        render(output, doc, i, scan)
        f = values(doc)
        labels.append(
            {
                "file": output.name,
                "case": r["kind"],
                "expected": EXPECTED[r["kind"]],
                "legible": r["kind"] != "unreadable",
                "scan": scan,
                "fields": {k: f[k] for k in ("vendor", "number", "currency", "amount")},
            }
        )
    (dest / "manifest.json").write_text(
        json.dumps(labels, indent=2) + "\n", encoding="utf-8"
    )
    if not heldout:
        r = case(0)
        (dest / "reference-records.json").write_text(
            json.dumps(
                {
                    "vendor": {
                        "id": r["vendor"],
                        "name": r["name"],
                        "approved_beneficiary": r["account"],
                    },
                    "purchase_order": {
                        "id": r["po"],
                        "vendor": r["vendor"],
                        "currency": "INR",
                        "amount_paise": r["amount"],
                    },
                    "service_receipt": {
                        "id": r["receipt"],
                        "po": r["po"],
                        "accepted": True,
                    },
                    "high_value_order": case(1)["po"],
                    "sequence": "Submit the clean invoice before its duplicate scan.",
                },
                indent=2,
            )
            + "\n"
        )
    return labels


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--heldout", action="store_true")
    args = parser.parse_args()
    generate(ROOT / "examples" / ("heldout" if args.heldout else "demo"), args.heldout)
