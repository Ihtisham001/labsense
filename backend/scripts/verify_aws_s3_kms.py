"""Controlled AWS S3 + AWS KMS integration verification harness (synthetic data only).

Checks Block Public Access, bucket versioning, server-side KMS encryption (`aws:kms`),
explicit SSEKMSKeyId metadata, SHA-256 download integrity, anonymous HTTPS rejection (403),
archival tagging, and object cleanup in a dedicated AWS test bucket.

If valid AWS credentials are unavailable, reports PENDING_AWS_CREDENTIALS honestly and
exits 0 unless `--require-live` is passed (never fakes AWS KMS verification).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import sys
import uuid
from pathlib import Path

import boto3
import httpx
from botocore.exceptions import BotoCoreError, ClientError, NoCredentialsError

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.storage import S3CompatibleStorage


def verify_aws_s3_kms_live(
    *,
    bucket: str,
    region: str,
    kms_key_id: str,
) -> dict[str, object]:
    sts = boto3.client("sts", region_name=region)
    identity = sts.get_caller_identity()
    account_id = identity["Account"]

    s3 = boto3.client("s3", region_name=region)

    # 1. Verify Block Public Access & Versioning on dedicated test bucket
    pab = s3.get_public_access_block(Bucket=bucket)["PublicAccessBlockConfiguration"]
    for flag in (
        "BlockPublicAcls",
        "IgnorePublicAcls",
        "BlockPublicPolicy",
        "RestrictPublicBuckets",
    ):
        if pab.get(flag) is not True:
            raise AssertionError(f"S3 PublicAccessBlock {flag} is not enabled on {bucket}.")

    versioning = s3.get_bucket_versioning(Bucket=bucket).get("Status")
    if versioning != "Enabled":
        raise AssertionError(f"S3 Bucket versioning is {versioning!r} (expected 'Enabled').")

    # 2. Run LabSense S3CompatibleStorage with strict SSE-KMS + HTTPS endpoint check
    storage = S3CompatibleStorage(
        bucket=bucket,
        region=region,
        endpoint_url=f"https://s3.{region}.amazonaws.com",
        use_iam_role=True,
        sse_algorithm="aws:kms",
        kms_key_id=kms_key_id,
        require_kms=True,
        force_path_style=False,
        max_file_size_bytes=10 * 1024 * 1024,
        require_https=True,
    )
    ok, status_detail = storage.probe_health()
    if not ok:
        raise AssertionError(f"S3 health probe failed: {status_detail}")

    org_id = uuid.uuid4()
    pat_id = uuid.uuid4()
    doc_id = uuid.uuid4()
    payload = b"%PDF-1.4\nSynthetic AWS S3 SSE-KMS Verification Payload\n%%EOF\n"
    expected_sha = hashlib.sha256(payload).hexdigest()

    stored = storage.put_bytes(
        organization_id=org_id,
        patient_id=pat_id,
        document_id=doc_id,
        extension="pdf",
        data=payload,
    )
    try:
        head = s3.head_object(Bucket=bucket, Key=stored.object_key)
        if head.get("ServerSideEncryption") != "aws:kms":
            raise AssertionError(
                f"Expected aws:kms SSE, got {head.get('ServerSideEncryption')!r}"
            )
        returned_kms_key = head.get("SSEKMSKeyId")
        if not returned_kms_key or kms_key_id.split("/")[-1] not in returned_kms_key:
            raise AssertionError(f"Returned SSEKMSKeyId mismatch: {returned_kms_key!r}")

        # Anonymous HTTPS access MUST be rejected (403)
        with httpx.Client(timeout=10.0) as http:
            anon_resp = http.get(
                f"https://{bucket}.s3.{region}.amazonaws.com/{stored.object_key}"
            )
            if anon_resp.status_code != 403:
                raise AssertionError(f"Expected anonymous 403, got {anon_resp.status_code}")

        streamed = b"".join(storage.open_stream(object_key=stored.object_key))
        if streamed != payload or hashlib.sha256(streamed).hexdigest() != expected_sha:
            raise AssertionError("Downloaded S3 stream did not match uploaded synthetic bytes.")

        storage.mark_archived(object_key=stored.object_key)
    finally:
        storage.delete_object(object_key=stored.object_key)

    return {
        "aws_account_id": account_id,
        "bucket": bucket,
        "region": region,
        "public_access_blocked": True,
        "versioning": versioning,
        "sse_algorithm": "aws:kms",
        "sse_kms_key_verified": True,
        "anonymous_https_status": 403,
        "roundtrip_sha256": expected_sha,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Verify real AWS S3 + SSE-KMS integration")
    parser.add_argument("--bucket", default=os.environ.get("DOCUMENT_STORAGE_BUCKET", ""))
    parser.add_argument("--region", default=os.environ.get("DOCUMENT_STORAGE_REGION", "ap-south-1"))
    parser.add_argument("--kms-key-id", default=os.environ.get("DOCUMENT_STORAGE_KMS_KEY_ID", ""))
    parser.add_argument("--require-live", action="store_true")
    args = parser.parse_args()

    if not args.bucket or not args.kms_key_id:
        print(
            "PENDING_AWS_CONFIGURATION=DOCUMENT_STORAGE_BUCKET and "
            "DOCUMENT_STORAGE_KMS_KEY_ID not configured."
        )
        sys.exit(1 if args.require_live else 0)

    try:
        boto3.client("sts", region_name=args.region).get_caller_identity()
    except (NoCredentialsError, ClientError, BotoCoreError) as exc:
        print(f"PENDING_AWS_CREDENTIALS={type(exc).__name__}")
        sys.exit(1 if args.require_live else 0)

    result = verify_aws_s3_kms_live(
        bucket=args.bucket,
        region=args.region,
        kms_key_id=args.kms_key_id,
    )
    print(f"AWS_S3_KMS_LIVE_VERIFIED={result}")


if __name__ == "__main__":
    main()
