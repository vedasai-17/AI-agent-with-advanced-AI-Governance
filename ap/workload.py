"""Use the local SPIRE agent Workload API to fetch and validate short-lived JWT SVIDs."""

from spiffe import WorkloadApiClient

AUDIENCE = "custodian-ledger"
POSTER_ID = "spiffe://custodian.local/poster"


def poster_token():
    with WorkloadApiClient(default_timeout=5.0) as client:
        svid = client.fetch_jwt_svid(audience={AUDIENCE})
        if str(svid.spiffe_id) != POSTER_ID:
            raise PermissionError("Unexpected workload identity")
        return svid.token


def verify_poster(token):
    try:
        with WorkloadApiClient(default_timeout=5.0) as client:
            svid = client.validate_jwt_svid(token=token, audience=AUDIENCE)
            return str(svid.spiffe_id) == POSTER_ID
    except Exception:
        return False
