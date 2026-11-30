"""Phase 3 document intake feeding the existing independent approval queue."""

import httpx
from sqlalchemy.orm import Session

from . import documents, models, storage
from .db import Invoice, engine, event, transaction
from .policy import VERSION, assess, route


def provider_error(run, revision, stage, expected):
    with transaction() as session:
        row = session.get(Invoice, run)
        if row.revision == revision and row.status == expected:
            row.status = "provider_error"
            event(session, run, stage, "provider_unavailable", revision=revision)


def read_document(data):
    try:
        return documents.parse(documents.pages_for(data))
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 422:
            raise
    except httpx.TransportError:
        raise
    except Exception:
        # Local parsers may reject an image or encrypted/corrupt document.
        pass
    return {"ambiguous": True}, {}


def process(run, revision):
    with Session(engine) as session:
        row = session.get(Invoice, run)
        if row.revision != revision or row.status not in ("received", "extracted"):
            return
        status, digest = row.status, row.digest

    if status == "received":
        try:
            fields, evidence = read_document(storage.read(digest))
        except Exception:
            provider_error(run, revision, "document_reader", "received")
            return
        extraction = {"provider": "local", "model": "label-reader", "prompt": "1"}
        if fields.get("amount") and not fields.get("ambiguous"):
            try:
                extraction = models.extract(fields, evidence, run)
            except Exception:
                provider_error(run, revision, "extractor", "received")
                return
        with transaction() as session:
            row = session.get(Invoice, run)
            if row.revision != revision or row.status != "received":
                return
            row.fields = {**fields, "manual": True}
            row.evidence = evidence
            row.models = {"extraction": extraction}
            row.status = "extracted"
            event(
                session,
                run,
                "extractor",
                "extracted",
                revision=revision,
                model=extraction,
                evidence=evidence,
            )

    with Session(engine) as session:
        row = session.get(Invoice, run)
        if row.revision != revision or row.status != "extracted":
            return
        checks = assess(session, row)
        outcome = route(row, checks)
    if outcome == "needs_fields":
        summary, model = "Review the missing or uncertain document fields.", None
    else:
        try:
            summary, model = models.explain(checks, run)
        except Exception:
            provider_error(run, revision, "review_summary", "extracted")
            return

    with transaction() as session:
        row = session.get(Invoice, run)
        if row.revision != revision or row.status != "extracted":
            return
        row.findings = checks
        row.summary = summary[:700]
        if model is not None:
            row.models = {**row.models, "risk": model}
        row.status = outcome
        event(
            session,
            run,
            "extractor",
            "intake_checked",
            revision=revision,
            status=row.status,
            checks=checks,
            policy=VERSION,
            model=model,
        )
