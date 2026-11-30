"""Persistent business records. Every financial mutation locks the same control row."""

import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Integer,
    UniqueConstraint,
    create_engine,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.getenv("DATA_DIR", ROOT / ".local"))
DATA.mkdir(parents=True, exist_ok=True)
URL = os.getenv("DATABASE_URL", "sqlite:///" + (DATA / "custodian.db").as_posix())
engine = create_engine(
    URL,
    pool_pre_ping=True,
    **({"connect_args": {"timeout": 30}} if URL.startswith("sqlite") else {}),
)


def uid():
    return uuid4().hex


def now():
    return datetime.now(timezone.utc).isoformat()


class Base(DeclarativeBase):
    pass


class Control(Base):
    __tablename__ = "control"
    id: Mapped[int] = mapped_column(primary_key=True)
    frozen: Mapped[bool] = mapped_column(Boolean, default=False)


class Vendor(Base):
    __tablename__ = "vendors"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    beneficiary: Mapped[str]


class Order(Base):
    __tablename__ = "purchase_orders"
    id: Mapped[str] = mapped_column(primary_key=True)
    vendor: Mapped[str] = mapped_column(ForeignKey("vendors.id"))
    amount: Mapped[int]
    currency: Mapped[str]


class Receipt(Base):
    __tablename__ = "service_receipts"
    id: Mapped[str] = mapped_column(primary_key=True)
    po: Mapped[str] = mapped_column(ForeignKey("purchase_orders.id"), unique=True)
    accepted: Mapped[bool]


class Historical(Base):
    __tablename__ = "historical_payments"
    id: Mapped[str] = mapped_column(primary_key=True)
    vendor: Mapped[str]
    number: Mapped[str]


class Invoice(Base):
    __tablename__ = "invoices"
    id: Mapped[str] = mapped_column(primary_key=True, default=uid)
    created: Mapped[str] = mapped_column(default=now)
    owner: Mapped[str]
    name: Mapped[str]
    digest: Mapped[str]
    media: Mapped[str]
    revision: Mapped[int] = mapped_column(default=1)
    status: Mapped[str] = mapped_column(default="received")
    fields: Mapped[dict] = mapped_column(JSON, default=dict)
    findings: Mapped[list] = mapped_column(JSON, default=list)
    evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    models: Mapped[dict] = mapped_column(JSON, default=dict)
    summary: Mapped[str] = mapped_column(default="")
    approved_by: Mapped[str | None]
    approved_revision: Mapped[int | None]
    last_editor: Mapped[str | None]


class Posting(Base):
    __tablename__ = "ledger"
    __table_args__ = (UniqueConstraint("vendor", "number"),)
    id: Mapped[str] = mapped_column(
        primary_key=True, default=lambda: "PAY-" + uid()[:16].upper()
    )
    invoice: Mapped[str] = mapped_column(ForeignKey("invoices.id"), unique=True)
    vendor: Mapped[str]
    number: Mapped[str]
    po: Mapped[str] = mapped_column(unique=True)
    amount: Mapped[int]
    currency: Mapped[str]
    beneficiary: Mapped[str]
    revision: Mapped[int]
    created: Mapped[str] = mapped_column(default=now)


class Event(Base):
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run: Mapped[str] = mapped_column(index=True)
    at: Mapped[str] = mapped_column(default=now)
    actor: Mapped[str]
    action: Mapped[str]
    details: Mapped[dict] = mapped_column(JSON)
    archived: Mapped[bool] = mapped_column(default=False)


def event(s, run, actor, action, **details):
    s.add(Event(run=run, actor=actor, action=action, details=details))


@contextmanager
def transaction():
    with Session(engine, expire_on_commit=False) as s, s.begin():
        if engine.dialect.name == "sqlite":
            s.execute(text("BEGIN IMMEDIATE"))
        else:
            s.execute(select(Control).where(Control.id == 1).with_for_update())
        yield s


def init():
    Base.metadata.create_all(engine)
    with engine.begin() as c:
        c.execute(
            text(
                "INSERT INTO control (id, frozen) VALUES (1, false) ON CONFLICT (id) DO NOTHING"
            )
        )
