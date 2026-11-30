import hmac
import os
from datetime import UTC, datetime, timedelta
from functools import lru_cache

import httpx
import jwt
from fastapi import HTTPException, Request

from .policy import Actor

ROLES = ("clerk", "approver", "auditor", "operator")


@lru_cache
def jwks():
    return jwt.PyJWKClient(
        os.environ["OIDC_INTERNAL"] + "/protocol/openid-connect/certs"
    )


def sign_in(user, password):
    if os.getenv("OIDC_ISSUER"):
        try:
            result = httpx.post(
                os.environ["OIDC_INTERNAL"] + "/protocol/openid-connect/token",
                data={
                    "grant_type": "password",
                    "client_id": "custodian",
                    "username": user,
                    "password": password,
                },
                timeout=10,
            )
        except httpx.HTTPError as exc:
            raise HTTPException(503, "Identity service unavailable") from exc
        if result.status_code == 200:
            return result.json()["access_token"]
    else:
        expected = os.environ.get("DEMO_" + user.upper(), "") if user in ROLES else ""
        if expected and hmac.compare_digest(expected, password):
            return jwt.encode(
                {
                    "sub": user,
                    "role": user,
                    "iss": "custodian-demo",
                    "aud": "custodian",
                    "exp": datetime.now(UTC) + timedelta(hours=2),
                },
                os.environ["SESSION_SECRET"],
                algorithm="HS256",
            )
    raise HTTPException(401, "Invalid credentials")


def identity(request: Request):
    token = request.cookies.get("ap_session", "")
    if (
        request.method not in ("GET", "HEAD")
        and request.headers.get("X-Custodian-Request") != "console"
    ):
        raise HTTPException(403, "Missing request header")
    try:
        if os.getenv("OIDC_ISSUER"):
            data = jwt.decode(
                token,
                jwks().get_signing_key_from_jwt(token).key,
                algorithms=["RS256"],
                audience="custodian",
                issuer=os.environ["OIDC_ISSUER"],
                options={"require": ["sub", "exp", "iss", "aud"]},
            )
            roles = set(data["realm_access"]["roles"]).intersection(ROLES)
            if len(roles) != 1:
                raise ValueError("Expected a single finance role")
            return Actor(data["sub"], roles.pop())
        data = jwt.decode(
            token,
            os.environ["SESSION_SECRET"],
            algorithms=["HS256"],
            audience="custodian",
            issuer="custodian-demo",
            options={"require": ["sub", "exp", "iss", "aud"]},
        )
        return Actor(data["sub"], data["role"])
    except (jwt.PyJWTError, ValueError, KeyError):
        raise HTTPException(401, "Please sign in")
