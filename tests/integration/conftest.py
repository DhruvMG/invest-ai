"""Integration-test fixtures. They run only against TEST_DATABASE_URL."""

from collections.abc import Iterator

import pytest
from sqlalchemy import Engine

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
