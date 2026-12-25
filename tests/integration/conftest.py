"""Integration-test fixtures. They run only against TEST_DATABASE_URL."""

from collections.abc import Callable, Iterator

import pytest
from sqlalchemy import Engine, inspect
from sqlalchemy.orm import Session

from invest_ai.config import Settings
from invest_ai.db.session import connect_engine
from tests.db_guard import UnsafeTestDatabaseError, check_test_database_url


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    """Mark every test in this folder as `integration`."""
    for item in items:
        if "tests/integration" in item.path.as_posix():
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def test_engine() -> Iterator[Engine]:
    settings = Settings()
    try:
        url = check_test_database_url(settings.test_database_url, settings.database_url)
    except UnsafeTestDatabaseError as exc:
        pytest.exit(str(exc), returncode=1)
    engine = connect_engine(url)
    yield engine
    engine.dispose()


@pytest.fixture
def session_factory(test_engine: Engine) -> Iterator[Callable[[], Session]]:
    """Sessions that share one outer transaction, rolled back after the test.

    Code under test may commit: with `create_savepoint`, a commit only releases a
    savepoint, so nothing outlives the test.
    """
    if "companies" not in inspect(test_engine).get_table_names():
        pytest.exit(
            "The test database has no tables. Run the migrations against it first:\n"
            "  $env:DATABASE_URL = $env:TEST_DATABASE_URL; alembic upgrade head",
            returncode=1,
        )
    connection = test_engine.connect()
    outer = connection.begin()

    def factory() -> Session:
        return Session(
            bind=connection, join_transaction_mode="create_savepoint", expire_on_commit=False
        )

    yield factory
    outer.rollback()
    connection.close()


@pytest.fixture
def session(session_factory: Callable[[], Session]) -> Iterator[Session]:
    with session_factory() as s:
        yield s
