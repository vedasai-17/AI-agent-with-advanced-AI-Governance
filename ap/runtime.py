"""Tool permissions for fixed workflow nodes."""

import os
from contextlib import contextmanager
from contextvars import ContextVar

from .db import event, transaction

TOOLS = {
    "extractor": {"read_document", "extract_fields"},
    "verifier": {"verify_invoice"},
    "review_summary": {"explain_checks"},
    "reviewer": set(),
    "poster": {"post_payment"},
}
_current = ContextVar("workflow_actor", default=None)


@contextmanager
def scope(actor, run):
    token = _current.set((actor, run))
    try:
        yield
    finally:
        _current.reset(token)


def require(tool):
    caller = _current.get()
    if caller is None:
        if tool != "post_payment" or not os.getenv("SPIFFE_ENDPOINT_SOCKET"):
            return
        caller = ("unscoped", "system")
    actor, run = caller
    if tool not in TOOLS.get(actor, set()):
        with transaction() as session:
            event(session, run, actor, "tool_denied", tool=tool)
        raise PermissionError("Workflow actor cannot use this tool")


def node(actor, function):
    def execute(state):
        with scope(actor, state["run"]):
            return function(state)

    return execute
