"""Bootstrap a local Infisical workspace and a read-only gateway identity.

Credentials are saved only in the ignored .local directory. Never print responses
from the secrets API: they contain credentials and secret values.
"""

import json
import os
import secrets

import httpx

from .bootstrap import ROOT, load_env

STATE = ROOT / ".local/infisical.json"


def request(client, method, path, **kwargs):
    response = client.request(method, path, **kwargs)
    if response.is_error:
        raise RuntimeError(f"Infisical {method} {path}: HTTP {response.status_code}")
    return response.json()


def save(state):
    STATE.parent.mkdir(exist_ok=True)
    STATE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def setup():
    load_env()
    state = json.loads(STATE.read_text()) if STATE.exists() else {}
    url = os.getenv("INFISICAL_URL", "http://127.0.0.1:8186") + "/api"
    with httpx.Client(base_url=url, timeout=30, trust_env=False) as client:
        if not state:
            password = secrets.token_urlsafe(28) + "Aa1!"
            result = request(
                client,
                "POST",
                "/v1/admin/bootstrap",
                json={
                    "email": "operator@example.invalid",
                    "password": password,
                    "organization": "Custodian sandbox",
                },
            )
            state = {
                "url": url,
                "admin_password": password,
                "token": result["identity"]["credentials"]["token"],
                "organization": result["organization"]["id"],
            }
            save(state)
        if state["url"] != url:
            raise RuntimeError("Infisical local state belongs to another server")
        client.headers["Authorization"] = "Bearer " + state["token"]
        if "project" not in state:
            result = request(
                client,
                "POST",
                "/v2/workspace",
                json={
                    "projectName": "Custodian gateway",
                    "slug": "custodian-gateway",
                    "type": "secret-manager",
                    "shouldCreateDefaultEnvs": True,
                },
            )
            state["project"] = result["project"]["id"]
            save(state)
        if "identity" not in state:
            result = request(
                client,
                "POST",
                "/v1/identities",
                json={
                    "name": "custodian-gateway-reader",
                    "organizationId": state["organization"],
                    "role": "no-access",
                },
            )
            state["identity"] = result["identity"]["id"]
            save(state)
        identity = state["identity"]
        if "client_id" not in state:
            result = request(
                client,
                "POST",
                f"/v1/auth/universal-auth/identities/{identity}",
                json={},
            )
            state["client_id"] = result["identityUniversalAuth"]["clientId"]
            save(state)
        if "client_secret" not in state:
            result = request(
                client,
                "POST",
                f"/v1/auth/universal-auth/identities/{identity}/client-secrets",
                json={"description": "Local LiteLLM read-only launcher"},
            )
            state["client_secret"] = result["clientSecret"]
            save(state)
        if not state.get("membership"):
            request(
                client,
                "POST",
                f"/v2/workspace/{state['project']}/identity-memberships/{identity}",
                json={"role": "viewer"},
            )
            state["membership"] = True
            save(state)
        if not state.get("seeded"):
            key = os.environ.get("GEMINI_API_KEY", "")
            if not key:
                raise RuntimeError(
                    "Set GEMINI_API_KEY in .env before seeding the vault"
                )
            request(
                client,
                "POST",
                "/v3/secrets/raw/GEMINI_API_KEY",
                json={
                    "workspaceId": state["project"],
                    "environment": "dev",
                    "secretPath": "/",
                    "secretValue": key,
                    "type": "shared",
                },
            )
            state["seeded"] = True
            save(state)
    print(
        "Infisical project and read-only gateway identity ready. Credentials remain in .local/."
    )


def fetch(names=("GEMINI_API_KEY",)):
    state = json.loads(STATE.read_text())
    with httpx.Client(base_url=state["url"], timeout=15, trust_env=False) as client:
        result = request(
            client,
            "POST",
            "/v1/auth/universal-auth/login",
            json={
                "clientId": state["client_id"],
                "clientSecret": state["client_secret"],
            },
        )
        client.headers["Authorization"] = "Bearer " + result["accessToken"]
        for name in names:
            result = request(
                client,
                "GET",
                "/v3/secrets/raw/" + name,
                params={
                    "workspaceId": state["project"],
                    "environment": "dev",
                    "secretPath": "/",
                },
            )
            os.environ[name] = result["secret"]["secretValue"]


if __name__ == "__main__":
    setup()
