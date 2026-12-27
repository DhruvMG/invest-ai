# invest-ai

A proof-of-concept US stock research tool. Enter a company name or ticker and it:

1. pulls the company's SEC filings and XBRL financials, plus prices and the 10-year Treasury yield;
2. picks valuation methods that suit the company (a bank is not valued like a software firm) and shows each one as a low / base / high range, never a single price target;
3. writes research with an LLM (business profile, peer set, risk-factor changes, management themes), where every claim quotes a filing and each quote is checked against the filing text.

> For educational purposes only. Not investment advice.

The demo companies are Apple (AAPL), Coca-Cola (KO), JPMorgan Chase (JPM), NVIDIA (NVDA) and Anthropic (ANT). Between them they cover the general DCF path, a dividend payer valued with DCF and DDM side by side, a high-growth company where the reverse DCF matters most, the bank path, and a newly listed company with limited history.

## Architecture

Four modules share one Postgres database and one S3 bucket. Each runs alone from the CLI, which keeps it testable.

```
            Free data (SEC, Yahoo, FRED)                Anthropic API
                        |                                    |
                        v                                    v
 [1. Resolve] ---> [2. Ingest] ---> [3. Value] ---> [4. Research]
       |                |                |                |
       v                v                v                v
 +--------------------------------------------------------------+
 | Postgres (Neon): companies, financials, valuations, LLM cache|
 | AWS S3: raw filings and extracted text                       |
 +--------------------------------------------------------------+
```

| Folder | What it does |
| --- | --- |
| `src/invest_ai/sources/` | SEC EDGAR (rate-limited, at most 10 requests a second), Yahoo Finance with Tiingo as the fallback, FRED |
| `src/invest_ai/ingestion/` | Ticker resolution, freshness rules, filings and section splitting, ingestion jobs |
| `src/invest_ai/financials/` | Maps XBRL tags to canonical line items, with fallbacks and period rules |
| `src/invest_ai/valuation/` | Pure functions: routing, WACC, DCF, reverse DCF, multiples, DDM, justified P/B, scenarios |
| `src/invest_ai/research/` | LLM tasks, citation checking, peer pipeline, cache, spend tracking |
| `src/invest_ai/presentation/` | What the report and the app show: data loading, Markdown, charts |
| `app/streamlit_app.py` | The Streamlit demo |

## Setup (Windows, PowerShell)

You need Python 3.12 or later, a Neon Postgres project (`dev` and `test` branches), an S3 bucket, a FRED API key and an Anthropic API key. A free Tiingo API key is optional locally, but needed for the deployed app, because Yahoo often refuses cloud servers.

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -e ".[dev]"
Copy-Item .env.example .env   # then fill it in; never commit .env
invest-ai db upgrade          # or: alembic upgrade head
```

`.env.example` explains each setting. `SEC_USER_AGENT` must contain your name and email (SEC requires it), and `APP_ACCESS_CODE` is the code the app asks for before it loads a new ticker or runs research.

## Using it

```powershell
invest-ai resolve "coca cola"         # top matches with CIK
invest-ai ingest KO                   # filings, financials, price; cached data is reused
invest-ai value KO --erp 0.055        # every applicable method, with optional overrides
invest-ai research KO                 # LLM research; prints citation rates and cost
invest-ai report KO --out KO.md       # all of the above, as a Markdown report
invest-ai report KO --stored          # the report from stored data only (no fetching or LLM calls)
streamlit run app/streamlit_app.py    # the web app
```

`value` also takes `--ke` (cost of equity, replacing the ERP build-up), `--gT` (terminal growth), `--growth-adj` and `--margin-mult`. `research` takes `--only peers` and `--batch` (the Message Batches API, half price).

In the app, the companies already loaded can be browsed without a code. The sidebar sliders re-run the valuation instantly and save nothing. Loading a new ticker or running research needs the access code, and stops at the daily LLM budget (`LLM_DAILY_BUDGET_USD`).

## Tests

```powershell
pytest tests/unit        # offline: no network, no database
pytest                   # also integration tests on the Neon test branch (TEST_DATABASE_URL)
ruff check . ; ruff format --check . ; mypy src ; mypy --strict src/invest_ai/valuation
```

- The valuation maths is checked against hand-computed golden values to the cent.
- SEC, Yahoo and FRED responses are saved fixtures (`scripts/record_fixtures.py` records them); S3 is mocked with moto; LLM tests use a fake backend.
- Integration tests refuse to run if `TEST_DATABASE_URL` is missing or equal to `DATABASE_URL`, and each test is rolled back.
- GitHub Actions runs everything against a Postgres service container, with no API keys.

## Deploying

The demo runs on Streamlit Community Cloud, with the Neon `production` branch and the `prod/` prefix of the S3 bucket.

1. **Production settings file.** Copy `.env.example` to `.env.production` (gitignored) and fill in the production values: the Neon `production` direct connection string, `S3_PREFIX=prod/`, and the production IAM user's keys. Point commands at it for the current PowerShell session:

   ```powershell
   $env:INVEST_AI_ENV_FILE = ".env.production"
   ```

   Every command that reads or writes data prints its target first (database host, bucket and prefix), so check that line. A named file that doesn't exist is an error; it never falls back to `.env`.
2. **Migrations:** `invest-ai db upgrade`. Migrations never run when the app starts.
3. **Pre-load the demo companies:** `invest-ai ingest TICKER`, then `invest-ai research TICKER --batch` (half price) for AAPL, KO, JPM, NVDA and ANT. `invest-ai spend` shows what each cost.
4. **Back to dev:** `Remove-Item Env:INVEST_AI_ENV_FILE`.
5. **Streamlit Community Cloud:** create an app from this repository, branch `master`, main file `app/streamlit_app.py`, Python 3.12 or later. `requirements.txt` installs the package from `pyproject.toml`.
6. **Secrets:** paste `.streamlit/secrets.toml.example` into the app's Secrets settings, with the production values filled in. The app copies them into the environment at start-up. Also set a spend limit in the Anthropic Console.
7. **Smoke test:** open each demo company without a code, then load one new ticker with the access code.

## Design decisions

- **Ranges, not targets.** Each method gives low / base / high values and they are shown side by side, never averaged. When the methods disagree by more than 2x, the app says so.
- **Methods follow the company type.** The SIC code and data-quality checks decide what runs: banks get justified P/B, DDM and peer P/B and P/E, with no DCF; REITs and shells get nothing; negative cash flow drops the DCF but keeps the reverse DCF. A method that can't run says why, and never shows a made-up number.
- **Every assumption has a source.** FRED, computed, default or user override, shown in a table next to the result.
- **The LLM never does the maths or gives opinions.** Valuation is pure Python. The LLM writes descriptive research only, using forced tool calls for structured output. Every claim must quote a filing; quotes are matched against the stored filing text, and claims that fail are dropped. Below 80% verified, the output is re-run once, then marked "partially verified".
- **The explainer is checked too.** Numbers in the LLM's plain-English summary of the valuation must match the results, and an explanation written for different numbers is hidden.
- **Peers are grounded.** Candidates come from the company's own 10-K, its SIC code and full-text search. The LLM may only rank candidates, never add new ones, and peers without usable XBRL financials are dropped with a reason.
- **Data gaps are handled explicitly.** XBRL tag fallbacks are ordered and tested. Stale values are left out with a warning rather than used silently. Missing EPS is computed from net income, and "no debt" counts as zero only when the latest 10-K's balance sheet shows none.
- **Costs are capped.** Claude Haiku 5.5, every LLM result cached in Postgres, every call logged with its token cost, and a daily spend cap. A typical new company costs $0.02 to $0.05.
- **Same storage everywhere.** Postgres (Neon) and S3 locally, in tests and when deployed; no SQLite, no local-file fallbacks.

## Limitations

- Growth assumptions come from history only. There are no analyst estimates, so the base case is an extrapolation.
- Trailing multiples only; no forward P/E or forward EV/EBITDA.
- Operating leases, pensions and minority interests are not adjusted for in net debt.
- Book debt is used in WACC, not market value of debt.
- SIC codes are coarse and sometimes outdated, so company type can be wrong for conglomerates.
- yfinance is unofficial and for personal use. It can break without notice; caching softens this.
- No earnings-call Q\&A; earnings press releases are the substitute.
- REITs, ADRs and foreign private issuers are out of scope.
- Yahoo often throttles or refuses cloud servers, so the deployed app relies on Tiingo as the fallback. Tiingo’s free plan is for personal use and allows about 50 requests an hour and 500 tickers a month; past that, the app shows a stored price with its date, or, for a new ticker with no price, says it can’t be valued yet. Load new tickers with the command-line tool if that happens.
- Tiingo has no shares outstanding, so when Yahoo is down the last fallback for the share count (after SEC filings) is missing.
- The free hosting sleeps after 12 hours without visits; the first visit after that is slow.
- Haiku 5.5 is the cheapest model, not the strongest. The citation check catches unsupported claims, but summaries may be less nuanced than a larger model’s.
- Local development uses a cloud database (Neon), so it needs internet, and each query has some network latency.
- The database and S3 bucket are in Singapore (`ap-southeast-1`) while Streamlit Community Cloud runs in the US, so the deployed app pays cross-Pacific latency on every query.
