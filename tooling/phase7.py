"""Upgrade the existing Phase 6 sandbox with Phase 7 lifecycle services only."""

import argparse
import json
import os
import subprocess
import time

import httpx

from . import metadata, vault
from .bootstrap import ROOT
from .bootstrap import main as bootstrap
from .phase6 import compose as phase6_compose
from .stack import enroll


def compose(models=False):
    return phase6_compose(models) + [
        "-f",
        "compose.lifecycle.yaml",
        "--profile",
        "lifecycle",
    ]


def wait(url, attempts=120):
    with httpx.Client(timeout=4, trust_env=False) as client:
        for _ in range(attempts):
            try:
                if client.get(url).is_success:
                    return
            except httpx.HTTPError:
                pass
            time.sleep(2)
    raise RuntimeError("Service did not become ready: " + url)


def certify(cmd):
    import mlflow

    from .registry import promote

    mlflow.set_tracking_uri("http://127.0.0.1:5157")
    approved = {
        agent: mlflow.genai.load_prompt(
            f"prompts:/ap-{agent}@approved", allow_missing=True, cache_ttl_seconds=0
        )
        for agent in ("extraction", "risk")
    }
    model = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")
    if all(approved.values()) and all(
        entry.tags.get("approved_model") == model
        and entry.tags.get("approved_provider") == "Gemini"
        for entry in approved.values()
    ):
        return {agent: str(entry.version) for agent, entry in approved.items()}
    versions = {}
    for agent in approved:
        template = (ROOT / "prompts" / (agent + ".txt")).read_text()
        candidate = mlflow.genai.register_prompt(
            "ap-" + agent,
            template=template,
            commit_message="Initial Phase 7 certification candidate",
        )
        versions[agent] = str(candidate.version)
        os.environ["EVAL_" + agent.upper() + "_VERSION"] = str(candidate.version)
    print("Certifying baseline candidates on the 40 held-out invoices", flush=True)
    subprocess.run(
        cmd + ["run", "--rm", "--no-deps", "lifecycle-evaluator"], check=True
    )
    report = json.loads((ROOT / "evaluation/phase7-approved.json").read_text())
    for agent, version in versions.items():
        promote(report, agent, int(version))
    return versions


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument(
        "--models",
        action="store_true",
        help="Use vault-backed Gemini and certify initial prompt versions",
    )
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    bootstrap()
    os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
    os.environ.setdefault("MLFLOW_DISABLE_AGENT_HINT", "1")
    os.environ.update(
        API_PORT="8106",
        CONSOLE_PORT="3106",
        INFISICAL_PORT="8186",
        INFISICAL_URL="http://127.0.0.1:8186",
        CUSTODIAN_NETWORK="custodian-phase6_default",
    )
    cmd = compose(args.models)
    catalog = ["docker", "compose", "-f", str(metadata.prepare())]
    if args.check:
        subprocess.run(cmd + ["config", "--quiet"], check=True)
        subprocess.run(catalog + ["config", "--quiet"], check=True)
        return
    if not args.no_build:
        targets = ["api", "ledger", "console", "dogwood", "ocr", "minio"]
        if args.models:
            targets.append("lifecycle-evaluator")
        subprocess.run(cmd + ["build", *targets], check=True)
    subprocess.run(
        cmd
        + [
            "up",
            "-d",
            "--no-build",
            "postgres",
            "migrate",
            "mlflow",
            "keycloak",
            "infisical",
        ],
        check=True,
    )
    enroll(cmd)
    wait("http://127.0.0.1:5157/health")
    versions = {}
    if args.models:
        wait(os.environ["INFISICAL_URL"] + "/api/status")
        vault.setup()
        vault.fetch()
        subprocess.run(
            cmd
            + [
                "up",
                "-d",
                "--no-build",
                "ocr",
                "litellm",
                "presidio-analyzer",
                "presidio-anonymizer",
            ],
            check=True,
        )
        versions = certify(cmd)
    subprocess.run(cmd + ["up", "-d", "--no-build"], check=True)
    subprocess.run(catalog + ["up", "-d"], check=True)
    wait("http://127.0.0.1:18585/api/v1/system/version")
    metadata.publish()
    (ROOT / ".local/phase7-release.json").write_text(
        json.dumps({"approved_prompts": versions}, indent=2)
    )
    print(
        "Phase 7 ready: console http://localhost:3106; MLflow http://localhost:5157; catalog http://localhost:18585"
    )


if __name__ == "__main__":
    main()
