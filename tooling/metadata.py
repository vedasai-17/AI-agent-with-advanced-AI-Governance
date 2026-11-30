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
    config["networks"]["payable"] = {"external": True, "name": "custodian-ap_default"}
    for service in config["services"].values():
        service.pop("container_name", None)
        service.pop("ports", None)
    for name in ("openmetadata-server", "ingestion"):
        config["services"][name]["networks"].append("payable")
    config["services"]["openmetadata-server"]["ports"] = ["127.0.0.1:8585:8585"]
    config["volumes"]["catalog-db"] = {}
    config["services"]["postgresql"]["volumes"] = [
        "catalog-db:/var/lib/postgresql/data"
    ]
    dest = folder / "compose.yaml"
    dest.write_text(yaml.safe_dump(config, sort_keys=False))
    return dest


def publish():
    # Publish the physical business tables and column mappings, without any invoice values.
    from ap.db import Base

    url = os.environ.get("OPENMETADATA_URL", "http://localhost:8585") + "/api/v1/"
    client = httpx.Client(
        base_url=url,
        headers={"Authorization": "Bearer " + os.environ["OPENMETADATA_TOKEN"]},
        timeout=30,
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
            if col.name in ("beneficiary", "fields", "evidence"):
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
        "invoices": [("id", "invoice"), ("fields", "amount"), ("revision", "revision")],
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
    print(
        "Published AP tables, ownership, sensitivity labels and four ledger lineage edges."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "up", "publish"])
    action = parser.parse_args().action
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
