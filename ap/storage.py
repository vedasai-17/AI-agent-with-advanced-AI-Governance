import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from functools import lru_cache

import boto3
from botocore.exceptions import ClientError

from .db import DATA


@lru_cache
def client():
    return boto3.client(
        "s3",
        endpoint_url=os.environ["S3_ENDPOINT"],
        region_name="us-east-1",
        aws_access_key_id=os.environ["S3_ACCESS_KEY"],
        aws_secret_access_key=os.environ["S3_SECRET_KEY"],
    )


def setup():
    if not os.getenv("S3_ENDPOINT"):
        (DATA / "objects").mkdir(parents=True, exist_ok=True)
        return
    buckets = ["invoices", "custodian-audit"]
    if os.getenv("LANGFUSE_PUBLIC_KEY"):
        buckets.append("custodian-traces")
    for bucket in buckets:
        try:
            client().head_bucket(Bucket=bucket)
        except ClientError as exc:
            if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 404:
                raise
            client().create_bucket(
                Bucket=bucket,
                **(
                    {"ObjectLockEnabledForBucket": True}
                    if bucket == "custodian-audit"
                    else {}
                ),
            )
    setting = client().get_object_lock_configuration(Bucket="custodian-audit")
    if setting["ObjectLockConfiguration"].get("ObjectLockEnabled") != "Enabled":
        raise RuntimeError("Audit object locking is required")


def save(data):
    key = hashlib.sha256(data).hexdigest()
    if os.getenv("S3_ENDPOINT"):
        client().put_object(Bucket="invoices", Key=key, Body=data)
    else:
        (DATA / "objects" / key).write_bytes(data)
    return key


def read(key):
    if os.getenv("S3_ENDPOINT"):
        return client().get_object(Bucket="invoices", Key=key)["Body"].read()
    return (DATA / "objects" / key).read_bytes()


def event_payload(e):
    return json.dumps(
        dict(
            id=e.id,
            run=e.run,
            at=e.at,
            actor=e.actor,
            action=e.action,
            details=e.details,
        ),
        sort_keys=True,
    ).encode()


def archive(e):
    payload = event_payload(e)
    key = f"{e.run}/{e.id}.json"
    if not os.getenv("S3_ENDPOINT"):
        return False
    try:
        client().put_object(
            Bucket="custodian-audit",
            Key=key,
            Body=payload,
            IfNoneMatch="*",
            ObjectLockMode="COMPLIANCE",
            ObjectLockRetainUntilDate=datetime.now(timezone.utc) + timedelta(days=7),
        )
    except ClientError as exc:
        if exc.response["ResponseMetadata"]["HTTPStatusCode"] != 412:
            raise
    verify_archive(e)
    return True


def verify_archive(e):
    """Verify exact bytes and an unexpired retained version, never just a DB flag."""
    saved = client().get_object(Bucket="custodian-audit", Key=f"{e.run}/{e.id}.json")
    version = saved.get("VersionId")
    if (
        saved["Body"].read() != event_payload(e)
        or saved.get("ObjectLockMode") != "COMPLIANCE"
        or not version
        or version == "null"
        or saved.get(
            "ObjectLockRetainUntilDate", datetime.min.replace(tzinfo=timezone.utc)
        )
        <= datetime.now(timezone.utc)
    ):
        raise RuntimeError("Archive verification failed")
    return {
        "event": e.id,
        "version": version,
        "sha256": hashlib.sha256(event_payload(e)).hexdigest(),
        "retain_until": saved["ObjectLockRetainUntilDate"].isoformat(),
        "mode": "COMPLIANCE",
    }
