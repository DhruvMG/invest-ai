"""S3 storage: the only backend. Keys live under S3_PREFIX (dev/ or prod/).

Key layout (SPEC.md "Object store key layout"):
    raw/{cik}/{source}/{fetched_at}.json
    filings/{cik}/{form}/{accession}/{primary_doc}
    text/{cik}/{accession}.txt
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from datetime import datetime
from typing import Any

import boto3

from invest_ai.config import MissingSettingError, Settings, get_settings


@dataclass(frozen=True)
class StoredObject:
    uri: str  # s3://bucket/key
    key: str
    sha256: str


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def raw_key(cik: int, source: str, fetched_at: datetime) -> str:
    return f"raw/{cik}/{source}/{fetched_at.strftime('%Y%m%dT%H%M%SZ')}.json"


def shared_raw_key(source: str, fetched_at: datetime) -> str:
    """Raw data not tied to one company, such as the market proxy's history."""
    return f"raw/shared/{source}/{fetched_at.strftime('%Y%m%dT%H%M%SZ')}.json"


def filing_key(cik: int, form: str, accession: str, document: str) -> str:
    return f"filings/{cik}/{form.replace('/', '-')}/{accession}/{document}"


def text_key(cik: int, accession: str) -> str:
    return f"text/{cik}/{accession}.txt"


class S3Storage:
    def __init__(self, bucket: str, prefix: str, client: Any) -> None:
        if prefix and not prefix.endswith("/"):
            prefix = f"{prefix}/"
        self.bucket = bucket
        self.prefix = prefix
        self._client = client

    @classmethod
    def from_settings(cls, settings: Settings | None = None) -> S3Storage:
        s = settings or get_settings()
        if not s.s3_bucket:
            raise MissingSettingError("S3_BUCKET is not set. Put the bucket name in .env.")
        client = boto3.client(
            "s3",
            region_name=s.aws_region,
            aws_access_key_id=s.aws_access_key_id.get_secret_value()
            if s.aws_access_key_id
            else None,
            aws_secret_access_key=s.aws_secret_access_key.get_secret_value()
            if s.aws_secret_access_key
            else None,
        )
        return cls(s.s3_bucket, s.s3_prefix, client)

    def full_key(self, key: str) -> str:
        return f"{self.prefix}{key}"

    def put(self, key: str, data: bytes, content_type: str) -> StoredObject:
        full = self.full_key(key)
        self._client.put_object(Bucket=self.bucket, Key=full, Body=data, ContentType=content_type)
        return StoredObject(uri=f"s3://{self.bucket}/{full}", key=full, sha256=sha256_hex(data))

    def get(self, uri: str) -> bytes:
        bucket, key = parse_uri(uri)
        body = self._client.get_object(Bucket=bucket, Key=key)["Body"]
        data: bytes = body.read()
        return data


def parse_uri(uri: str) -> tuple[str, str]:
    if not uri.startswith("s3://"):
        raise ValueError(f"not an s3:// URI: {uri}")
    bucket, _, key = uri.removeprefix("s3://").partition("/")
    return bucket, key
