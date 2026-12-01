import asyncio
import logging
import os
from contextlib import asynccontextmanager, suppress

import httpx
from fastapi import Depends, FastAPI, File, HTTPException, Response, UploadFile
from pydantic import BaseModel, Field
from prometheus_client import CONTENT_TYPE_LATEST, Gauge, generate_latest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import auth, db, fixtures, storage
from .db import Control, Event, Invoice, Posting, engine, event, transaction
from .documents import LABELS, LIMIT_BYTES, normalize
from .ledger import submit
from .policy import (
    Actor,
    allowed,
    assess,
    policy_version,
    reconciliation_mode,
    risk_band,
    route,
    routing_reasons,
)

log = logging.getLogger(__name__)
BACKLOG = Gauge("custodian_invoices", "Invoice counts by current state", ["status"])
FROZEN = Gauge("custodian_payments_frozen", "Operator payment freeze state")
POSTINGS = Gauge("custodian_postings", "Durable sandbox posting count")
UNARCHIVED = Gauge("custodian_unarchived_events", "Audit events waiting to be archived")


def invoice_mode():
    mode = os.getenv("INVOICE_MODE")
    return (
        mode
        if mode in ("extraction", "reconciliation", "orchestration", "assisted")
        else "manual"
    )


def advance(run, revision):
    mode = invoice_mode()
    if mode in ("assisted", "orchestration"):
        from .workflow import drive

        try:
            drive(run, revision)
        except httpx.HTTPError as exc:
            raise HTTPException(
                503, "Workflow paused after a service error. Retry this invoice."
            ) from exc
        return
    with Session(engine) as s:
        status = s.get(Invoice, run).status
    if mode in ("extraction", "reconciliation") and status in ("received", "extracted"):
        from .intake import process

        process(run, revision)
    elif status in ("ready", "queued"):
        try:
            submit(run, revision)
        except httpx.HTTPError as exc:
            raise HTTPException(
                503, "Ledger unavailable. The approved invoice can be retried."
            ) from exc


def archive_batch():
    if not os.getenv("S3_ENDPOINT"):
        return
    with Session(engine) as s:
        batch = s.scalars(
            select(Event).where(Event.archived.is_(False)).order_by(Event.id).limit(100)
        ).all()
        for e in batch:
            e.archived = storage.archive(e)
        s.commit()


async def archive_worker():
    while True:
        try:
            await asyncio.to_thread(archive_batch)
        except Exception:
            log.exception("Audit archive retry scheduled")
        await asyncio.sleep(5)


@asynccontextmanager
async def lifespan(app):
    if os.getenv("PRESEEDED") != "1":
        db.init()
        fixtures.seed()
    storage.setup()
    if invoice_mode() in ("assisted", "orchestration"):
        from .workflow import init_checkpoints

        init_checkpoints()
    task = asyncio.create_task(archive_worker())
    try:
        yield
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(title="Custodian accounts payable", lifespan=lifespan)


class Login(BaseModel):
    username: str
    password: str = Field(max_length=512)


class Revision(BaseModel):
    revision: int


class Decision(Revision):
    approve: bool


class Correction(Revision):
    fields: dict[str, str]


class Freeze(BaseModel):
    frozen: bool


def authorize(actor, action, run="system", **ctx):
    if not allowed(actor, action, run, **ctx):
        with transaction() as s:
            event(
                s, run, actor.id, "access_denied", tool=action, policy=policy_version()
            )
        raise HTTPException(403, "Action denied by finance policy")


def invoice(s, run):
    obj = s.get(Invoice, run)
    if not obj:
        raise HTTPException(404, "Unknown invoice")
    return obj


def check_revision(inv, revision):
    if inv.revision != revision:
        raise HTTPException(409, "Invoice changed. Refresh before continuing.")


def show_event(e):
    return dict(
        id=e.id,
        at=e.at,
        actor=e.actor,
        action=e.action,
        details=e.details,
        archived=e.archived,
    )


def public(inv):
    return dict(
        id=inv.id,
        name=inv.name,
        created=inv.created,
        owner=inv.owner,
        revision=inv.revision,
        status=inv.status,
        fields={k: v for k, v in inv.fields.items() if k != "account"},
        summary=inv.summary,
        models=inv.models,
        evidence=inv.evidence,
        findings=inv.findings,
        risk_band=risk_band(inv, inv.findings),
        routing_reasons=routing_reasons(inv),
        approved_by=inv.approved_by,
        policy=policy_version(),
    )


def detail(run):
    with Session(engine) as s:
        inv = invoice(s, run)
        payment = s.scalar(select(Posting).where(Posting.invoice == run))
        events = s.scalars(
            select(Event).where(Event.run == run).order_by(Event.id)
        ).all()
        result = {
            **public(inv),
            "ledger": payment.id if payment else None,
            "events": [show_event(e) for e in events],
        }
    if invoice_mode() == "orchestration":
        from .workflow import progress

        result["workflow"] = progress(run, result["revision"])
    return result


@app.get("/health")
def health():
    return {"status": "ok"}


@app.post("/session")
def login(body: Login, response: Response):
    token = auth.sign_in(body.username, body.password)
    response.set_cookie(
        "ap_session",
        token,
        httponly=True,
        samesite="strict",
        secure=os.getenv("COOKIE_SECURE") == "1",
        max_age=7200,
        path="/",
    )
    return {"signed_in": True}


@app.delete("/session")
def logout(response: Response, actor: Actor = Depends(auth.identity)):
    response.delete_cookie("ap_session", path="/")
    return {"signed_out": True}


@app.get("/session")
def session(actor: Actor = Depends(auth.identity)):
    mode = invoice_mode()
    return {
        "user": actor.id,
        "role": actor.role,
        "invoice_mode": mode,
        "hosted_models": mode != "manual" and bool(os.getenv("LITELLM_URL")),
    }


@app.get("/invoices")
def inbox(actor: Actor = Depends(auth.identity)):
    authorize(actor, "read")
    with Session(engine) as s:
        return {
            "frozen": s.get(Control, 1).frozen,
            "items": [
                {**public(inv), "ledger": reference}
                for inv, reference in s.execute(
                    select(Invoice, Posting.id)
                    .outerjoin(Posting, Posting.invoice == Invoice.id)
                    .order_by(Invoice.created.desc())
                )
            ],
        }


@app.post("/invoices", status_code=201)
def upload(file: UploadFile = File(...), actor: Actor = Depends(auth.identity)):
    authorize(actor, "upload")
    read_invoice = invoice_mode() != "manual"
    data = file.file.read(LIMIT_BYTES + 1)
    if len(data) > LIMIT_BYTES:
        raise HTTPException(413, "Maximum document size is 8 MiB")
    magic = next(
        (
            m
            for sig, m in [
                (b"%PDF-", "application/pdf"),
                (b"\x89PNG\r\n\x1a\n", "image/png"),
                (b"\xff\xd8\xff", "image/jpeg"),
            ]
            if data.startswith(sig)
        ),
        None,
    )
    if not magic:
        raise HTTPException(415, "Choose a PDF, PNG or JPEG")
    digest = storage.save(data)
    with transaction() as s:
        inv = Invoice(
            owner=actor.id,
            name=(file.filename or "Invoice").replace("\\", "/").split("/")[-1][:150],
            digest=digest,
            media=magic,
            status="received" if read_invoice else "needs_fields",
        )
        s.add(inv)
        s.flush()
        event(
            s,
            inv.id,
            actor.id,
            "received",
            sha256=digest,
            revision=1,
            status=inv.status,
        )
        run = inv.id
    if read_invoice:
        advance(run, 1)
    return detail(run)


@app.get("/invoices/{run}")
def get_invoice(run: str, actor: Actor = Depends(auth.identity)):
    authorize(actor, "read", run)
    return detail(run)


@app.get("/invoices/{run}/original")
def original(run: str, actor: Actor = Depends(auth.identity)):
    authorize(actor, "read", run)
    with Session(engine) as s:
        inv = invoice(s, run)
        return Response(
            storage.read(inv.digest),
            media_type=inv.media,
            headers={
                "Content-Disposition": "attachment",
                "Cache-Control": "no-store",
                "X-Content-Type-Options": "nosniff",
            },
        )


@app.patch("/invoices/{run}")
def edit(run: str, body: Correction, actor: Actor = Depends(auth.identity)):
    authorize(actor, "edit", run)
    manual = invoice_mode() not in ("assisted", "orchestration")
    reconcile = reconciliation_mode()
    with transaction() as s:
        inv = invoice(s, run)
        check_revision(inv, body.revision)
        editable = ("needs_fields", "review", "queued", "ready")
        if manual:
            editable += ("held", "received")
        if inv.status not in editable:
            raise HTTPException(
                409, "This invoice cannot be edited in its current state"
            )
        if not body.fields or not set(body.fields) <= set(LABELS):
            raise HTTPException(422, "Supply recognized invoice fields")
        fields = dict(inv.fields)
        evidence = dict(inv.evidence)
        for key, raw in body.fields.items():
            value = normalize(key, raw)
            if value is None:
                raise HTTPException(422, "Invalid field: " + key)
            if (
                (not manual or reconcile)
                and key in ("account", "vendor", "po", "number")
                and fields.get(key)
                and fields[key] != value
            ):
                raise HTTPException(
                    409,
                    "Previously identified vendor, beneficiary and references require a new document",
                )
            fields[key] = value
            evidence[key] = [
                {
                    "source": "manual entry" if manual else "manual correction",
                    "actor": actor.id,
                    "revision": inv.revision + 1,
                    "text": "[masked]" if key == "account" else raw,
                }
            ]
        inv.fields = {**fields, "ambiguous": False, "manual": True}
        inv.revision += 1
        inv.evidence, inv.last_editor = evidence, actor.id
        inv.approved_by, inv.approved_revision, inv.status = None, None, "extracted"
        event(
            s,
            run,
            actor.id,
            "details_entered" if manual else "revised",
            revision=inv.revision,
            fields=sorted(body.fields),
        )
        rev = inv.revision
        if reconcile and manual:
            from .intake import record_reconciliation

            outcome, checks = record_reconciliation(s, inv, actor.id)
        elif manual:
            inv.findings = assess(s, inv)
            inv.status = route(inv, inv.findings)
            inv.summary = ""
            event(
                s,
                run,
                actor.id,
                "submitted_for_review" if inv.status == "review" else "entry_checked",
                revision=rev,
                status=inv.status,
                policy=policy_version(),
                checks=inv.findings,
            )
    if reconcile and manual:
        from .intake import summarize_reconciliation

        summarize_reconciliation(run, rev, outcome, checks)
    elif not manual:
        advance(run, rev)
    return detail(run)


@app.post("/invoices/{run}/review")
def review(run: str, body: Decision, actor: Actor = Depends(auth.identity)):
    with Session(engine) as s:
        inv = invoice(s, run)
        independent = actor.id not in (inv.owner, inv.last_editor)
    authorize(actor, "review", run, independent=independent)
    with transaction() as s:
        inv = invoice(s, run)
        check_revision(inv, body.revision)
        if actor.id in (inv.owner, inv.last_editor):
            raise HTTPException(403, "Independent approval required")
        if inv.status == "review":
            if body.approve:
                inv.approved_by, inv.approved_revision, inv.status = (
                    actor.id,
                    inv.revision,
                    "ready",
                )
            else:
                inv.status = "rejected"
            event(
                s,
                run,
                actor.id,
                "approved" if body.approve else "rejected",
                revision=inv.revision,
                policy=policy_version(),
            )
        elif not (
            body.approve
            and inv.approved_by == actor.id
            and inv.status in ("ready", "queued", "posted")
        ):
            raise HTTPException(409, "Invoice is not awaiting this decision")
    advance(run, body.revision)
    return detail(run)


@app.post("/invoices/{run}/retry")
def retry(run: str, body: Revision, actor: Actor = Depends(auth.identity)):
    authorize(actor, "retry", run)
    with transaction() as s:
        inv = invoice(s, run)
        check_revision(inv, body.revision)
        if inv.status == "provider_error":
            inv.status = "extracted" if inv.models.get("extraction") else "received"
        elif (
            reconciliation_mode()
            and inv.status == "held"
            and "PENDING_DUPLICATE" in routing_reasons(inv)
        ):
            inv.status = "extracted"
            inv.approved_by, inv.approved_revision = None, None
        event(s, run, actor.id, "retry", revision=inv.revision)
    advance(run, body.revision)
    # A summary outage never changes the verified route. An authorized retry can
    # recover the missing explanation before independent review is completed.
    with Session(engine) as s:
        inv = invoice(s, run)
        summary_retry = (
            invoice_mode() == "orchestration"
            and inv.revision == body.revision
            and inv.status in ("review", "held")
            and not inv.models.get("risk")
        )
        outcome, checks = inv.status, inv.findings
    if summary_retry:
        from .intake import summarize_reconciliation
        from .runtime import scope

        with scope("review_summary", run):
            summarize_reconciliation(run, body.revision, outcome, checks)
    return detail(run)


@app.put("/control/freeze")
def freeze(body: Freeze, actor: Actor = Depends(auth.identity)):
    authorize(actor, "freeze")
    with transaction() as s:
        s.get(Control, 1).frozen = body.frozen
        event(
            s,
            "system",
            actor.id,
            "freeze" if body.frozen else "unfreeze",
            policy=policy_version(),
        )
    return {"frozen": body.frozen}


@app.get("/audit")
def audit(reference: str = "", actor: Actor = Depends(auth.identity)):
    authorize(actor, "read")
    with Session(engine) as s:
        if reference:
            entry = s.get(Posting, reference)
            if not entry:
                raise HTTPException(404, "Unknown ledger reference")
            return detail(entry.invoice)
        rows = s.scalars(select(Event).order_by(Event.id.desc()).limit(200))
        return [dict(run=e.run, **show_event(e)) for e in rows]


@app.get("/metrics", include_in_schema=False)
def metrics():
    with Session(engine) as s:
        FROZEN.set(s.get(Control, 1).frozen)
        POSTINGS.set(s.scalar(select(func.count()).select_from(Posting)))
        BACKLOG.clear()
        UNARCHIVED.set(
            s.scalar(
                select(func.count()).select_from(Event).where(Event.archived.is_(False))
            )
        )
        for status, count in s.execute(
            select(Invoice.status, func.count()).group_by(Invoice.status)
        ):
            BACKLOG.labels(status).set(count)
    return Response(generate_latest(), headers={"Content-Type": CONTENT_TYPE_LATEST})
