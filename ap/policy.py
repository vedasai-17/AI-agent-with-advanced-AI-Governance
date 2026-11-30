import hashlib
import json
import os
from dataclasses import dataclass

from cedarpy import is_authorized
from sqlalchemy import and_, or_, select

from .db import Historical, Invoice, Order, Posting, Receipt, ROOT, Vendor

RULES = (ROOT / "policy/finance.cedar").read_text()
LIMIT = 2500000
VERSION = "ap-v1-" + hashlib.sha256((RULES + str(LIMIT)).encode()).hexdigest()[:10]
RECONCILIATION_VERSION = "reconciliation-v1-" + VERSION
PAYABLE_STATES = ("review", "ready", "queued")


def reconciliation_mode():
    return os.getenv("INVOICE_MODE") in ("reconciliation", "orchestration")


def policy_version():
    return RECONCILIATION_VERSION if reconciliation_mode() else VERSION


def temporal_version():
    rule = (ROOT / "policy/after-edit.dw").read_bytes()
    return "dogwood-v1-" + hashlib.sha256(rule).hexdigest()[:12]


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


def pending_duplicate(s, inv, vendor, number):
    query = select(Invoice.id).where(
        Invoice.id != inv.id,
        Invoice.status.in_(PAYABLE_STATES),
        Invoice.fields["vendor"].as_string() == vendor,
        Invoice.fields["number"].as_string() == number,
    )
    if inv.status in PAYABLE_STATES:
        # Earlier profiles can contain multiple payable copies. Rechecks
        # give the oldest of those existing copies precedence.
        query = query.where(
            or_(
                Invoice.created < inv.created,
                and_(Invoice.created == inv.created, Invoice.id < inv.id),
            )
        )
    return s.scalar(query.order_by(Invoice.created, Invoice.id).limit(1))


def assess(s, inv):
    fields = inv.fields
    vendor = s.get(Vendor, fields["vendor"]) if fields.get("vendor") else None
    order = s.get(Order, fields["po"]) if fields.get("po") else None
    receipt = s.scalar(select(Receipt).where(Receipt.po == order.id)) if order else None
    findings = []
    reconcile = reconciliation_mode()

    def check(code, passed, level, detail, *, reason=None, reference=None):
        finding = dict(code=code, passed=bool(passed), level=level, detail=detail)
        if reconcile:
            if reason and not passed:
                finding["reason"] = reason
            if reference:
                finding["reference"] = reference
        findings.append(finding)

    required = (
        "vendor",
        "number",
        "date",
        "currency",
        "po",
        "amount",
        "line_amount",
        "account",
    )
    missing = [key for key in required if not fields.get(key)]
    check(
        "FIELDS",
        not missing,
        "correct",
        "Required fields present" if not missing else "Missing " + ", ".join(missing),
        reason="MISSING_FIELDS",
    )
    check(
        "DOCUMENT",
        not fields.get("ambiguous"),
        "correct",
        "Document evidence must be unambiguous",
        reason="UNCERTAIN_DOCUMENT",
    )
    if fields.get("beneficiary_conflict"):
        check(
            "BENEFICIARY_CONFLICT",
            False,
            "hold",
            "Conflicting or unreadable beneficiary evidence requires independent verification",
        )
    if fields.get("vendor"):
        check(
            "VENDOR",
            vendor,
            "hold",
            ("Approved vendor " if vendor else "Unknown vendor ") + fields["vendor"],
            reason="UNKNOWN_VENDOR",
            reference=fields["vendor"],
        )
    if vendor and fields.get("account"):
        check(
            "BENEFICIARY",
            fields["account"] == vendor.beneficiary,
            "hold",
            "Beneficiary must match approved vendor master",
            reason="BENEFICIARY_MISMATCH",
            reference=vendor.id,
        )
    if fields.get("po"):
        vendor_matches = order and (
            order.vendor == fields.get("vendor")
            or (reconcile and not fields.get("vendor"))
        )
        check(
            "ORDER",
            vendor_matches,
            "hold",
            "Purchase order " + fields["po"],
            reason="ORDER_VENDOR_MISMATCH" if order else "UNKNOWN_ORDER",
            reference=fields["po"],
        )
    if order:
        if fields.get("currency"):
            check(
                "CURRENCY",
                fields["currency"] == order.currency,
                "hold",
                "Purchase order currency " + order.currency,
                reason="CURRENCY_MISMATCH",
                reference=order.id,
            )
        if fields.get("amount"):
            check(
                "AMOUNT",
                fields["amount"] == order.amount,
                "hold",
                f"Order {order.id} authorizes {order.amount} paise",
                reason="AMOUNT_MISMATCH",
                reference=order.id,
            )
        receipt_detail = "No service receipt"
        if receipt:
            receipt_detail = f"Service receipt {receipt.id} " + (
                "accepted" if receipt.accepted else "is unaccepted"
            )
        check(
            "RECEIPT",
            receipt and receipt.accepted,
            "hold",
            receipt_detail,
            reason="RECEIPT_UNACCEPTED" if receipt else "RECEIPT_MISSING",
            reference=receipt.id if receipt else order.id,
        )
        used = s.scalar(
            select(Posting.id).where(Posting.po == order.id, Posting.invoice != inv.id)
        )
        check(
            "ORDER_BALANCE",
            not used,
            "hold",
            "Order previously settled" if used else "Order available",
            reason="ORDER_ALREADY_PAID",
            reference=used or order.id,
        )
    if fields.get("amount") and fields.get("line_amount"):
        check(
            "LINES",
            fields["line_amount"] == fields["amount"],
            "hold",
            "Line item sum must equal invoice total",
            reason="LINE_TOTAL_MISMATCH",
        )
    if vendor and fields.get("number"):
        number = fields["number"]
        historic = s.scalar(
            select(Historical.id).where(
                Historical.vendor == vendor.id, Historical.number == number
            )
        )
        prior = s.scalar(
            select(Posting.id).where(
                Posting.vendor == vendor.id,
                Posting.number == number,
                Posting.invoice != inv.id,
            )
        )
        pending = (
            pending_duplicate(s, inv, vendor.id, number)
            if reconcile and not (historic or prior)
            else None
        )
        if historic:
            reason, detail = (
                "HISTORICAL_DUPLICATE",
                "Invoice already appears in payment history",
            )
        elif prior:
            reason, detail = "LEDGER_DUPLICATE", "Invoice already posted to the ledger"
        elif pending:
            reason, detail = (
                "PENDING_DUPLICATE",
                "Invoice already has a copy awaiting or cleared for payment",
            )
        else:
            reason, detail = (
                None,
                "Invoice number is available for this vendor"
                if reconcile
                else "No previous payment",
            )
        check(
            "DUPLICATE",
            not (historic or prior or pending),
            "hold",
            detail if reconcile else (historic or prior or detail),
            reason=reason,
            reference=historic or prior or pending,
        )
    return findings


def route(inv, findings):
    outcome = {
        "high": "held",
        "unassessed": "needs_fields",
        "medium": "review",
        "low": "ready",
    }[risk_band(inv, findings)]
    return "review" if outcome == "ready" and reconciliation_mode() else outcome


def risk_band(inv, findings):
    failed = {finding["level"] for finding in findings if not finding["passed"]}
    if "hold" in failed:
        return "high"
    if not findings or "correct" in failed:
        return "unassessed"
    if (
        inv.revision > 1
        or inv.fields.get("amount", 0) > LIMIT
        or (inv.fields.get("manual") and not reconciliation_mode())
    ):
        return "medium"
    return "low"


def routing_reasons(inv):
    failed = [
        finding.get("reason", finding["code"])
        for finding in inv.findings
        if not finding["passed"]
    ]
    if failed:
        return failed
    if inv.fields.get("amount", 0) > LIMIT:
        return ["APPROVAL_LIMIT"]
    if inv.revision > 1 or (inv.fields.get("manual") and not reconciliation_mode()):
        return ["REVISED_EVIDENCE"]
    return (
        ["INDEPENDENT_APPROVAL_REQUIRED"]
        if reconciliation_mode() and risk_band(inv, inv.findings) == "low"
        else []
    )
