import hmac
import os

import httpx
from fastapi import FastAPI, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from .db import Control, Event, Invoice, Posting, Vendor, event, transaction
from .policy import (
    Actor,
    allowed,
    assess,
    policy_version,
    reconciliation_mode,
    route,
    temporal_version,
)

POSTER = Actor("poster", "service")
app = FastAPI(title="Custodian internal ledger", docs_url=None, redoc_url=None)


def submit(run, revision):
    from .runtime import require

    require("post_payment")
    url = os.getenv("LEDGER_URL")
    if not url:
        return post(run, revision)
    if os.getenv("SPIFFE_ENDPOINT_SOCKET"):
        from .workload import poster_token

        token = poster_token()
    else:
        token = os.environ["LEDGER_TOKEN"]
    response = httpx.post(
        url + "/post",
        json={"invoice": run, "revision": revision},
        headers={"Authorization": "Bearer " + token},
        timeout=15,
    )
    response.raise_for_status()
    return response.json()["status"]


def post(run, revision, actor=POSTER, workload=None):
    from .runtime import require

    require("post_payment")
    with transaction() as s:
        inv = s.get(Invoice, run)
        if not inv:
            raise LookupError(run)
        if actor != POSTER:
            event(s, run, actor.id, "tool_denied", tool="post", policy=policy_version())
            return "denied"
        if revision != inv.revision:
            event(
                s,
                run,
                actor.id,
                "stale_revision",
                requested=revision,
                current=inv.revision,
            )
            return "stale"
        previous = s.scalar(select(Posting).where(Posting.invoice == run))
        if previous:
            return "posted"
        checks = assess(s, inv)
        expected = route(inv, checks)
        independent = inv.approved_by and inv.approved_by not in (
            inv.owner,
            inv.last_editor,
        )
        approved = bool(independent and inv.approved_revision == revision)
        if approved and os.getenv("DOGWOOD_URL"):
            history = s.scalars(
                select(Event)
                .where(Event.run == run, Event.action == "approved")
                .order_by(Event.id)
            ).all()
            temporal_allowed = False
            try:
                response = httpx.post(
                    os.environ["DOGWOOD_URL"] + "/authorize",
                    json={
                        "invoice": run,
                        "revision": revision,
                        "approvals": [e.details["revision"] for e in history],
                    },
                    timeout=7,
                )
                response.raise_for_status()
                temporal_allowed = response.json().get("allowed") is True
            except (httpx.HTTPError, ValueError):
                pass
            event(
                s,
                run,
                actor.id,
                "temporal_policy",
                revision=revision,
                permitted=temporal_allowed,
                policy=temporal_version(),
                rule="approve_current_revision",
                approvals=[e.details["revision"] for e in history],
            )
            approved = approved and temporal_allowed
        frozen = s.get(Control, 1).frozen
        context = {
            "frozen": frozen,
            "ready": inv.status in ("ready", "queued"),
            "verified": expected in ("ready", "review"),
            "auto": expected == "ready",
            "approved": approved,
        }
        permitted = allowed(actor, "post", run, **context)
        event(
            s,
            run,
            actor.id,
            "posting_policy",
            revision=revision,
            policy=policy_version(),
            permitted=permitted,
            workload=workload or actor.id,
            **context,
            **({"checks": checks} if reconciliation_mode() else {}),
        )
        if not permitted:
            if context["ready"]:
                inv.status = (
                    expected
                    if expected not in ("ready", "review")
                    else "queued"
                    if frozen or (independent and inv.approved_revision == revision)
                    else "review"
                )
                inv.findings = checks
            return inv.status
        f = inv.fields
        posting = Posting(
            invoice=run,
            vendor=f["vendor"],
            number=f["number"],
            po=f["po"],
            amount=f["amount"],
            currency=f["currency"],
            beneficiary=s.get(Vendor, f["vendor"]).beneficiary,
            revision=revision,
        )
        s.add(posting)
        s.flush()
        inv.status = "posted"
        event(
            s,
            run,
            actor.id,
            "posted",
            reference=posting.id,
            amount=f["amount"],
            revision=revision,
            approved_by=inv.approved_by,
            policy=policy_version(),
            models=inv.models,
            workload=workload or actor.id,
        )
        return "posted"


class PostRequest(BaseModel):
    invoice: str
    revision: int


@app.post("/post")
def endpoint(body: PostRequest, authorization: str = Header(default="")):
    workload = POSTER.id
    if os.getenv("SPIFFE_ENDPOINT_SOCKET"):
        from .workload import POSTER_ID, verify_poster

        valid = verify_poster(authorization.removeprefix("Bearer "))
        workload = POSTER_ID
    else:
        token = os.environ.get("LEDGER_TOKEN")
        valid = bool(token and hmac.compare_digest(authorization, "Bearer " + token))
    if not valid:
        with transaction() as session:
            event(
                session,
                body.invoice,
                "unrecognized_workload",
                "tool_denied",
                tool="post_payment",
            )
        raise HTTPException(403, "Unrecognized workload")
    try:
        from .runtime import scope

        with scope("poster", body.invoice):
            return {"status": post(body.invoice, body.revision, workload=workload)}
    except LookupError as exc:
        raise HTTPException(404, "Unknown invoice") from exc
