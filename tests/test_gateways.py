import json
import os
import unittest
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import patch

import httpx
from ap import models
from ap.documents import parse
from tooling.registry import promote


class GatewayTests(unittest.TestCase):
    def test_gemini_uses_both_gateway_aliases(self):
        aliases = []

        def transport(url, **kwargs):
            payload = kwargs["json"]
            aliases.append(payload["model"])
            body = {
                "model": "gemini-3.1-flash-lite",
                "choices": [{"message": {"content": "{}"}}],
            }
            return httpx.Response(200, json=body, request=httpx.Request("POST", url))

        with (
            patch.dict(
                os.environ,
                {
                    "HOSTED_MODEL_PROVIDER": "gemini",
                    "LITELLM_URL": "http://gateway/v1",
                    "LITELLM_KEY": "test",
                },
            ),
            patch("httpx.post", side_effect=transport),
        ):
            for role in ("extraction", "risk"):
                _, meta = models.call(role, "{}", "a" * 32)
                self.assertEqual(meta["provider"], "Gemini")
                self.assertEqual(meta["model"], "gemini-3.1-flash-lite")
        self.assertEqual(aliases, ["ap-extract", "ap-risk"])

    def test_hosted_requests_are_grounded_and_masked(self):
        pages = [
            "Vendor ID: V-101\nInvoice no: INV-1000\nInvoice date: 2026-04-15\nPurchase order: PO-1000\nCurrency: INR\nLine amount: 18400.00\nTotal due: 18400.00\nAccount number: 990011220011\nContact: someone@example.test"
        ]
        f, e = parse(pages)
        e["number"][0]["note"] = "internal-only@example.test"
        e["amount"].append({"page": 1, "text": "990,011,220,011"})
        calls = []
        traces = []

        @contextmanager
        def observation(**metadata):
            traces.append(metadata)
            yield SimpleNamespace(update=lambda **values: traces.append(values))

        def transport(url, **kw):
            calls.append((url, kw["json"]))
            if url.endswith("/analyze"):
                value = []
            elif url.endswith("/anonymize"):
                value = {"text": kw["json"]["text"]}
            else:
                content = "All reference checks passed."
                if kw["json"]["model"] == "ap-extract":
                    content = json.dumps(
                        {
                            k: v
                            for k, v in f.items()
                            if k not in ("account", "ambiguous")
                        }
                    )
                value = {
                    "model": kw["json"]["model"],
                    "choices": [{"message": {"content": content}}],
                }
            return httpx.Response(200, json=value, request=httpx.Request("POST", url))

        with (
            patch.dict(
                os.environ,
                {
                    "LITELLM_URL": "http://gateway/v1",
                    "LITELLM_KEY": "test",
                    "PRESIDIO_ANALYZER": "http://pii",
                    "PRESIDIO_ANONYMIZER": "http://mask",
                    "LANGFUSE_PUBLIC_KEY": "trace-test",
                },
            ),
            patch("httpx.post", side_effect=transport),
            patch.dict(
                "sys.modules",
                {
                    "langfuse": SimpleNamespace(
                        get_client=lambda: SimpleNamespace(
                            start_as_current_observation=observation
                        )
                    )
                },
            ),
        ):
            self.assertEqual(models.extract(f, e, "a" * 32)["provider"], "OpenAI")
            self.assertEqual(
                models.explain(
                    [{"code": "AMOUNT", "passed": True, "level": "hold"}], "a" * 32
                )[1]["provider"],
                "Groq",
            )
        self.assertEqual(len(calls), 4)
        self.assertNotIn("990011220011", str(calls))
        self.assertNotIn("990,011,220,011", str(calls))
        self.assertNotIn("someone@", str(calls))
        self.assertNotIn("internal-only@", str(calls))
        self.assertEqual(len(traces), 4)
        self.assertNotIn("990011220011", str(traces))
        self.assertNotIn("V-101", str(traces))
        self.assertFalse(f["ambiguous"])

    def test_model_disagreement_blocks_automatic_routing(self):
        f, e = parse(["Total due: 18400"])
        with (
            patch.dict(os.environ, {"LITELLM_URL": "http://gateway"}),
            patch.object(models, "call", return_value=('{"amount":1}', {})),
        ):
            meta = models.extract(f, e, "a" * 32)
        self.assertTrue(f["ambiguous"])
        self.assertIn("amount", meta["mismatches"])
        self.assertEqual(f["amount"], 1840000)

    def test_malformed_model_response_is_flagged_without_overwriting_evidence(self):
        fields, evidence = parse(["Total due: 18400"])
        with (
            patch.dict(os.environ, {"LITELLM_URL": "http://gateway"}),
            patch.object(models, "call", return_value=("[1840000]", {})),
        ):
            metadata = models.extract(fields, evidence, "a" * 32)
        self.assertTrue(fields["ambiguous"])
        self.assertIn("amount", metadata["mismatches"])
        self.assertEqual(fields["amount"], 1840000)

    def test_failed_candidate_preserves_approved_alias(self):
        with self.assertRaises(ValueError):
            promote(
                {"mode": "hosted", "passed": False, "deepeval": True}, "extraction", 2
            )
