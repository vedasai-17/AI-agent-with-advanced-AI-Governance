"""Internal Dogwood reference interpreter service for the sandbox."""

import json
import re
import subprocess
import tempfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def authorize(invoice, revision, approvals):
    if (
        not re.fullmatch(r"[a-f0-9]{32}", invoice)
        or type(revision) is not int
        or revision < 1
    ):
        return False
    if not isinstance(approvals, list) or len(approvals) > 1000:
        return False
    trace = []
    for position, approved in enumerate(approvals + [revision]):
        if type(approved) is not int or approved < 1:
            return False
        action = "Post" if position == len(approvals) else "Approve"
        data = f'{{ invoice: "{invoice}", revision: {approved} }}'
        principal, resource = 'AP::User::"worker"', 'AP::Ledger::"sandbox"'
        trace.append(
            f"@{position} scope(principal: {principal}, resource: {resource}) "
            f'request_context(input: {data}) AP::Action::"{action}"::request(input: {data}, '
            f'callerPrincipal: {principal}, callerResource: {resource}, requestId: "{position}")'
        )
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "trace.log"
        path.write_text("\n".join(trace) + "\n")
        result = subprocess.run(
            [
                "dogwood",
                "replay",
                str(ROOT / "policy/after-edit.dw"),
                "--policy-schema",
                str(ROOT / "policy/history.cedarschema"),
                "--trace",
                str(path),
            ],
            capture_output=True,
            text=True,
            timeout=5,
            check=True,
        )
    verdicts = re.findall(r"\b(ALLOW|DENY)\b", result.stdout)
    return bool(verdicts and verdicts[-1] == "ALLOW")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        status, allowed = 200, False
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 32768 or self.path != "/authorize":
                raise ValueError("Invalid request")
            data = json.loads(self.rfile.read(size))
            allowed = authorize(data["invoice"], data["revision"], data["approvals"])
        except (ValueError, KeyError, TypeError):
            status = 422
        except (OSError, subprocess.SubprocessError):
            status = 503
        payload = json.dumps({"allowed": allowed}).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8000), Handler).serve_forever()
