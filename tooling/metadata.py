"""Prepare the release-matched OpenMetadata stack or publish the AP catalog and field lineage."""

import argparse
import hashlib
import os
import subprocess
from urllib.request import urlopen

import httpx
import yaml

from .bootstrap import ROOT

RELEASE = "2.1.1-release"
SHA256 = "9309ea74b69156c6d6039126b604d91dc6d98e5b65ed6abfb3dc3bbff1036de1"
URL = f"https://github.com/open-metadata/OpenMetadata/releases/download/{RELEASE}/docker-compose-postgres.yml"


def prepare():
    folder = ROOT / ".local/openmetadata"
    folder.mkdir(parents=True, exist_ok=True)
    source = folder / "upstream.yaml"
    if not source.exists():
        with urlopen(URL, timeout=60) as response:
            source.write_bytes(response.read())
    if hashlib.sha256(source.read_bytes()).hexdigest() != SHA256:
        raise ValueError("OpenMetadata release checksum mismatch")
    config = yaml.safe_load(source.read_text())
    config.pop("version", None)
    config["name"] = "custodian-catalog"
    config["networks"]["app_net"] = {}
    config["networks"]["payable"] = {
        "external": True,
        "name": os.getenv("CUSTODIAN_NETWORK", "custodian-phase6_default"),
    }
    for service in config["services"].values():
        service.pop("container_name", None)
        service.pop("ports", None)
    # Publishing metadata through REST needs no Airflow scheduler or workers.
    config["services"].pop("ingestion", None)
    for name in ("openmetadata-server",):
        config["services"][name]["networks"].append("payable")
    config["services"]["openmetadata-server"]["ports"] = [
        "127.0.0.1:" + os.getenv("CATALOG_PORT", "18585") + ":8585"
    ]
    config["volumes"]["catalog-db"] = {}
    config["services"]["postgresql"]["volumes"] = [
        "catalog-db:/var/lib/postgresql/data"
    ]
    config["volumes"] = {
        k: v for k, v in config["volumes"].items() if k in ("catalog-db", "es-data")
    }
    config["services"]["elasticsearch"]["environment"] = [
        "discovery.type=single-node",
        "ES_JAVA_OPTS=-Xms256m -Xmx512m",
        "xpack.security.enabled=false",
    ]
    config["services"]["elasticsearch"]["mem_limit"] = "1g"
    for name in ("execute-migrate-all", "openmetadata-server"):
        env = config["services"][name]["environment"]
        env["OPENMETADATA_HEAP_OPTS"] = "-Xms256m -Xmx768m"
        env["PIPELINE_SERVICE_CLIENT_ENABLED"] = "false"
        env["AUTHENTICATION_ENABLE_SELF_SIGNUP"] = "false"
        config["services"][name]["mem_limit"] = "1536m"
    dest = folder / "compose.yaml"
    dest.write_text(yaml.safe_dump(config, sort_keys=False))
    return dest


def authenticate():
    """Use the local catalog's basic login; keep the access token out of logs."""
    import base64

    if os.environ.get("OPENMETADATA_TOKEN"):
        return
    url = os.environ.get("OPENMETADATA_URL", "http://127.0.0.1:18585")
    password = os.environ.get("OPENMETADATA_PASSWORD", "admin")
    with httpx.Client(timeout=60, trust_env=False) as client:
        result = client.post(
            url + "/api/v1/users/login",
            json={
                "email": os.environ.get(
                    "OPENMETADATA_EMAIL", "admin@open-metadata.org"
                ),
                "password": base64.b64encode(password.encode()).decode(),
            },
        )
    result.raise_for_status()
    os.environ["OPENMETADATA_TOKEN"] = result.json()["accessToken"]


def publish():
    # Publish the physical business tables and column mappings, without any invoice values.
    from ap.db import Base

    authenticate()

    url = os.environ.get("OPENMETADATA_URL", "http://127.0.0.1:18585") + "/api/v1/"
    client = httpx.Client(
        base_url=url,
        headers={"Authorization": "Bearer " + os.environ["OPENMETADATA_TOKEN"]},
        timeout=60,
        trust_env=False,
    )

    def put(path, payload):
        response = client.put(path, json=payload)
        response.raise_for_status()
        return response.json() if response.content else {}

    owner = client.get("users/loggedInUser")
    owner.raise_for_status()
    owners = [{"id": owner.json()["id"], "type": "user"}]
    service = "CustodianAP"
    db = service + ".custodian"
    schema = db + ".public"
    put(
        "services/databaseServices",
        {
            "name": service,
            "serviceType": "Postgres",
            "owners": owners,
            "connection": {
                "config": {
                    "type": "Postgres",
                    "hostPort": "postgres:5432",
                    "username": "ap_catalog",
                    "database": "custodian",
                    "authType": {"password": os.environ["CATALOG_DB_PASSWORD"]},
                }
            },
        },
    )
    put("databases", {"name": "custodian", "service": service, "owners": owners})
    put("databaseSchemas", {"name": "public", "database": db, "owners": owners})
    put(
        "classifications",
        {"name": "PayableSensitivity", "description": "Local AP data sensitivity"},
    )
    put(
        "tags",
        {
            "name": "Restricted",
            "classification": "PayableSensitivity",
            "description": "Contains beneficiary or invoice evidence",
        },
    )
    tables = {}
    for table in Base.metadata.sorted_tables:
        cols = []
        for col in table.columns:
            sql_type = str(col.type).upper()
            kind = (
                "INT"
                if "INT" in sql_type
                else "BOOLEAN"
                if "BOOL" in sql_type
                else "JSON"
                if "JSON" in sql_type
                else "TEXT"
            )
            item = {"name": col.name, "dataType": kind}
            if table.name == "invoices" and col.name == "fields":
                item["children"] = [
                    {"name": name, "dataType": datatype}
                    for name, datatype in (
                        ("amount", "INT"),
                        ("currency", "STRING"),
                        ("vendor", "STRING"),
                        ("number", "STRING"),
                        ("po", "STRING"),
                    )
                ]
            if col.name in ("beneficiary", "fields", "evidence", "details"):
                item["tags"] = [
                    {
                        "tagFQN": "PayableSensitivity.Restricted",
                        "source": "Classification",
                        "labelType": "Manual",
                        "state": "Confirmed",
                    }
                ]
            cols.append(item)
        tables[table.name] = put(
            "tables",
            {
                "name": table.name,
                "databaseSchema": schema,
                "columns": cols,
                "owners": owners,
            },
        )
    links = {
        "invoices": [
            ("id", "invoice"),
            ("fields.amount", "amount"),
            ("revision", "revision"),
        ],
        "vendors": [("id", "vendor"), ("beneficiary", "beneficiary")],
        "purchase_orders": [("id", "po"), ("amount", "amount")],
        "service_receipts": [("po", "po")],
    }
    for src, pairs in links.items():
        edge = {
            "fromEntity": {"id": tables[src]["id"], "type": "table"},
            "toEntity": {"id": tables["ledger"]["id"], "type": "table"},
            "lineageDetails": {
                "columnsLineage": [
                    {
                        "fromColumns": [f"{schema}.{src}.{a}"],
                        "toColumn": f"{schema}.ledger.{b}",
                    }
                    for a, b in pairs
                ]
            },
        }
        put("lineage", {"edge": edge})
    client.close()
    result = {
        "tables": len(tables),
        "ledger_lineage_edges": len(links),
        "sensitivity_tag": "PayableSensitivity.Restricted",
        "owner": owner.json()["name"],
    }
    print(
        "Published AP tables, ownership, sensitivity labels and four ledger lineage edges."
    )
    return result


def trace_payment(reference):
    """Join an actual posting to revision evidence without exporting account values."""
    from sqlalchemy.orm import Session

    from ap.db import Invoice, Posting, engine

    with Session(engine) as session:
        posting = session.get(Posting, reference)
        if not posting:
            raise ValueError("Unknown sandbox ledger reference")
        invoice = session.get(Invoice, posting.invoice)
        root = "CustodianAP.custodian.public."
        return {
            "reference": reference,
            "invoice": invoice.id,
            "revision": posting.revision,
            "document_sha256": invoice.digest,
            "vendor": posting.vendor,
            "purchase_order": posting.po,
            "amount_evidence": [
                {
                    k: item[k]
                    for k in ("page", "source", "revision", "actor")
                    if k in item
                }
                for item in invoice.evidence.get("amount", [])
            ],
            "source_columns": {
                "amount": root + "invoices.fields.amount",
                "beneficiary": root + "vendors.beneficiary",
            },
            "models": invoice.models,
            "approved_by": invoice.approved_by,
        }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "up", "publish", "trace"])
    parser.add_argument("--reference")
    args = parser.parse_args()
    action = args.action
    if action == "trace":
        import json

        if not args.reference:
            parser.error("trace requires --reference")
        print(json.dumps(trace_payment(args.reference), indent=2))
        raise SystemExit(0)
    if action == "publish":
        from .bootstrap import load_env

        load_env()
        publish()
    else:
        path = prepare()
        subprocess.run(
            [
                "docker",
                "compose",
                "-f",
                str(path),
                *(["up", "-d"] if action == "up" else ["config", "--quiet"]),
            ],
            check=True,
        )
