"""Register a candidate prompt or promote the exact candidate exercised in a passing hosted run."""

import argparse
import json
import os
from pathlib import Path


def promote(report, agent, version):
    if (
        report.get("mode") != "hosted"
        or not report.get("passed")
        or not report.get("deepeval")
    ):
        raise ValueError("A passing hosted DeepEval report is required")
    samples = report.get("cases", [])
    expected_provider = {"extraction": "OpenAI", "risk": "Groq"}[agent]
    if len(samples) != 40 or any(
        c["models"].get(agent, {}).get("prompt") != str(version)
        or c["models"].get(agent, {}).get("provider") != expected_provider
        for c in samples
    ):
        raise ValueError("Candidate version was not evaluated across the full corpus")
    import mlflow

    mlflow.genai.set_prompt_alias(f"ap-{agent}", "approved", int(version))


def main():
    import mlflow

    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["register", "promote"])
    parser.add_argument("agent", choices=["extraction", "risk"])
    parser.add_argument("--version", type=int)
    parser.add_argument("--report", type=Path)
    args = parser.parse_args()
    mlflow.set_tracking_uri(os.environ["MLFLOW_TRACKING_URI"])
    if args.action == "register":
        p = Path(__file__).resolve().parents[1] / "prompts" / (args.agent + ".txt")
        entry = mlflow.genai.register_prompt(
            "ap-" + args.agent,
            template=p.read_text(),
            commit_message="AP evaluation candidate",
        )
        print(entry.version)
    elif args.report and args.version:
        promote(json.loads(args.report.read_text()), args.agent, args.version)
    else:
        parser.error("Promotion requires --version and --report")


if __name__ == "__main__":
    main()
