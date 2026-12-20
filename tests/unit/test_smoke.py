"""Skeleton smoke test: the package imports and settings load with no secrets."""

import pytest

import invest_ai
from invest_ai.config import MissingSettingError, Settings

ENV_NAMES = ("DATABASE_URL", "TEST_DATABASE_URL", "ANTHROPIC_API_KEY", "S3_PREFIX", "LLM_MODEL")


def test_package_imports() -> None:
    assert invest_ai.__name__ == "invest_ai"


def test_settings_load_without_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)

    settings = Settings(_env_file=None)

    assert settings.database_url is None
    assert settings.test_database_url is None
    assert settings.anthropic_api_key is None
    assert settings.s3_prefix == "dev/"
    assert settings.llm_model == "claude-haiku-5-5"
    assert settings.llm_temperature == 0.0
    assert settings.llm_daily_budget_usd == 1.0


def test_require_database_url_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(_env_file=None)

    with pytest.raises(MissingSettingError, match="DATABASE_URL"):
        settings.require_database_url()
