"""Connection retry, tested with a fake engine (no database)."""

from types import TracebackType
from typing import Any, cast

import pytest
from sqlalchemy import Engine
from sqlalchemy.exc import OperationalError
from tenacity import wait_none

from invest_ai.db.session import connect_with_retry


class _FakeConnection:
    def __enter__(self) -> "_FakeConnection":
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        return None

    def execute(self, statement: Any) -> None:
        return None


class _FakeEngine:
    """Fails `failures` times with OperationalError, then connects."""

    def __init__(self, failures: int) -> None:
        self.failures = failures
        self.calls = 0

    def connect(self) -> _FakeConnection:
        self.calls += 1
        if self.calls <= self.failures:
            raise OperationalError("SELECT 1", {}, Exception("database is waking up"))
        return _FakeConnection()


def test_retries_until_database_wakes() -> None:
    engine = _FakeEngine(failures=2)

    connect_with_retry(cast(Engine, engine), attempts=5, wait=wait_none())

    assert engine.calls == 3


def test_gives_up_after_max_attempts() -> None:
    engine = _FakeEngine(failures=10)

    with pytest.raises(OperationalError):
        connect_with_retry(cast(Engine, engine), attempts=3, wait=wait_none())

    assert engine.calls == 3
