"""Initialize business tables and grant narrowly scoped database access per service."""

import os
import psycopg
from psycopg import sql

from ap import db, fixtures


def main():
    db.init()
    fixtures.seed()
    with psycopg.connect(db.URL.replace("postgresql+psycopg:", "postgresql:")) as conn:
        for role, key in (
            ("ap_backend", "API_DB_PASSWORD"),
            ("ap_ledger", "LEDGER_DB_PASSWORD"),
            ("ap_catalog", "CATALOG_DB_PASSWORD"),
            ("ap_mlflow", "MLFLOW_DB_PASSWORD"),
            ("ap_keycloak", "KC_DB_PASSWORD"),
            ("ap_infisical", "INFISICAL_DB_PASSWORD"),
            ("ap_langfuse", "LANGFUSE_DB_PASSWORD"),
        ):
            if not conn.execute(
                "SELECT 1 FROM pg_roles WHERE rolname=%s", (role,)
            ).fetchone():
                conn.execute(
                    sql.SQL("CREATE ROLE {} LOGIN PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(os.environ[key])
                    )
                )
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("CREATE SCHEMA IF NOT EXISTS checkpoints AUTHORIZATION ap_backend")
        conn.execute(
            "ALTER ROLE ap_backend IN DATABASE custodian SET search_path TO checkpoints, public"
        )
        conn.execute("GRANT USAGE ON SCHEMA public TO ap_backend,ap_ledger,ap_catalog")
        conn.execute(
            "GRANT SELECT ON ALL TABLES IN SCHEMA public TO ap_backend,ap_ledger"
        )
        conn.execute(
            "GRANT SELECT ON vendors,purchase_orders,service_receipts,invoices,ledger TO ap_catalog"
        )
        conn.execute("GRANT SELECT, INSERT, UPDATE ON invoices TO ap_backend")
        conn.execute("GRANT UPDATE ON control TO ap_backend")
        conn.execute("GRANT UPDATE(id) ON control TO ap_ledger")
        conn.execute("GRANT INSERT ON audit_events TO ap_backend,ap_ledger")
        conn.execute("GRANT UPDATE(archived) ON audit_events TO ap_backend")
        conn.execute(
            "GRANT USAGE ON ALL SEQUENCES IN SCHEMA public TO ap_backend,ap_ledger"
        )
        conn.execute("GRANT INSERT ON ledger TO ap_ledger")
        conn.execute("GRANT UPDATE(status,findings) ON invoices TO ap_ledger")
        for name in ("mlflow", "keycloak", "infisical", "langfuse"):
            conn.execute(
                sql.SQL("ALTER DATABASE {} OWNER TO {}").format(
                    sql.Identifier(name), sql.Identifier("ap_" + name)
                )
            )


if __name__ == "__main__":
    main()
