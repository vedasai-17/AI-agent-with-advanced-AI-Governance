"""Start Phase 8 alongside the existing lifecycle and governance volumes."""

import argparse
import os
import subprocess

from .bootstrap import ROOT, load_env
from .phase7 import compose as lifecycle_compose
from .phase7 import wait


def compose():
    return lifecycle_compose(True) + [
        "-f",
        "compose.operations.yaml",
        "--profile",
        "observability",
    ]


def configure():
    load_env()
    os.chdir(ROOT)
    os.environ.update(API_PORT="8106", CONSOLE_PORT="3106", INFISICAL_PORT="8186")


def main():
    parser = argparse.ArgumentParser(__doc__)
    parser.add_argument("--check", action="store_true")
    parser.add_argument("--no-build", action="store_true")
    args = parser.parse_args()
    configure()
    cmd = compose()
    if args.check:
        subprocess.run(cmd + ["config", "--quiet"], check=True)
        return
    # Complete Phase 7 bootstrap first for a fresh installation; never reset existing data.
    from .vault import fetch

    os.environ["INFISICAL_URL"] = "http://127.0.0.1:8186"
    subprocess.run(cmd + ["up", "-d", "--no-build", "infisical"], check=True)
    wait(os.environ["INFISICAL_URL"] + "/api/status")
    fetch()
    if not args.no_build:
        subprocess.run(cmd + ["build", "api", "ledger"], check=True)
    # API startup ensures the trace bucket exists before invoice processing.
    subprocess.run(
        cmd
        + [
            "up",
            "-d",
            "--no-build",
            "api",
            "ledger",
            "prometheus",
            "grafana",
            "langfuse",
            "langfuse-worker",
            "console",
        ],
        check=True,
    )
    wait("http://127.0.0.1:8106/health")
    wait("http://127.0.0.1:3181/api/public/health")
    print("Phase 8: console :3106; Grafana :3180; Prometheus :9190; Langfuse :3181")


if __name__ == "__main__":
    main()
