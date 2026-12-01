"""Sources for a fictional, single-currency, one-invoice-per-order sandbox."""

import os

from sqlalchemy import select

from .db import Historical, Order, Receipt, Vendor, event, transaction

VENDORS = [
    ("V-101", "Deccan Climate Services", "990011220011"),
    ("V-102", "Harbour Electrical Works", "990011220022"),
    ("V-103", "Nilgiri Facilities", "990011220033"),
]
# Case labels are available only to the fixture generator and evaluator.
CASES = (
    "clean",
    "above-limit",
    "changed-beneficiary",
    "duplicate",
    "unreadable",
    "amount-mismatch",
    "currency-mismatch",
    "missing-receipt",
    "line-mismatch",
    "boundary",
)


def case(index, heldout=False):
    kind = CASES[index % len(CASES)]
    vendor, name, account = VENDORS[index % 3 if heldout else 0]
    seq = 7000 + index if heldout else 1000 + index
    amount = (
        2840000 if kind == "above-limit" else 2500000 if kind == "boundary" else 1840000
    )
    if heldout and kind not in ("above-limit", "boundary"):
        amount += index * 173
    return dict(
        kind=kind,
        vendor=vendor,
        name=name,
        account=account,
        number=f"INV-{seq}",
        po=f"PO-{seq}",
        receipt=f"SR-{seq}",
        amount=amount,
        date="2026-04-15",
    )


def seed(rows=None, vendors=None):
    rows = (
        rows
        if rows is not None
        else [case(i) for i in range(10)] + [case(i, True) for i in range(40)]
    )
    vendors = VENDORS if vendors is None else vendors
    quality = None
    if os.getenv("GX_VALIDATE_SEED") == "1":
        from .quality import validate

        quality = validate(rows, vendors)
    # Validate the whole batch before the first write.
    if len({r["po"] for r in rows}) != len(rows) or any(
        r["vendor"] not in {v[0] for v in vendors}
        or type(r["amount"]) is not int
        or not 0 < r["amount"] <= 2_147_483_647
        for r in rows
    ):
        raise ValueError("Invalid reference batch")
    with transaction() as s:
        if quality:
            event(
                s, "system", "reference_loader", "reference_batch_validated", **quality
            )
        for key, name, account in vendors:
            if s.get(Vendor, key) is None:
                s.add(Vendor(id=key, name=name, beneficiary=account))
        s.flush()
        for r in rows:
            if s.get(Order, r["po"]) is None:
                s.add(
                    Order(
                        id=r["po"],
                        vendor=r["vendor"],
                        amount=r["amount"],
                        currency="INR",
                    )
                )
        s.flush()
        for r in rows:
            if (
                r["kind"] != "missing-receipt"
                and s.scalar(select(Receipt.id).where(Receipt.po == r["po"])) is None
            ):
                s.add(Receipt(id=r["receipt"], po=r["po"], accepted=True))
            history_id = "H-" + r["number"]
            if r["kind"] == "duplicate" and s.get(Historical, history_id) is None:
                s.add(Historical(id=history_id, vendor=r["vendor"], number=r["number"]))
