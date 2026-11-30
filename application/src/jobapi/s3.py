"""Artifact store. One JSON result file per Job (D11)."""

import json
from typing import Any

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from jobapi.config import Settings


class UploadError(Exception):
    pass


class ArtifactStore:
    def __init__(self, client: Any, bucket: str) -> None:
        self._client = client
        self._bucket = bucket

    @classmethod
    def from_settings(cls, settings: Settings) -> "ArtifactStore":
        client = boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint,
            aws_access_key_id=settings.s3_access_key,
            aws_secret_access_key=settings.s3_secret_key,
            region_name=settings.s3_region,
            config=Config(
                s3={"addressing_style": "path"},
                retries={"max_attempts": 3, "mode": "standard"},
                connect_timeout=3,
                read_timeout=10,
            ),
        )
        return cls(client, settings.s3_bucket)

    @staticmethod
    def key(name: str, uid: str) -> str:
        # The key is the same for every try. A retry overwrites the same object.
        return f"{name}/{uid}/result.json"

    def put_result(self, name: str, uid: str, payload: dict) -> str:
        key = self.key(name, uid)
        try:
            self._client.put_object(
                Bucket=self._bucket,
                Key=key,
                Body=json.dumps(payload, sort_keys=True).encode(),
                ContentType="application/json",
            )
        except (BotoCoreError, ClientError) as exc:
            raise UploadError(f"upload of {key} failed: {exc}") from exc
        return key
