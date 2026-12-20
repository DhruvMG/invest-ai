"""Guard that keeps integration tests off the dev and production databases."""

from sqlalchemy.engine import make_url


class UnsafeTestDatabaseError(RuntimeError):
    pass


def _identity(url: str) -> tuple[str | None, int | None, str | None, str | None]:
    parsed = make_url(url)
    return (parsed.host, parsed.port, parsed.database, parsed.username)


def check_test_database_url(test_url: str | None, database_url: str | None) -> str:
    """Return the test URL, or raise if it is missing or points at DATABASE_URL.

    URLs are compared by host, port, database and user, so a different driver
    prefix or query string can't hide that they are the same database.
    """
    if not test_url:
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL is not set. Integration tests need the Neon `test` branch."
        )
    if database_url and _identity(test_url) == _identity(database_url):
        raise UnsafeTestDatabaseError(
            "TEST_DATABASE_URL points at the same database as DATABASE_URL. "
            "Refusing to run integration tests."
        )
    return test_url
