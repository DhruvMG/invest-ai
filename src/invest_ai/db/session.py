"""Database engine creation for Neon Postgres.

Neon pauses idle databases, so engines use `pool_pre_ping` and the first
connection is retried while the database wakes up.
"""

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.exc import OperationalError
from tenacity import Retrying, retry_if_exception_type, stop_after_attempt, wait_exponential
from tenacity.wait import wait_base

DEFAULT_CONNECT_ATTEMPTS = 5
DEFAULT_CONNECT_WAIT = wait_exponential(multiplier=0.5, max=8)


def create_db_engine(url: str) -> Engine:
    """Create an engine that survives Neon's idle pauses."""
    return create_engine(url, pool_pre_ping=True)


def connect_with_retry(
    engine: Engine,
    attempts: int = DEFAULT_CONNECT_ATTEMPTS,
    wait: wait_base = DEFAULT_CONNECT_WAIT,
) -> None:
    """Open one connection and run `SELECT 1`, retrying while the database wakes."""
    for attempt in Retrying(
        stop=stop_after_attempt(attempts),
        wait=wait,
        retry=retry_if_exception_type(OperationalError),
        reraise=True,
    ):
        with attempt, engine.connect() as conn:
            conn.execute(text("SELECT 1"))


def connect_engine(url: str) -> Engine:
    """Create an engine and make sure the database is reachable."""
    engine = create_db_engine(url)
    connect_with_retry(engine)
    return engine
