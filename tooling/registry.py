"""Register immutable candidates and promote only a signed, complete certification."""

import argparse
import hashlib
import json
import os
from pathlib import Path

from .bootstrap import ROOT, load_env
from .corpus import load, score, verify_signature


def promote(report, agent, version):
    if (
        report.get("mode") != "hosted"
        or report.get("schema") != 7
        or report.get("passed") is not True
    ):
        raise ValueError("A passing hosted DeepEval certification is required")
    verify_signature(report)
    if report.get("deepeval") != {
        "enabled": True,
        "metric": "ExactMatchMetric",
        "passed": True,
    }:
        raise ValueError("Passing DeepEval exact checks are required")
    from ap.policy import RECONCILIATION_VERSION

    if report.get("policy") != RECONCILIATION_VERSION or not score(report)["passed"]:
        raise ValueError("Evaluation no longer matches the current corpus and policy")
    labels, _ = load()
    expected = report.get("prompts", {}).get(agent, {})
    if expected.get("version") != str(version):
        raise ValueError("Requested version differs from the evaluated candidate")
    provider = expected.get("provider")
    if provider not in (
        {"Gemini", "OpenAI"} if agent == "extraction" else {"Gemini", "Groq"}
    ):
        raise ValueError("Unexpected provider for this prompt")
    model = report.get("models_config", {}).get(agent) or report.get("configured_model")
    if not isinstance(model, str) or not model:
        raise ValueError("Certified model configuration is required")
    samples = {c["file"]: c for c in report["cases"]}
    for label in labels:
        if not label["legible"]:
            continue
        item = samples[label["file"]]
        for stage in ("extraction", "risk"):
            candidate = report["prompts"][stage]
            metadata = item.get("models", {}).get(stage, {})
            if (
                metadata.get("prompt") != candidate["version"]
                or metadata.get("provider") != candidate["provider"]
                or metadata.get("prompt_sha256") != candidate["sha256"]
            ):
                raise ValueError(
                    "Pinned candidates were not exercised across every legible invoice"
                )
        if not item.get("summary_present"):
            raise ValueError("Every legible case requires a reviewer summary")
    if (
        report["privacy"].get("provider_requests", 0)
        < sum(c["legible"] for c in labels) * 2
    ):
        raise ValueError("Incomplete outbound privacy evidence")
    import mlflow

    entry = mlflow.genai.load_prompt(
        f"prompts:/ap-{agent}/{int(version)}", cache_ttl_seconds=0
    )
    if hashlib.sha256(entry.template.encode()).hexdigest() != expected["sha256"]:
        raise ValueError("Registry template differs from the certified template")
    previous = mlflow.genai.load_prompt(
        f"prompts:/ap-{agent}@approved", allow_missing=True, cache_ttl_seconds=0
    )
    mlflow.set_experiment("Custodian-Phase7")
    # Log the reviewed evidence before moving the alias. Evaluation never mutates it.
    with mlflow.start_run(run_name=f"promote-{agent}-{version}"):
        mlflow.log_params(
            {
                "agent": agent,
                "candidate": str(version),
                "previous_approved": str(previous.version) if previous else "none",
                "evaluation_run_id": report["mlflow_run_id"],
            }
        )
        mlflow.log_dict(report, "certification/report.json")
        mlflow.genai.set_prompt_version_tag(
            f"ap-{agent}", str(version), "approved_provider", provider
        )
        mlflow.genai.set_prompt_version_tag(
            f"ap-{agent}", str(version), "approved_model", model
        )
        mlflow.genai.set_prompt_version_tag(
            f"ap-{agent}", str(version), "evaluation_run_id", report["mlflow_run_id"]
        )
        mlflow.genai.set_prompt_alias(f"ap-{agent}", "approved", int(version))
    return int(version)


def main():
    load_env()
    os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    import mlflow

    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("action", choices=["register", "promote"])
    parser.add_argument("agent", choices=["extraction", "risk"])
    parser.add_argument("--version", type=int)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--file", type=Path, help="Alternative candidate template")
    args = parser.parse_args()
    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    if args.action == "register":
        path = args.file or ROOT / "prompts" / (args.agent + ".txt")
        template = path.read_text(encoding="utf-8")
        entry = mlflow.genai.register_prompt(
            "ap-" + args.agent,
            template=template,
            commit_message="Phase 7 evaluation candidate",
            tags={"template_sha256": hashlib.sha256(template.encode()).hexdigest()},
        )
        print(
            f"Registered ap-{args.agent} candidate version {entry.version}; approved alias unchanged"
        )
    elif args.report and args.version:
        promote(json.loads(args.report.read_text()), args.agent, args.version)
        print(f"Approved ap-{args.agent} version {args.version}")
    else:
        parser.error("Promotion requires --version and --report")


if __name__ == "__main__":
    main()
