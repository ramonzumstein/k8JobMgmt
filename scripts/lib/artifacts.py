"""Read artifacts from the S3 bucket. boto3 only, same client settings as the API."""

import contextlib
import json
import os
from collections.abc import Iterator
from typing import Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from lib.kube import Kube

BUCKET = "job-artifacts"
REGION = "us-east-1"
S3_SERVICE = "seaweedfs"
S3_PORT = 8333
# Read and list only. The API's own identity only writes (D7).
CREDENTIALS_SECRET = "s3-reader-credentials"
STORAGE_NAMESPACE = os.environ.get("STORAGE_NAMESPACE", "storage")


class ArtifactError(Exception):
    """The store cannot be read. The object may be missing or the store may be down."""


class ArtifactSource(Protocol):
    def list_keys(self, prefix: str = "") -> list[str]: ...
    def get_json(self, key: str) -> dict: ...


class Boto3Artifacts:
    def __init__(self, endpoint: str, access_key: str, secret_key: str, bucket: str = BUCKET):
        self._bucket = bucket
        self._client = boto3.client(
            "s3",
            endpoint_url=endpoint,
            aws_access_key_id=access_key,
            aws_secret_access_key=secret_key,
            region_name=REGION,
            config=Config(
                s3={"addressing_style": "path"},
                retries={"max_attempts": 2, "mode": "standard"},
                connect_timeout=3,
                read_timeout=10,
            ),
        )

    def list_keys(self, prefix: str = "") -> list[str]:
        keys: list[str] = []
        paginator = self._client.get_paginator("list_objects_v2")
        try:
            for page in paginator.paginate(Bucket=self._bucket, Prefix=prefix):
                keys += [item["Key"] for item in page.get("Contents", [])]
        except (BotoCoreError, ClientError) as exc:
            raise ArtifactError(f"list {prefix!r} failed: {exc}") from exc
        return keys

    def get_json(self, key: str) -> dict:
        try:
            body = self._client.get_object(Bucket=self._bucket, Key=key)["Body"].read()
            return json.loads(body)
        except (BotoCoreError, ClientError, ValueError) as exc:
            raise ArtifactError(f"read {key} failed: {exc}") from exc


@contextlib.contextmanager
def cluster_artifacts(
    kube: Kube, bucket: str = BUCKET, namespace: str = STORAGE_NAMESPACE
) -> Iterator[Boto3Artifacts]:
    """Port-forward to SeaweedFS in the storage namespace and read as the reader identity.

    That identity has Read and List on the bucket, which is all the check needs.
    """
    access_key = kube.secret_value(CREDENTIALS_SECRET, "accessKey", namespace=namespace)
    secret_key = kube.secret_value(CREDENTIALS_SECRET, "secretKey", namespace=namespace)
    with kube.port_forward(S3_SERVICE, S3_PORT, namespace=namespace) as port:
        yield Boto3Artifacts(f"http://127.0.0.1:{port}", access_key, secret_key, bucket)
