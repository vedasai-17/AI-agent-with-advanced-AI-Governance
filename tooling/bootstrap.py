"""Generate local-only credentials, a Keycloak realm and Compose environment."""

import json
import os
import secrets
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ROLES = ("clerk", "approver", "auditor", "operator")


def load_env():
    # MLflow emits Unicode status messages; Windows redirected consoles may
    # otherwise raise after a successful registry write.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text().splitlines():
            if line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k, v)


def main():
    path = ROOT / ".env"
    if not path.exists():
        keys = [
            "SESSION_SECRET",
            "POSTGRES_PASSWORD",
            "S3_SECRET_KEY",
            "LEDGER_TOKEN",
            "LITELLM_KEY",
            "KEYCLOAK_ADMIN_PASSWORD",
            "GRAFANA_PASSWORD",
            "INFISICAL_AUTH_SECRET",
            "LANGFUSE_AUTH_SECRET",
            "LANGFUSE_SALT",
            "LANGFUSE_ENCRYPTION_KEY",
            "INFISICAL_ENCRYPTION_KEY",
            "CLICKHOUSE_PASSWORD",
            "LANGFUSE_SECRET_KEY",
        ]
        vals = {
            k: secrets.token_hex(32 if k != "INFISICAL_ENCRYPTION_KEY" else 16)
            for k in keys
        }
        vals.update({"DEMO_" + r.upper(): secrets.token_urlsafe(14) for r in ROLES})
        vals.update(
            S3_ACCESS_KEY="custodian",
            LANGFUSE_PUBLIC_KEY="pk-lf-" + secrets.token_hex(16),
            OPENAI_API_KEY="",
            GROQ_API_KEY="",
            GEMINI_API_KEY="",
        )
        path.write_text("".join(f"{k}={v}\n" for k, v in vals.items()))
    load_env()
    db_keys = (
        "API_DB_PASSWORD",
        "LEDGER_DB_PASSWORD",
        "CATALOG_DB_PASSWORD",
        "MLFLOW_DB_PASSWORD",
        "KC_DB_PASSWORD",
        "INFISICAL_DB_PASSWORD",
        "LANGFUSE_DB_PASSWORD",
    )
    missing = {k: secrets.token_hex(24) for k in db_keys if not os.environ.get(k)}
    if not os.environ.get("EVALUATION_SIGNING_KEY"):
        missing["EVALUATION_SIGNING_KEY"] = secrets.token_hex(32)
    if missing:
        with path.open("a") as out:
            for k, v in missing.items():
                out.write(f"{k}={v}\n")
                os.environ[k] = v
    realm = {
        "realm": "custodian",
        "enabled": True,
        "sslRequired": "none",
        "roles": {"realm": [{"name": r} for r in ROLES]},
        "clients": [
            {
                "clientId": "custodian",
                "publicClient": True,
                "directAccessGrantsEnabled": True,
                "standardFlowEnabled": False,
                "protocolMappers": [
                    {
                        "name": "audience",
                        "protocol": "openid-connect",
                        "protocolMapper": "oidc-audience-mapper",
                        "config": {
                            "included.custom.audience": "custodian",
                            "access.token.claim": "true",
                        },
                    }
                ],
            }
        ],
        "users": [
            {
                "username": r,
                "enabled": True,
                "emailVerified": True,
                "firstName": r.title(),
                "lastName": "Demo",
                "email": r + "@example.invalid",
                "realmRoles": [r],
                "credentials": [
                    {
                        "type": "password",
                        "value": os.environ["DEMO_" + r.upper()],
                        "temporary": False,
                    }
                ],
            }
            for r in ROLES
        ],
    }
    local = ROOT / ".local"
    local.mkdir(exist_ok=True)
    (local / "custodian-realm.json").write_text(json.dumps(realm, indent=2))
    print("Local credentials are in .env. Keycloak realm generated in .local/.")


if __name__ == "__main__":
    main()
