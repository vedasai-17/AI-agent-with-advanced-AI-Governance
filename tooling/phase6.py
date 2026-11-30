"""Launch only the Phase 6 governance and durable workflow stack."""

import argparse
import os
import subprocess
import time

import httpx

from . import vault
from .bootstrap import ROOT
from .bootstrap import main as bootstrap
from .stack import enroll


def compose(models=False):
    cmd = ["docker", "compose", "-p", "custodian-phase6", "-f", "compose.yaml"]
    if models:
        cmd += [
            "-f",
            "compose.models.yaml",
            "-f",
            "compose.gemini.yaml",
            "--profile",
            "models",
        ]
    return cmd + [
        "-f",
        "compose.governance.yaml",
        "-f",
        "compose.orchestration.yaml",
        "--profile",
        "governance",
        "--profile",
        "orchestration",
    ]


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument(
        "--models", action="store_true", help="Use Gemini, fetched from Infisical"
    )
    parser.add_argument("--no-build", action="store_true")
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    os.chdir(ROOT)
    bootstrap()
    for key, value in {
        "API_PORT": "8106",
        "CONSOLE_PORT": "3106",
        "INFISICAL_PORT": "8186",
    }.items():
        os.environ.setdefault(key, value)
    os.environ["INFISICAL_URL"] = "http://127.0.0.1:" + os.environ["INFISICAL_PORT"]
    cmd = compose(args.models)
    if args.check:
        subprocess.run(cmd + ["config", "--quiet"], check=True)
        return
    if not args.no_build:
        subprocess.run(
            cmd + ["build", "api", "console", "dogwood", "ocr", "minio"], check=True
        )
    subprocess.run(
        cmd
        + ["up", "-d", "--no-build", "postgres", "migrate", "keycloak", "infisical"],
        check=True,
    )
    enroll(cmd)
    with httpx.Client(timeout=3, trust_env=False) as client:
        for _ in range(60):
            try:
                if client.get(os.environ["INFISICAL_URL"] + "/api/status").is_success:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(1)
        else:
            raise RuntimeError("Infisical did not become ready")
    # Provision secrets only when the provider key is available. Local extraction
    # remains usable without an external model account.
    if args.models or os.getenv("GEMINI_API_KEY"):
        vault.setup()
    if args.models:
        vault.fetch()
    subprocess.run(cmd + ["up", "-d", "--no-build"], check=True)
    print("Phase 6 console: http://localhost:" + os.environ["CONSOLE_PORT"])


if __name__ == "__main__":
    main()
