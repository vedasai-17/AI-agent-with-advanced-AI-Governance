import sqlite3
import threading
from contextlib import closing, contextmanager
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt
from sqlalchemy import text
from sqlalchemy.orm import Session

from . import documents, models, storage
from .db import DATA, URL, Invoice, engine, event, transaction
from .ledger import submit
from .runtime import node, require
from .policy import VERSION, assess, risk_band, route, routing_reasons


def orchestrated():
    import os

    return os.getenv("INVOICE_MODE") == "orchestration"


class State(TypedDict, total=False):
    run: str
    revision: int
    status: str


def current(s, state):
    inv = s.get(Invoice, state["run"])
    return inv if inv and inv.revision == state["revision"] else None


def extract(state):
    with Session(engine) as s:
        inv = current(s, state)
        if not inv or inv.status != "received":
            return {"status": inv.status if inv else "stale"}
        digest, run = inv.digest, inv.id
    try:
        if orchestrated():
            from .intake import read_document

            fields, evidence = read_document(storage.read(digest))
        else:
            pages = documents.pages_for(storage.read(digest))
            fields, evidence = documents.parse(pages)
    except Exception as exc:
        if orchestrated():
            return provider_error(state, "document_reader", exc)
        fields, evidence = {"ambiguous": True}, {}
    try:
        if orchestrated() and (not fields.get("amount") or fields.get("ambiguous")):
            meta = {"provider": "local", "model": "label-reader", "prompt": "1"}
        else:
            meta = models.extract(fields, evidence, run)
    except Exception as exc:
        return provider_error(state, "extraction", exc)
    with transaction() as s:
        inv = current(s, state)
        if not inv or inv.status != "received":
            return {"status": "stale"}
        inv.fields, inv.evidence, inv.models = fields, evidence, {"extraction": meta}
        inv.status = "extracted"
        event(
            s,
            run,
            "extractor",
            "extracted",
            revision=inv.revision,
            model=meta,
            evidence=evidence,
        )
    return {"status": "extracted"}


def provider_error(state, agent, error=None):
    with transaction() as s:
        inv = current(s, state)
        if inv and inv.status in ("received", "extracted", "verified"):
            inv.status = "provider_error"
            event(s, inv.id, agent, "provider_unavailable", revision=inv.revision,
                  failure_type=type(error).__name__ if error else "Unavailable")
    return {"status": "provider_error"}


def verify(state):
    require("verify_invoice")
    with transaction() as s:
        inv = current(s, state)
        if not inv or inv.status != "extracted":
            return {"status": inv.status if inv else "stale"}
        if orchestrated():
            from .intake import record_reconciliation

            record_reconciliation(s, inv, "verifier")
            return {"status": "verified"}
        inv.findings = assess(s, inv)
        inv.status = "verified"
        event(
            s, inv.id, "verifier", "matched", revision=inv.revision, checks=inv.findings
        )
    return {"status": "verified"}


def risk(state):
    if orchestrated():
        from .intake import summarize_reconciliation

        with Session(engine) as s:
            inv = current(s, state)
            if not inv or inv.status not in ("review", "held", "needs_fields"):
                return {"status": inv.status if inv else "stale"}
            outcome, checks = inv.status, inv.findings
        summarize_reconciliation(state["run"], state["revision"], outcome, checks)
        with Session(engine) as s:
            inv = current(s, state)
            return {"status": inv.status if inv else "stale"}
    with Session(engine) as s:
        inv = current(s, state)
        if not inv or inv.status != "verified":
            return {"status": inv.status if inv else "stale"}
        findings = inv.findings
    try:
        summary, meta = models.explain(findings, state["run"])
    except Exception:
        return provider_error(state, "risk")
    with transaction() as s:
        inv = current(s, state)
        if not inv or inv.status != "verified":
            return {"status": "stale"}
        inv.summary = summary[:700]
        inv.models = {**inv.models, "risk": meta}
        inv.status = route(inv, inv.findings)
        event(
            s,
            inv.id,
            "router",
            "routed",
            outcome=inv.status,
            revision=inv.revision,
            policy=VERSION,
            model=meta,
            risk_band=risk_band(inv, inv.findings),
            reasons=routing_reasons(inv),
        )
        return {"status": inv.status}


def review(state):
    decision = interrupt(
        {
            "invoice": state["run"],
            "revision": state["revision"],
            "action": "independent_review",
        }
    )
    with Session(engine) as s:
        inv = current(s, state)
        if orchestrated() and decision.get("revision") != state["revision"]:
            raise ValueError("Review resume requires the current revision")
        return {"status": inv.status if inv else "stale"}


def posting(state):
    return {"status": submit(state["run"], state["revision"])}


def graph(saver):
    builder = StateGraph(State)
    for name, fn in (
        ("extract", extract),
        ("verify", verify),
        ("risk", risk),
        ("review", review),
        ("post", posting),
    ):
        actor = {
            "extract": "extractor",
            "verify": "verifier",
            "risk": "review_summary",
            "review": "reviewer",
            "post": "poster",
        }[name]
        builder.add_node(name, node(actor, fn))

    def next_node(state):
        return {
            "extracted": "verify",
            "verified": "risk",
            "review": "review",
            "ready": "post",
            "queued": "post",
        }.get(state["status"], END)

    builder.add_edge(START, "extract")
    for name in ("extract", "verify", "risk", "review"):
        builder.add_conditional_edges(name, next_node)
    builder.add_edge("post", END)
    return builder.compile(checkpointer=saver)


@contextmanager
def workflow():
    if URL.startswith("postgresql"):
        from langgraph.checkpoint.postgres import PostgresSaver

        with PostgresSaver.from_conn_string(
            URL.replace("postgresql+psycopg:", "postgresql:")
        ) as saver:
            yield graph(saver)
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver

        # SQLite is the local fallback. Serialize its saver lifetimes because
        # schema initialization takes a write lock on each new connection.
        with (
            _sqlite_lock,
            closing(
                sqlite3.connect(
                    DATA / "checkpoints.db", check_same_thread=False, timeout=30
                )
            ) as conn,
        ):
            saver = SqliteSaver(conn)
            saver.setup()
            conn.commit()
            yield graph(saver)


_locks = [threading.RLock() for _ in range(64)]
_sqlite_lock = threading.RLock()


def init_checkpoints():
    if engine.dialect.name != "postgresql":
        return
    from langgraph.checkpoint.postgres import PostgresSaver

    # Concurrent index creation waits for open transactions, including the
    # transaction used to acquire an invoice's advisory lock.
    with (
        run_lock("0"),
        PostgresSaver.from_conn_string(
            URL.replace("postgresql+psycopg:", "postgresql:")
        ) as saver,
    ):
        saver.setup()


@contextmanager
def run_lock(run):
    key = int(run[:14], 16)
    with _locks[key % len(_locks)]:
        if engine.dialect.name == "postgresql":
            with engine.connect() as connection:
                c = connection.execution_options(isolation_level="AUTOCOMMIT")
                c.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
                try:
                    yield
                finally:
                    c.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
        else:
            yield


def drive(run, revision):
    cfg = {"configurable": {"thread_id": f"{run}:{revision}"}}
    with run_lock(run), workflow() as app:
        snapshot = app.get_state(cfg)
        with Session(engine) as s:
            inv = s.get(Invoice, run)
            if inv.revision != revision:
                return
            status = inv.status
        if snapshot.interrupts:
            if status == "review":
                return
            value = Command(resume={"revision": revision})
        elif snapshot.next:
            value = None
        elif status in (
            "received",
            "extracted",
            "verified",
            "review",
            "ready",
            "queued",
        ):
            value = {"run": run, "revision": revision}
        else:
            return
        app.invoke(value, config=cfg)


def progress(run, revision):
    with workflow() as app:
        snapshot = app.get_state({"configurable": {"thread_id": f"{run}:{revision}"}})
        return {
            "thread_id": f"{run}:{revision}",
            "next_steps": list(snapshot.next),
            "awaiting_approval": bool(snapshot.interrupts),
            "checkpointed": bool(snapshot.values),
        }
