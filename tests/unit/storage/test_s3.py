"""S3 storage against moto: never the real bucket."""

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any

import boto3
import pytest
from moto import mock_aws

from invest_ai.config import MissingSettingError, Settings
from invest_ai.storage.s3 import (
    S3Storage,
    filing_key,
    parse_uri,
    raw_key,
    sha256_hex,
    text_key,
)

BUCKET = "test-bucket"


@pytest.fixture
def s3_client(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    for var in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY"):
        monkeypatch.setenv(var, "testing")
    with mock_aws():
        client = boto3.client("s3", region_name="ap-southeast-1")
        client.create_bucket(
            Bucket=BUCKET, CreateBucketConfiguration={"LocationConstraint": "ap-southeast-1"}
        )
        yield client


def test_put_and_get_under_prefix(s3_client: Any) -> None:
    storage = S3Storage(BUCKET, "dev", s3_client)

    stored = storage.put("text/1/a.txt", b"hello", "text/plain")

    assert stored.key == "dev/text/1/a.txt"
    assert stored.uri == f"s3://{BUCKET}/dev/text/1/a.txt"
    assert stored.sha256 == sha256_hex(b"hello")
    assert storage.get(stored.uri) == b"hello"
    head = s3_client.head_object(Bucket=BUCKET, Key="dev/text/1/a.txt")
    assert head["ContentType"] == "text/plain"


def test_key_layout() -> None:
    fetched = datetime(2026, 12, 25, 9, 30, 5, tzinfo=UTC)

    assert raw_key(320193, "sec_companyfacts", fetched) == (
        "raw/320193/sec_companyfacts/20261225T093005Z.json"
    )
    assert filing_key(320193, "10-K", "0000320193-26-000100", "aapl-20260926.htm") == (
        "filings/320193/10-K/0000320193-26-000100/aapl-20260926.htm"
    )
    assert filing_key(1, "S-1/A", "acc", "doc.htm") == "filings/1/S-1-A/acc/doc.htm"
    assert text_key(320193, "0000320193-26-000100") == "text/320193/0000320193-26-000100.txt"


def test_parse_uri() -> None:
    assert parse_uri("s3://bucket/dev/a/b.txt") == ("bucket", "dev/a/b.txt")
    with pytest.raises(ValueError, match="s3://"):
        parse_uri("https://example.com/x")


def test_from_settings_needs_a_bucket() -> None:
    with pytest.raises(MissingSettingError, match="S3_BUCKET"):
        S3Storage.from_settings(Settings(_env_file=None, s3_bucket=None))


def test_from_settings_uses_prefix(s3_client: Any) -> None:
    settings = Settings(_env_file=None, s3_bucket=BUCKET, s3_prefix="prod/")
    storage = S3Storage.from_settings(settings)

    assert (storage.bucket, storage.prefix) == (BUCKET, "prod/")
