# CLAUDE.md

## Project

invest-ai: a proof-of-concept US stock research tool. A user enters a name or ticker. The tool ingests SEC filings and market data, runs sector-appropriate valuations with ranges, and writes cited LLM research. It is a portfolio project, deployed as an access-code-protected Streamlit demo.

**The source of truth is `docs/SPEC.md`.** Read the relevant sections before starting any task. If the spec is ambiguous, contradicts itself, or something in it looks wrong, stop and ask. Do not guess, and do not silently deviate.

## How we work

- Build one milestone at a time, in the order in SPEC.md "Build order for Claude Code". Only start the milestone I name.
- A milestone is done only when its "Done when" check passes. Show me the test output.
- Before writing code for a milestone, give me a short plan (files to create or change, key decisions) and wait for my go-ahead.
- Write tests first for anything in `src/invest_ai/valuation/`. The golden test values in SPEC.md are fixed. If a test fails, fix the code, never the expected value. If you believe an expected value is wrong, tell me why.
- Keep changes small and focused. Do not refactor unrelated code.
- Do not add dependencies beyond those in `pyproject.toml` without asking.

## Environment

- Windows, PowerShell. Python 3.12+ in a venv at `.venv`.
- Packaging is pip + venv with `pyproject.toml` (setuptools). Do not use uv, Poetry or pipenv.
- Install: `pip install -e ".[dev]"`
- No Docker on this machine. Do not create `docker-compose.yml` or Dockerfiles, and do not suggest Docker.
- Database: PostgreSQL 17 on Neon. Local work uses the `dev` branch (`DATABASE_URL`); integration tests use the `test` branch (`TEST_DATABASE_URL`); the deployed app uses `production`. CI uses a Postgres service container on GitHub's runners. Never use SQLite.
- Tests must refuse to run if `TEST_DATABASE_URL` is missing or equal to `DATABASE_URL`.
- Connect with `sslmode=require` and `pool_pre_ping=True`, and retry the first connection (Neon pauses idle databases). Alembic uses the direct, non-pooled connection string.
- Files go to a real AWS S3 bucket (config: `S3_BUCKET`, `S3_PREFIX`). Tests use moto and must never touch the real bucket.

## Commands

- Tests: `pytest` (unit only: `pytest tests/unit`)
- Lint and format: `ruff check .` and `ruff format .`
- Types: `mypy src` (`--strict` for `src/invest_ai/valuation`)
- Migrations: `alembic revision --autogenerate -m "<msg>"`, then `alembic upgrade head`

Run ruff, mypy and pytest before saying a task is finished.

## Code rules

- Layout: `src/invest_ai/` with the modules listed in SPEC.md "Architecture and tech stack".
- Valuation code is pure functions: dataclasses in, dataclasses out, no network, database or file access. All I/O lives in `sources/`, `ingestion/`, `storage/` and `db/`.
- Type hints everywhere; small functions; dataclasses or pydantic models for structured data.
- A method that can't run returns `status="not_applicable"` with a readable `reason`. It never returns a made-up number.
- Every assumption that ends up in a valuation records where it came from (FRED, computed, default, user override).
- Settings come only from environment variables (`.env` locally, Streamlit secrets when deployed), loaded through `config.py`.

## Guardrails

- Never commit secrets. `.env` is gitignored. Never print API keys or put them in logs, tests or fixtures.
- Unit tests make no network calls. Record fixtures once with `scripts/record_fixtures.py`; tests read from `tests/fixtures/`.
- SEC requests always send the `SEC_USER_AGENT` header and stay at or below 10 requests/second.
- LLM calls: default model `claude-haiku-5-5`, temperature 0, structured output via tool use. Cache every result in `research_outputs`. Respect the daily spend cap.
- The LLM never does valuation maths and never gives buy/sell/hold opinions. Every factual claim needs a verified citation.
- Do not run commands that delete data, drop tables, or touch the Neon `production` branch or the `prod/` S3 prefix unless I ask in this session.
- Every user-facing output includes: "For educational purposes only. Not investment advice."
