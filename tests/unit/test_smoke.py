"""Skeleton smoke test: the package imports and settings load with no secrets."""

from pathlib import Path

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
    assert settings.llm_daily_budget_usd == 1.0
    assert settings.llm_prices["claude-haiku-5-5"] == (0.10, 0.50)


def test_per_task_model_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("LLM_MODEL", raising=False)
    monkeypatch.setenv("LLM_MODEL_PEERS", "claude-sonnet-5")
    settings = Settings(_env_file=None)

    assert settings.llm_model_for("peers") == "claude-sonnet-5"
    assert settings.llm_model_for("profile") == "claude-haiku-5-5"


def test_require_database_url_raises_when_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DATABASE_URL", raising=False)
    settings = Settings(_env_file=None)

    with pytest.raises(MissingSettingError, match="DATABASE_URL"):
        settings.require_database_url()


def test_env_file_defaults_to_dotenv(monkeypatch: pytest.MonkeyPatch) -> None:
    from invest_ai.config import env_file

    monkeypatch.delenv("INVEST_AI_ENV_FILE", raising=False)

    assert str(env_file()) == ".env"


def test_named_env_file_is_used(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from invest_ai.config import env_file

    prod = tmp_path / ".env.production"
    prod.write_text("S3_PREFIX=prod/\n", encoding="utf-8")
    monkeypatch.setenv("INVEST_AI_ENV_FILE", str(prod))
    monkeypatch.delenv("S3_PREFIX", raising=False)

    assert env_file() == prod
    assert Settings(_env_file=env_file()).s3_prefix == "prod/"


def test_missing_named_env_file_never_falls_back_to_dotenv(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from invest_ai.config import env_file

    monkeypatch.setenv("INVEST_AI_ENV_FILE", str(tmp_path / "nope.env"))

    with pytest.raises(MissingSettingError, match="does not exist"):
        env_file()
