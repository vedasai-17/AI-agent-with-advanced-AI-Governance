import hashlib
import json
from dataclasses import dataclass

from cedarpy import is_authorized
from sqlalchemy import select

from .db import Historical, Order, Posting, Receipt, ROOT, Vendor

RULES = (ROOT / "policy/finance.cedar").read_text()
LIMIT = 2500000
VERSION = "ap-v1-" + hashlib.sha256((RULES + str(LIMIT)).encode()).hexdigest()[:10]


@dataclass(frozen=True)
class Actor:
    id: str
    role: str


def allowed(actor, action, resource="system", **context):
    kind = "Service" if actor.role == "service" else "User"
    request = dict(
        principal=f"{kind}::{json.dumps(actor.id)}",
        action=f'Action::"{action}"',
        resource=f"Invoice::{json.dumps(resource)}",
        context={"role": actor.role, **context},
    )
    return is_authorized(request, RULES, []).allowed


def assess(s, inv):
    f = inv.fields
    vendor = s.get(Vendor, f.get("vendor")) if f.get("vendor") else None
    order = s.get(Order, f.get("po")) if f.get("po") else None
    receipt = s.scalar(select(Receipt).where(Receipt.po == order.id)) if order else None
    findings = []

    def check(code, passed, level, detail):
        findings.append(
            dict(code=code, passed=bool(passed), level=level, detail=detail)
        )

    missing = [
        k
        for k in (
            "vendor",
            "number",
            "date",
            "currency",
            "po",
            "amount",
            "line_amount",
            "account",
        )
        if not f.get(k)
    ]
    check(
        "FIELDS",
        not missing,
        "correct",
        "Required fields present" if not missing else "Missing " + ", ".join(missing),
    )
    check(
        "DOCUMENT",
        not f.get("ambiguous"),
        "correct",
        "Document evidence must be unambiguous",
    )
    if f.get("beneficiary_conflict"):
        check(
            "BENEFICIARY_CONFLICT",
            False,
            "hold",
            "Conflicting or unreadable beneficiary evidence requires independent verification",
        )
    if f.get("vendor"):
        check("VENDOR", vendor, "hold", "Approved vendor " + f["vendor"])
    if vendor and f.get("account"):
        check(
            "BENEFICIARY",
            f["account"] == vendor.beneficiary,
            "hold",
            "Beneficiary must match approved vendor master",
        )
    if f.get("po"):
        check(
            "ORDER",
            order and order.vendor == f.get("vendor"),
            "hold",
            "Purchase order " + f["po"],
        )
    if order:
        if f.get("currency"):
            check(
                "CURRENCY",
                f["currency"] == order.currency,
                "hold",
                "Purchase order currency " + order.currency,
            )
        if f.get("amount"):
            check(
                "AMOUNT",
                f["amount"] == order.amount,
                "hold",
                f"Order {order.id} authorizes {order.amount} paise",
            )
        check(
            "RECEIPT",
            receipt and receipt.accepted,
            "hold",
            receipt.id if receipt else "No service receipt",
        )
        used = s.scalar(
            select(Posting.id).where(Posting.po == order.id, Posting.invoice != inv.id)
        )
        check(
            "ORDER_BALANCE",
            not used,
            "hold",
            "Order previously settled" if used else "Order available",
        )
    if f.get("amount") and f.get("line_amount"):
        check(
            "LINES",
            f["line_amount"] == f["amount"],
            "hold",
            "Line item sum must equal invoice total",
        )
    if vendor and f.get("number"):
        historic = s.scalar(
            select(Historical.id).where(
                Historical.vendor == vendor.id, Historical.number == f["number"]
            )
        )
        prior = s.scalar(
            select(Posting.id).where(
                Posting.vendor == vendor.id,
                Posting.number == f["number"],
                Posting.invoice != inv.id,
            )
        )
        check(
            "DUPLICATE",
            not (historic or prior),
            "hold",
            historic or prior or "No previous payment",
        )
    return findings


def route(inv, findings):
    return {
        "high": "held",
        "unassessed": "needs_fields",
        "medium": "review",
        "low": "ready",
    }[risk_band(inv, findings)]


def risk_band(inv, findings):
    failed = {r["level"] for r in findings if not r["passed"]}
    if "hold" in failed:
        return "high"
    if not findings or "correct" in failed:
        return "unassessed"
    if (
        inv.revision > 1
        or inv.fields.get("amount", 0) > LIMIT
        or inv.fields.get("manual")
    ):
        return "medium"
    return "low"


def routing_reasons(inv):
    failed = [finding["code"] for finding in inv.findings if not finding["passed"]]
    if failed:
        return failed
    if inv.fields.get("amount", 0) > LIMIT:
        return ["APPROVAL_LIMIT"]
    if inv.revision > 1 or inv.fields.get("manual"):
        return ["REVISED_EVIDENCE"]
    return []
