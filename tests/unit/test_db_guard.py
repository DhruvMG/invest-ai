import pytest

from tests.db_guard import UnsafeTestDatabaseError, check_test_database_url

DEV = "postgresql+psycopg://u:p@ep-dev-123.us-east-1.aws.neon.tech/invest_ai?sslmode=require"
TEST = "postgresql+psycopg://u:p@ep-test-456.us-east-1.aws.neon.tech/invest_ai?sslmode=require"


@pytest.mark.parametrize("missing", [None, ""])
def test_refuses_when_test_url_missing(missing: str | None) -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="TEST_DATABASE_URL is not set"):
        check_test_database_url(missing, DEV)


def test_refuses_when_test_url_equals_database_url() -> None:
    with pytest.raises(UnsafeTestDatabaseError, match="same database"):
        check_test_database_url(DEV, DEV)


def test_refuses_same_database_with_different_driver_and_query() -> None:
    same_db = "postgresql://u:other@ep-dev-123.us-east-1.aws.neon.tech/invest_ai"
    with pytest.raises(UnsafeTestDatabaseError, match="same database"):
        check_test_database_url(same_db, DEV)


def test_accepts_separate_test_branch() -> None:
    assert check_test_database_url(TEST, DEV) == TEST


def test_accepts_test_url_when_database_url_unset() -> None:
    assert check_test_database_url(TEST, None) == TEST
