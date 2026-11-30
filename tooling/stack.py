"""Compose profile launcher, including SPIRE node enrollment and optional Infisical secrets."""

import argparse
import os
import subprocess
import time

from .bootstrap import ROOT, main as bootstrap


def vault():
    from .vault import STATE, fetch

    if STATE.exists():
        fetch()
        return
    import httpx

    url = os.environ.get("INFISICAL_URL", "http://localhost:8182") + "/api"
    auth = httpx.post(
        url + "/v1/auth/universal-auth/login",
        data={
            "clientId": os.environ["INFISICAL_CLIENT_ID"],
            "clientSecret": os.environ["INFISICAL_CLIENT_SECRET"],
        },
        timeout=10,
    )
    auth.raise_for_status()
    for name in ("OPENAI_API_KEY", "GROQ_API_KEY"):
        r = httpx.get(
            url + "/v3/secrets/raw/" + name,
            headers={"Authorization": "Bearer " + auth.json()["accessToken"]},
            params={
                "workspaceId": os.environ["INFISICAL_PROJECT_ID"],
                "environment": "dev",
                "secretPath": "/",
            },
            timeout=10,
        )
        r.raise_for_status()
        os.environ[name] = r.json()["secret"]["secretValue"]


def enroll(cmd):
    folder = ROOT / ".local/spire"
    folder.mkdir(parents=True, exist_ok=True)
    subprocess.run(cmd + ["up", "-d", "spire-server"], check=True)
    cli = cmd + ["exec", "-T", "spire-server", "/opt/spire/bin/spire-server"]
    socket = ["-socketPath", "/opt/spire/data/server/api.sock"]
    for _ in range(45):
        result = subprocess.run(
            cli + ["bundle", "show", *socket], capture_output=True, text=True
        )
        if result.returncode == 0:
            break
        time.sleep(1)
    else:
        raise RuntimeError("SPIRE server did not become ready")
    (folder / "bundle.pem").write_text(result.stdout)
    parent = "spiffe://custodian.local/node"
    # Previously enrolled agents keep their SVID on the agent data volume.
    token = (
        subprocess.check_output(
            cli + ["token", "generate", "-spiffeID", parent, "-ttl", "600", *socket],
            text=True,
        )
        .strip()
        .split()[-1]
    )
    (folder / "agent.conf").write_text(
        (ROOT / "infra/spire/agent.conf.in").read_text().replace("JOIN_TOKEN", token)
    )
    entries = subprocess.check_output(cli + ["entry", "show", *socket], text=True)
    for role, uid in (("poster", 10021), ("ledger", 10022)):
        sid = "spiffe://custodian.local/" + role
        if sid not in entries:
            subprocess.run(
                cli
                + [
                    "entry",
                    "create",
                    "-parentID",
                    parent,
                    "-spiffeID",
                    sid,
                    "-selector",
                    f"unix:uid:{uid}",
                    *socket,
                ],
                check=True,
            )


def main():
    p = argparse.ArgumentParser()
    for name in ("models", "governance", "observability", "vault", "check"):
        p.add_argument("--" + name, action="store_true")
    args = p.parse_args()
    os.chdir(ROOT)
    bootstrap()
    if args.vault:
        vault()
    cmd = ["docker", "compose", "-f", "compose.yaml"]
    for name in ("governance", "models", "observability"):
        if getattr(args, name):
            cmd += ["-f", f"compose.{name}.yaml", "--profile", name]
    if args.check:
        subprocess.run(cmd + ["config", "--quiet"], check=True)
        return
    if args.governance:
        enroll(cmd)
    subprocess.run(cmd + ["up", "-d", "--build"], check=True)


if __name__ == "__main__":
    main()
