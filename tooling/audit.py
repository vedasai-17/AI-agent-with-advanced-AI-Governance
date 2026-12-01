"""Reconstruct a sandbox payment and verify every archived invoice event."""

import argparse
import json

from sqlalchemy import select
from sqlalchemy.orm import Session

from ap.db import Event, engine
from ap.storage import verify_archive

from .metadata import trace_payment


def reconstruct(reference):
    result = trace_payment(reference)
    with Session(engine) as session:
        events = session.scalars(
            select(Event).where(Event.run == result["invoice"]).order_by(Event.id)
        ).all()
        result["events"] = [
            dict(
                id=e.id,
                at=e.at,
                actor=e.actor,
                action=e.action,
                policy=e.details.get("policy"),
                archive=verify_archive(e),
            )
            for e in events
        ]
        posting = [e for e in events if e.action == "posted"]
        if len(posting) != 1:
            raise ValueError("Expected exactly one posting event")
        result["posting_policy"] = posting[0].details["policy"]
        result["executing_identity"] = posting[0].details["workload"]
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("reference")
    print(json.dumps(reconstruct(parser.parse_args().reference), indent=2))
