import io
import json
import os
import unittest
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock, patch

from botocore.exceptions import ClientError

from ap import storage, telemetry


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.event = SimpleNamespace(
            id=4,
            run="a" * 32,
            at="2026-12-01",
            actor="poster",
            action="posted",
            details={"reference": "PAY-TEST"},
        )

    def saved(self, **changes):
        return dict(
            Body=io.BytesIO(storage.event_payload(self.event)),
            VersionId="v1",
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=datetime.now(UTC) + timedelta(days=7),
            **changes,
        )

    def test_archive_reads_back_locked_version(self):
        client = Mock()
        client.get_object.return_value = self.saved()
        with (
            patch.object(storage, "client", return_value=client),
            patch.dict(os.environ, {"S3_ENDPOINT": "test"}),
        ):
            self.assertTrue(storage.archive(self.event))
        args = client.put_object.call_args.kwargs
        self.assertEqual(args["IfNoneMatch"], "*")
        self.assertEqual(args["ObjectLockMode"], "COMPLIANCE")
        self.assertEqual(client.get_object.call_count, 1)

    def test_retry_verifies_existing_payload(self):
        client = Mock()
        client.put_object.side_effect = ClientError(
            {
                "Error": {"Code": "PreconditionFailed"},
                "ResponseMetadata": {"HTTPStatusCode": 412},
            },
            "PutObject",
        )
        client.get_object.return_value = self.saved()
        with (
            patch.object(storage, "client", return_value=client),
            patch.dict(os.environ, {"S3_ENDPOINT": "test"}),
        ):
            self.assertTrue(storage.archive(self.event))

    def test_rejects_corrupt_expired_or_unversioned_archive(self):
        for change in (
            {"Body": io.BytesIO(b"tampered")},
            {"VersionId": "null"},
            {"ObjectLockMode": "GOVERNANCE"},
            {"ObjectLockRetainUntilDate": datetime.now(UTC) - timedelta(seconds=1)},
        ):
            saved = self.saved()
            saved.update(change)
            with patch.object(storage, "client") as client:
                client.return_value.get_object.return_value = saved
                with self.assertRaises(RuntimeError):
                    storage.verify_archive(self.event)


class TraceTests(unittest.TestCase):
    def test_trace_failure_does_not_interrupt_financial_work(self):
        with (
            patch.dict(os.environ, {"LANGFUSE_PUBLIC_KEY": "test"}),
            patch.dict(
                "sys.modules",
                {
                    "langfuse": SimpleNamespace(
                        get_client=Mock(side_effect=RuntimeError("secret"))
                    )
                },
            ),
        ):
            telemetry.generation(
                "extraction",
                "a" * 32,
                "account-secret",
                {"model": "test", "prompt": "1"},
            )

    def test_trace_omits_payload_output_and_exception(self):
        client = MagicMock()
        with (
            patch.dict(os.environ, {"LANGFUSE_PUBLIC_KEY": "test"}),
            patch.dict(
                "sys.modules", {"langfuse": SimpleNamespace(get_client=lambda: client)}
            ),
        ):
            telemetry.generation(
                "risk",
                "a" * 32,
                "account-secret",
                {"model": "test", "prompt": "1"},
                "sensitive exception",
            )
        wire = str(client.mock_calls)
        self.assertNotIn("account-secret", wire)
        self.assertNotIn("sensitive exception", wire)
        self.assertIn("failed", wire)

    def test_dashboard_and_alerts_cover_operational_controls(self):
        import yaml

        from ap.db import ROOT

        dashboard = json.loads(
            next((ROOT / "infra/grafana/dashboards").glob("*.json")).read_text()
        )
        self.assertEqual(len(dashboard["panels"]), 7)
        rules = yaml.safe_load((ROOT / "infra/alerts.yaml").read_text())["groups"][0][
            "rules"
        ]
        self.assertTrue(
            {
                "PaymentsFrozen",
                "ModelProviderFailure",
                "AuditArchiveDelayed",
                "PayableAPIUnavailable",
            }
            <= {r["alert"] for r in rules}
        )
