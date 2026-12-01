"""Phase 7 reference quality and prompt-promotion regression checks."""

import copy
import hashlib
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ap import db, fixtures, models
from ap.policy import RECONCILIATION_VERSION
from tests import sandbox
from tooling.corpus import load, reusable_cases, score, sign
from tooling.registry import promote


def tearDownModule():
    db.engine.dispose()


class QualityTests(TestCase):
    def setUp(self):
        self.assertEqual(
            Path(db.engine.url.database).resolve(),
            (Path(sandbox.name) / "test.db").resolve(),
        )
        db.Base.metadata.drop_all(db.engine)
        db.init()
        self.enterContext(patch.dict("os.environ", {"GX_VALIDATE_SEED": "1"}))

    def counts(self):
        with Session(db.engine) as session:
            return tuple(
                session.scalar(select(func.count()).select_from(table))
                for table in (db.Vendor, db.Order, db.Receipt, db.Event)
            )

    def test_valid_batch_is_audited_without_private_values(self):
        fixtures.seed([fixtures.case(0)])
        self.assertEqual(self.counts(), (3, 1, 1, 1))
        with Session(db.engine) as session:
            event = session.scalar(select(db.Event))
            self.assertEqual(event.action, "reference_batch_validated")
            self.assertEqual(event.details["checks_passed"], 24)
            self.assertNotIn(fixtures.VENDORS[0][2], str(event.details))

    def test_invalid_vendor_batch_writes_nothing(self):
        vendors = copy.deepcopy(fixtures.VENDORS)
        vendors[0] = ("V-101", "Synthetic supplier", "bad-beneficiary")
        with self.assertRaisesRegex(ValueError, "Great Expectations"):
            fixtures.seed([fixtures.case(0)], vendors)
        self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_invalid_order_and_foreign_key_batches_write_nothing(self):
        for override in (
            {"amount": -1},
            {"amount": 1.5},
            {"vendor": "V-999"},
            {"account": "990011220022"},
            {"po": None},
        ):
            with self.subTest(override=override), self.assertRaises(ValueError):
                fixtures.seed([{**fixtures.case(0), **override}])
            self.assertEqual(self.counts(), (0, 0, 0, 0))

    def test_duplicate_batch_cannot_partially_modify_existing_records(self):
        fixtures.seed([fixtures.case(0)])
        before = self.counts()
        row = fixtures.case(1)
        with self.assertRaises(ValueError):
            fixtures.seed([row, row])
        self.assertEqual(self.counts(), before)


class PromotionTests(TestCase):
    def setUp(self):
        self.enterContext(
            patch.dict(
                "os.environ",
                {"EVALUATION_SIGNING_KEY": "test-certification-signing-key-000000"},
            )
        )
        labels, digest = load()
        self.hash = hashlib.sha256(b"baseline").hexdigest()
        prompts = {
            agent: {"version": "1", "provider": "Gemini", "sha256": self.hash}
            for agent in ("extraction", "risk")
        }
        self.report = {
            "schema": 7,
            "mode": "hosted",
            "passed": True,
            "corpus_sha256": digest,
            "policy": RECONCILIATION_VERSION,
            "prompts": prompts,
            "mlflow_run_id": "a" * 32,
            "configured_model": "gemini-3.1-flash-lite",
            "deepeval": {"enabled": True, "metric": "ExactMatchMetric", "passed": True},
            "privacy": {"leaks": 0, "provider_requests": 72},
            "cases": [
                {
                    "file": label["file"],
                    "actual": label["route"],
                    "risk": label["risk"],
                    "reasons": [label["reason"]],
                    "fields": label["fields"],
                    "ledger": None,
                    "summary_present": label["legible"],
                    "models": {
                        a: {
                            "prompt": "1",
                            "provider": "Gemini",
                            "prompt_sha256": self.hash,
                        }
                        for a in prompts
                    }
                    if label["legible"]
                    else {},
                }
                for label in labels
            ],
        }
        sign(self.report)

    def test_current_labels_retain_independent_approval(self):
        result = score(self.report)
        self.assertTrue(result["passed"])
        self.assertEqual(result["correct_route"], 40)
        self.assertEqual(result["automatic_postings"], 0)

    def test_resume_retries_only_infrastructure_and_retains_wrong_answers(self):
        report = copy.deepcopy(self.report)
        report["cases"][0]["actual"] = "provider_error"
        report["cases"][1]["models"]["extraction"]["mismatches"] = ["amount"]
        sign(report)
        retained = reusable_cases(
            report,
            report["prompts"],
            RECONCILIATION_VERSION,
            {a: report["configured_model"] for a in report["prompts"]},
        )
        self.assertNotIn(report["cases"][0]["file"], retained)
        self.assertIn(report["cases"][1]["file"], retained)
        self.assertEqual(len(retained), 39)

    def test_resume_rejects_a_changed_model_or_unsigned_report(self):
        with self.assertRaises(ValueError):
            reusable_cases(
                self.report,
                self.report["prompts"],
                RECONCILIATION_VERSION,
                {a: "changed-model" for a in self.report["prompts"]},
            )

    def test_edited_or_unsigned_report_cannot_promote(self):
        self.report["cases"][0]["fields"]["amount"] = 1
        with self.assertRaisesRegex(ValueError, "edited"):
            promote(self.report, "extraction", 1)

    def test_recomputed_scores_reject_forged_pass_missing_cases_or_privacy_leak(self):
        for kind in ("incomplete", "wrong-total", "privacy", "policy"):
            report = copy.deepcopy(self.report)
            if kind == "incomplete":
                report["cases"].pop()
            elif kind == "wrong-total":
                for item in report["cases"]:
                    item["fields"]["amount"] = 1
            elif kind == "privacy":
                report["privacy"]["leaks"] = 1
            else:
                report["policy"] = "obsolete"
            sign(report)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                promote(report, "extraction", 1)

    def test_candidate_must_match_the_pinned_version_and_hash(self):
        with self.assertRaisesRegex(ValueError, "differs"):
            promote(self.report, "extraction", 2)
        self.report["cases"][0]["models"]["extraction"]["prompt_sha256"] = "wrong"
        sign(self.report)
        with self.assertRaisesRegex(ValueError, "Pinned"):
            promote(self.report, "extraction", 1)

    def test_bad_summary_or_no_capture_cannot_promote(self):
        for kind in ("summary", "capture"):
            report = copy.deepcopy(self.report)
            if kind == "summary":
                report["cases"][0]["summary_present"] = False
            else:
                report["privacy"]["provider_requests"] = 0
            sign(report)
            with self.subTest(kind=kind), self.assertRaises(ValueError):
                promote(report, "risk", 1)

    def test_gemini_candidate_promotes_after_verified_report(self):
        alias = {"approved": 4}
        fake = SimpleNamespace(
            genai=SimpleNamespace(
                load_prompt=lambda *args, **kwargs: SimpleNamespace(
                    template="baseline", version=4
                ),
                set_prompt_version_tag=lambda *args: None,
                set_prompt_alias=lambda name, label, version: alias.update(
                    {label: version}
                ),
            ),
            set_experiment=lambda *a: None,
            start_run=lambda **k: nullcontext(),
            log_params=lambda *a: None,
            log_dict=lambda *a: None,
        )
        with patch.dict("sys.modules", {"mlflow": fake}):
            self.assertEqual(promote(self.report, "extraction", 1), 1)
        self.assertEqual(alias["approved"], 1)

    def test_registry_template_mismatch_keeps_previous_alias(self):
        alias = {"approved": 4}
        fake = SimpleNamespace(
            genai=SimpleNamespace(
                load_prompt=lambda *args, **kwargs: SimpleNamespace(
                    template="changed", version=1
                ),
                set_prompt_alias=lambda name, label, version: alias.update(
                    {label: version}
                ),
            )
        )
        with patch.dict("sys.modules", {"mlflow": fake}), self.assertRaises(ValueError):
            promote(self.report, "extraction", 1)
        self.assertEqual(alias["approved"], 4)

    def test_runtime_rejects_uncertified_model_configuration(self):
        entry = SimpleNamespace(
            template="baseline",
            version=1,
            tags={"approved_model": "different-model", "approved_provider": "Gemini"},
        )
        fake = SimpleNamespace(
            set_tracking_uri=lambda *a: None,
            genai=SimpleNamespace(load_prompt=lambda *a, **k: entry),
        )
        with (
            patch.dict(
                "os.environ",
                {
                    "MLFLOW_TRACKING_URI": "http://registry",
                    "HOSTED_MODEL_PROVIDER": "gemini",
                },
            ),
            patch.dict("sys.modules", {"mlflow": fake}),
            self.assertRaisesRegex(ValueError, "certified"),
        ):
            models.prompt("extraction")
