import os
import tempfile
from pathlib import Path

sandbox = tempfile.TemporaryDirectory()
os.environ["DATA_DIR"] = sandbox.name
os.environ["DATABASE_URL"] = "sqlite:///" + (Path(sandbox.name) / "test.db").as_posix()
os.environ["SESSION_SECRET"] = "sandbox-test-only-signing-key-00000000"
os.environ["DEEPEVAL_TELEMETRY_OPT_OUT"] = "YES"
os.environ["DEEPEVAL_UPDATE_WARNING_OPT_OUT"] = "YES"
os.environ["GX_ANALYTICS_ENABLED"] = "false"
for key in (
    "S3_ENDPOINT",
    "LITELLM_URL",
    "OIDC_ISSUER",
    "OCR_URL",
    "LEDGER_URL",
    "SPIFFE_ENDPOINT_SOCKET",
    "DOGWOOD_URL",
    "MLFLOW_TRACKING_URI",
    "LANGFUSE_PUBLIC_KEY",
):
    os.environ.pop(key, None)
for role in ("clerk", "approver", "auditor", "operator"):
    os.environ["DEMO_" + role.upper()] = "password-" + role
