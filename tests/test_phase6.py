"""Phase 6 authorization and fail-closed governance regression tests."""

import os
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session
from starlette.requests import Request

from ap import auth, db, ledger
from ap.runtime import require, scope
from tests import test_phase5


def tearDownModule():
    db.engine.dispose()


class GovernanceTests(test_phase5.OrchestrationTests):
    def test_extractor_and_summary_cannot_post(self):
        invoice = self.upload(db.ROOT / "examples/demo/01-clean.pdf")
        for actor in ("extractor", "verifier", "review_summary", "reviewer", "unknown"):
            for tool in (ledger.submit, ledger.post):
                with scope(actor, invoice["id"]), self.assertRaises(PermissionError):
                    tool(invoice["id"], 1)
        with Session(db.engine) as session:
            denied = session.scalars(
                select(db.Event).where(db.Event.action == "tool_denied")
            ).all()
            self.assertEqual(len(denied), 10)
            self.assertTrue(all(e.details["tool"] == "post_payment" for e in denied))
        with scope("poster", invoice["id"]):
            require("post_payment")
            with self.assertRaises(PermissionError):
                require("read_document")

    def test_workload_mode_rejects_unscoped_post(self):
        with (
            patch.dict(os.environ, {"SPIFFE_ENDPOINT_SOCKET": "unix:///test/socket"}),
            self.assertRaises(PermissionError),
        ):
            ledger.submit("0" * 32, 1)

    def test_temporal_deny_and_outage_preserve_approval_for_retry(self):
        invoice = self.upload(db.ROOT / "examples/demo/01-clean.pdf")
        with patch.dict(os.environ, {"DOGWOOD_URL": "http://temporal.test"}):
            with patch(
                "ap.ledger.httpx.post",
                return_value=httpx.Response(
                    200,
                    json={"allowed": False},
                    request=httpx.Request("POST", "http://temporal.test"),
                ),
            ):
                queued = self.decision(invoice).raise_for_status().json()
                self.assertEqual(queued["status"], "queued")
                self.assertIsNone(queued["ledger"])
            with patch(
                "ap.ledger.httpx.post", side_effect=httpx.ConnectError("unavailable")
            ):
                self.assertEqual(ledger.post(invoice["id"], 1), "queued")
            with patch(
                "ap.ledger.httpx.post",
                return_value=httpx.Response(
                    200,
                    json={"allowed": True},
                    request=httpx.Request("POST", "http://temporal.test"),
                ),
            ) as call:
                self.assertEqual(ledger.post(invoice["id"], 1), "posted")
                self.assertEqual(call.call_args.kwargs["json"]["approvals"], [1])
        with Session(db.engine) as session:
            verdicts = session.scalars(
                select(db.Event).where(db.Event.action == "temporal_policy")
            ).all()
            self.assertEqual(
                [e.details["permitted"] for e in verdicts], [False, False, True]
            )

    def test_oidc_checks_signature_issuer_audience_expiry_and_single_role(self):
        key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        claims = {
            "sub": "keycloak-user-id",
            "iss": "http://identity.test/realm",
            "aud": "custodian",
            "exp": datetime.now(UTC) + timedelta(minutes=5),
            "realm_access": {"roles": ["default-roles", "clerk"]},
        }

        def identity(data, signing_key=key):
            token = jwt.encode(data, signing_key, algorithm="RS256")
            return auth.identity(
                Request(
                    {
                        "type": "http",
                        "method": "GET",
                        "headers": [(b"cookie", ("ap_session=" + token).encode())],
                    }
                )
            )

        with (
            patch.dict(os.environ, {"OIDC_ISSUER": claims["iss"]}),
            patch("ap.auth.jwks") as jwks,
        ):
            jwks.return_value.get_signing_key_from_jwt.return_value = SimpleNamespace(
                key=key.public_key()
            )
            self.assertEqual(identity(claims).role, "clerk")
            for changed in (
                {"aud": "wrong"},
                {"iss": "wrong"},
                {"exp": 1},
                {"realm_access": {"roles": ["clerk", "approver"]}},
                {"realm_access": {"roles": []}},
            ):
                with self.assertRaises(HTTPException) as error:
                    identity({**claims, **changed})
                self.assertEqual(error.exception.status_code, 401)
            missing = claims.copy()
            del missing["exp"]
            with self.assertRaises(HTTPException):
                identity(missing)
            with self.assertRaises(HTTPException):
                identity(
                    claims,
                    rsa.generate_private_key(public_exponent=65537, key_size=2048),
                )

    def test_identity_network_outage_returns_service_unavailable(self):
        with (
            patch.dict(
                os.environ,
                {
                    "OIDC_ISSUER": "http://identity.test",
                    "OIDC_INTERNAL": "http://identity.test",
                },
            ),
            patch("ap.auth.httpx.post", side_effect=httpx.ConnectError("offline")),
        ):
            with self.assertRaises(HTTPException) as error:
                auth.sign_in("clerk", "unused")
            self.assertEqual(error.exception.status_code, 503)
