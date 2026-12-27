"""Application settings.

Settings come only from environment variables: a `.env` file locally, Streamlit
secrets (copied into the environment at start-up) when deployed. Nothing is
required at import time, so the package loads and unit tests run with no keys
or database (as in CI); code that needs a value checks for it and fails with a
clear message.
"""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class MissingSettingError(RuntimeError):
    """A setting needed for the current operation is not configured."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # Database (Neon). Use the direct (non-pooled) connection string with
    # postgresql+psycopg:// and sslmode=require. DATABASE_URL is the Neon `dev`
    # branch locally and `production` when deployed; TEST_DATABASE_URL is the
    # `test` branch, used only by integration tests.
    database_url: str | None = None
    test_database_url: str | None = None

    # Object storage (S3)
    aws_access_key_id: SecretStr | None = None
    aws_secret_access_key: SecretStr | None = None
    aws_region: str = "ap-southeast-1"
    s3_bucket: str | None = None
    s3_prefix: str = "dev/"

    # Data sources
    sec_user_agent: str | None = None
    fred_api_key: SecretStr | None = None
    tiingo_api_key: SecretStr | None = None  # backup price source; Yahoo only when unset

    # LLM. No temperature setting: current Claude models reject one, and repeat
    # requests are served from the research_outputs cache instead.
    anthropic_api_key: SecretStr | None = None
    llm_model: str = "claude-haiku-5-5"
    # Per-task overrides (LLM_MODEL_PEERS etc.), for a task whose citation rate
    # stays below target. Forced tool use needs a model that accepts it.
    llm_model_profile: str | None = None
    llm_model_peers: str | None = None
    llm_model_risks: str | None = None
    llm_model_themes: str | None = None
    llm_model_explainer: str | None = None
    llm_max_tokens: int = 8000
    llm_daily_budget_usd: float = 1.0
    # USD per million tokens, (input, output), by model. Cache reads cost 0.1x
    # input, cache writes 1.25x, batches half. A model missing here can't run,
    # because its spend couldn't be counted against the daily cap.
    llm_prices: dict[str, tuple[float, float]] = {"claude-haiku-5-5": (0.10, 0.50)}

    # App
    app_access_code: SecretStr | None = None
    # Local cache for small downloads such as SEC company_tickers.json (gitignored)
    cache_dir: Path = Path(".cache")

    def require_database_url(self) -> str:
        if not self.database_url:
            raise MissingSettingError(
                "DATABASE_URL is not set. Put the Neon connection string in .env."
            )
        return self.database_url

    def llm_model_for(self, task: str) -> str:
        override: str | None = getattr(self, f"llm_model_{task}", None)
        return override or self.llm_model

    def require_sec_user_agent(self) -> str:
        if not self.sec_user_agent:
            raise MissingSettingError(
                "SEC_USER_AGENT is not set. The SEC requires a name and email, "
                'e.g. SEC_USER_AGENT="Jane Doe jane@example.com" in .env.'
            )
        return self.sec_user_agent


ENV_FILE_VARIABLE = "INVEST_AI_ENV_FILE"


def env_file() -> Path:
    """`.env`, or the file named by INVEST_AI_ENV_FILE (e.g. `.env.production`).
    A named file must exist: falling back to `.env` would silently target dev."""
    named = os.environ.get(ENV_FILE_VARIABLE)
    if not named:
        return Path(".env")
    path = Path(named)
    if not path.is_file():
        raise MissingSettingError(f"{ENV_FILE_VARIABLE} names {named!r}, which does not exist")
    return path


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings, loaded once."""
    return Settings(_env_file=env_file())
