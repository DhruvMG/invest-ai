# US stock research tool: technical spec

Dec 19, 2026 · @Dhruv

## Overview and scope

A proof-of-concept Python tool that takes a US stock name or ticker and returns sector-appropriate valuations with ranges plus grounded, cited LLM research on the company and its peers. It is a portfolio project: free data, the cheapest workable hosting and LLM, deployed as an access-code-protected demo, no investment advice.

**User flow**

1. The user enters a company name or ticker. The tool shows the top matches (ticker, name, exchange) and the user confirms one.
2. The tool checks the database. Any data older than its freshness rule is re-fetched from SEC EDGAR, yfinance (Tiingo when Yahoo fails) and FRED. Raw filings go to the S3 bucket.
3. The valuation engine picks the methods that fit the company’s type and data quality, then computes low/base/high values, scenarios and a reverse DCF.
4. The LLM research module writes a business profile, a grounded peer set, risk-factor changes and management themes. Every claim cites a filing and section.

**In scope:** US SEC filers with XBRL financials, common stock only.

**Out of scope for v1:** non-US markets, REITs, ADRs and foreign private issuers (20-F filers), earnings-call transcripts, analyst estimates and forward multiples, user accounts, buy/sell/hold verdicts.

Every output screen and report carries the line: “For educational purposes only. Not investment advice.”

## Architecture and tech stack

The system is a pipeline of four modules: resolve, ingest, value, research. They share one database and one object store. Each module can run alone from the CLI, which keeps it testable.

```
            Free data (SEC, Yahoo, FRED)                Anthropic API
                        |                                    |
                        v                                    v
 [1. Resolve] ---> [2. Ingest] ---> [3. Value] ---> [4. Research]
       |                |                |                |
       v                v                v                v
 +--------------------------------------------------------------+
 | Shared storage                                               |
 | Postgres (Neon): companies, financials, valuations, LLM cache|
 | AWS S3: raw filings and extracted text                       |
 +--------------------------------------------------------------+
```

Only Ingest talks to the free data sources and only Research talks to the LLM; Value is pure computation over stored data.

| Layer | Choice | Why |
| --- | --- | --- |
| Language | Python 3.12+ | Your base language; type hints throughout |
| Packaging | pip + venv, `pyproject.toml` (setuptools); install with `pip install -e ".[dev]"` | Standard tools, nothing extra to install. Do not use uv, Poetry or pipenv |
| Database | PostgreSQL 17 on Neon (managed Postgres): `dev` and `test` branches for local work, `production` for the deployed app; a Postgres service container in CI. No Docker | Same engine in every environment; JSONB for raw payloads. No SQLite |
| ORM + migrations | SQLAlchemy 2.0 + Alembic | Standard, typed, versioned schema |
| Object storage | One private AWS S3 bucket in every environment; moto in tests | Real cloud storage from day one; tests stay offline |
| HTTP | httpx, with retries and rate limiting | SEC asks for at most 10 requests/second |
| Market data | yfinance; Tiingo as the fallback | Price, price history, dividends. Tiingo (free key) answers when Yahoo refuses, which it often does from cloud servers |
| Config | pydantic-settings; `.env` locally, Streamlit secrets when deployed | Typed settings, no secrets in code or git |
| Numerics | pandas, numpy, scipy (root-finding) | Reverse DCF solve, peer statistics |
| LLM | Anthropic API, Claude Haiku 5.5 (`claude-haiku-5-5`), structured output via tool use | Cheapest current Claude model; model set per task in config |
| CLI | Typer + Rich | Clean command-line demo |
| UI and hosting | Streamlit + Plotly on Streamlit Community Cloud | Free hosting, deploys from GitHub |
| Quality | pytest, ruff, mypy, pre-commit | Visible engineering discipline |

**Project layout**

```
invest-ai/
  pyproject.toml
  alembic.ini
  .env.example
  alembic/                  # migrations
  src/invest_ai/
    config.py
    db/                     # models.py, session.py, repositories.py
    storage/                # s3.py (the only backend)
    sources/                # sec_edgar.py, xbrl_facts.py, yahoo.py, fred.py
    ingestion/              # resolver.py, freshness.py, service.py, text_extract.py
    financials/             # xbrl_mapping.py, normalized.py (canonical line items)
    valuation/              # routing.py, wacc.py, dcf.py, reverse_dcf.py,
                            # multiples.py, ddm.py, justified_pb.py, scenarios.py, engine.py
    research/               # llm.py, sections.py, profile.py, peers.py,
                            # risk_diff.py, mgmt_themes.py, citations.py
    cli.py
  app/streamlit_app.py
  tests/
    unit/  integration/  fixtures/   # saved SEC/Yahoo JSON for offline tests
```

**Rule for Claude Code:** valuation code is pure functions. They take dataclasses in and return dataclasses out, with no network or DB calls. All I/O lives in `sources/`, `ingestion/` and `db/`.

## Data sources and ingestion

SEC EDGAR is the source of truth for company identity, financials and documents. yfinance supplies only market data, with Tiingo as the fallback when a Yahoo call fails. FRED supplies the risk-free rate. Everything is free.

| Data | Source | Endpoint / call |
| --- | --- | --- |
| Ticker → CIK, name | SEC | `https://www.sec.gov/files/company_tickers.json` |
| SIC code, filing index | SEC | `https://data.sec.gov/submissions/CIK{cik:010d}.json` |
| Financial statements | SEC XBRL | `https://data.sec.gov/api/xbrl/companyfacts/CIK{cik:010d}.json` |
| Filing documents | SEC Archives | `https://www.sec.gov/Archives/edgar/data/{cik}/{accession_no_dashes}/{primary_doc}` |
| Who names this company as a competitor | EDGAR full-text search | `efts.sec.gov` full-text search API (check the current parameters before building) |
| Price, 5y monthly prices, dividends | yfinance | `Ticker.history()`, `Ticker.dividends` |
| Price, history, dividends (fallback) | Tiingo | `https://api.tiingo.com/tiingo/daily/{ticker}/prices`: the latest daily row for the price; daily rows from a start date for monthly adjusted closes (`adjClose`) and dividends (`divCash`). Free API key, sent in a header. Used only when Yahoo fails; no shares outstanding |
| S&P 500 proxy for beta | yfinance, else Tiingo | `SPY` monthly history, stored once and shared by every company |
| 10-year Treasury yield | FRED | series `DGS10`, free API key |

**SEC rules the code must follow**

- Send a `User-Agent` header with a name and email (from config) on every request.
- Stay at or below 10 requests/second. Use a shared token-bucket limiter.
- Retry 429 and 5xx responses with exponential backoff, at most 3 attempts.

**Name/ticker resolution**

1. If the input matches a ticker in `company_tickers.json` exactly (case-insensitive), return it.
2. Otherwise fuzzy-match the input against company titles (rapidfuzz) and return the top 5 with scores.
3. The caller (CLI/UI) must confirm one. The resolver never silently picks a fuzzy match.
4. Cache `company_tickers.json` locally for 24 hours.

**Freshness rules**

Ingestion asks “is this fresh enough?”, not “do we have it?”. Each data type has its own time-to-live (TTL), and a `--refresh` flag forces a re-fetch.

| Data | TTL | Refresh trigger |
| --- | --- | --- |
| Price | 1 day | Any request after the TTL |
| Price history / beta | 7 days | Any request after the TTL. SPY’s history is shared by all companies; peers get no price history (their beta is not used) |
| Risk-free rate | 1 day | Any request after the TTL |
| XBRL financials | 7 days | A new 10-K/10-Q appears in the submissions index |
| Filing list | 1 day | Any request after the TTL |
| Filing documents | Never (filings don’t change) | Only new accession numbers are downloaded |
| LLM outputs | Never | Keyed by document hash + prompt version + model |

**Documents to ingest per company**

- The last 2 10-Ks (needed for the risk-factor comparison).
- The last 4 10-Qs.
- 8-Ks with Item 2.02 (results of operations) from the last 4 quarters. Download Exhibit 99.1 (the earnings press release) as the transcript substitute.

**Recently listed companies** (no 10-K yet, e.g. Anthropic, listed on Nasdaq in November 2026): ingest the S-1 registration statement, the final prospectus (424B4) and any 10-Qs filed since listing. Use the prospectus’s Risk Factors and MD&A sections in place of 10-K Items 1A and 7, and its Business section in place of Item 1. Don’t parse financial tables out of the S-1. If XBRL company facts hold fewer than 3 fiscal years, routing’s limited-history rule applies.

**Text extraction:** parse HTML with BeautifulSoup and drop XBRL inline tags and tables of numbers. Split 10-K/10-Q text into sections by Item heading (Item 1, 1A, 7, 7A) with regex plus fallbacks. Store the section offsets so citations can point to a section.

**Ingestion runs as a job.** `ingest(ticker)` writes a row to `ingestion_jobs` with status (`queued` → `running` → `done` / `failed`) and the step it’s on. The UI polls that status. A thread pool is fine for the POC; no Celery. Each running job updates a heartbeat timestamp every 30 seconds. On app start, any job still `running` with no heartbeat for 5 minutes is marked `failed`, because the hosted app can restart or sleep mid-job.

## Data model and document storage

Postgres holds metadata, normalised financials and results. The object store holds raw files and extracted text. Raw API payloads are kept as well, so normalisation can be re-run without re-fetching.

| Table | Key columns | Notes |
| --- | --- | --- |
| `companies` | id, ticker (unique), cik (unique), name, exchange, sic, sic\_description, fiscal\_year\_end | Identity from SEC |
| `market_snapshots` | company\_id, as\_of, price, price\_source, shares\_outstanding, market\_cap, beta\_raw, beta\_adjusted | One row per fetch, so history is kept. price\_source is yahoo or tiingo |
| `raw_payloads` | company\_id, source, fetched\_at, storage\_uri, sha256 | companyfacts / submissions / price-history JSON stored as files. company\_id is empty for shared data (SPY’s history) |
| `financial_facts` | company\_id, line\_item, period\_start, period\_end, fiscal\_year, fiscal\_period, form, value, unit, xbrl\_tag, accession | Canonical line items, one value per period |
| `documents` | company\_id, accession (unique), form, filed\_at, period\_of\_report, item\_codes, storage\_uri, text\_uri, sha256, sections (JSONB offsets) | 10-K, 10-Q, 8-K Ex 99.1 |
| `valuation_runs` | company\_id, created\_at, company\_type, assumptions (JSONB), results (JSONB), code\_version | Every run is reproducible |
| `research_outputs` | company\_id, kind, input\_hash, prompt\_version, model, output (JSONB), citations\_valid, created\_at | Cache key = kind + input\_hash + prompt\_version + model |
| `llm_calls` | company\_id, task, model, request\_hash, input/output/cache tokens, batch, cost\_usd, response (JSONB), created\_at | One row per LLM request: spend for the daily cap, and the response so an interrupted or batched run resumes |
| `peers` | company\_id, peer\_company\_id, source (10-K / SIC / full-text / LLM), evidence, rank, validated | Feeds the multiples method |
| `ingestion_jobs` | id, company\_id, status, step, error, started\_at, finished\_at | Polled by the UI |
| `risk_free_rates` | series, observation\_date (unique together), value, fetched\_at | One FRED DGS10 observation per date, so a valuation can use the rate for its own date |

**Object store key layout**

```
raw/{cik}/companyfacts/{fetched_at}.json
filings/{cik}/{form}/{accession}/{primary_doc}
text/{cik}/{accession}.txt
```

**S3 bucket setup** (one bucket for the project; separate `dev/` and `prod/` key prefixes, set by config)

- Block all public access, and turn on default encryption (SSE-S3).
- Put the bucket in the same AWS region as the Neon database.
- Create a dedicated IAM user for the app, with an access key and a policy limited to this bucket: `s3:GetObject`, `s3:PutObject` and `s3:ListBucket`. No `s3:DeleteObject`, and no other buckets. Streamlit Community Cloud can’t use IAM roles, so an access key stored in its secrets is the practical option.
- Never use your AWS root account keys.
- Set an AWS Budgets alert (e.g. at $5/month) so unexpected costs show up early.
- Code reads the bucket name and prefix from config. Tests use moto, so they never touch the real bucket.

**Neon setup** (one project, created before milestone 1)

- Region: AWS Asia Pacific (Singapore), `ap-southeast-1`, because development happens in Singapore. Put the S3 bucket in the same region. The SEC and Streamlit Community Cloud are in the US, so ingestion and the deployed app add some network latency per query; that’s acceptable for a POC.
- Three branches: `production` (the deployed app only), `dev` (local development, `DATABASE_URL`) and `test` (local integration tests, `TEST_DATABASE_URL`). Reset `test` from its parent in the Neon console whenever it gets messy.
- Connection strings use `postgresql+psycopg://` and `sslmode=require`. Alembic uses the direct (non-pooled) connection string.
- The app and tests connect with `pool_pre_ping=True` and retry the first connection, because Neon pauses idle databases and takes a moment to wake.
- Tests refuse to run if `TEST_DATABASE_URL` is missing or equals `DATABASE_URL`, so they can never wipe dev or production data.
- All branches share the project’s free compute allowance. Unit tests don’t touch the database, so most test runs cost nothing.

**XBRL normalisation (`financials/xbrl_mapping.py`)**

Each canonical line item maps to an ordered list of us-gaap tags. Use the first tag that has data for the period and record which tag was used. These lists are a starting point. Extend them with tests as new companies fail.

| Canonical item | Tags, in priority order |
| --- | --- |
| revenue | Revenues, RevenueFromContractWithCustomerExcludingAssessedTax, SalesRevenueNet, RevenueFromContractWithCustomerIncludingAssessedTax |
| operating\_income | OperatingIncomeLoss |
| net\_income | NetIncomeLoss, NetIncomeLossAvailableToCommonStockholdersBasic, ProfitLoss (includes minority interests; last resort) |
| pretax\_income | IncomeLossFromContinuingOperationsBeforeIncomeTaxesExtraordinaryItemsNoncontrollingInterest, IncomeLossFromContinuingOperationsBeforeIncomeTaxesMinorityInterestAndIncomeLossFromEquityMethodInvestments |
| income\_tax | IncomeTaxExpenseBenefit |
| interest\_expense | InterestExpense, InterestExpenseNonoperating, InterestExpenseDebt |
| d\_and\_a | DepreciationDepletionAndAmortization, DepreciationAndAmortization, DepreciationAmortizationAndAccretionNet, Depreciation + AmortizationOfIntangibleAssets (summed; both must come from the same filing and period) |
| cfo | NetCashProvidedByUsedInOperatingActivities |
| capex | PaymentsToAcquirePropertyPlantAndEquipment, PaymentsToAcquireProductiveAssets |
| sbc | ShareBasedCompensation, AllocatedShareBasedCompensationExpense |
| cash | CashAndCashEquivalentsAtCarryingValue, CashCashEquivalentsRestrictedCashAndRestrictedCashEquivalents |
| st\_investments | ShortTermInvestments, MarketableSecuritiesCurrent, AvailableForSaleSecuritiesDebtSecuritiesCurrent |
| total\_debt | LongTermDebt (or LongTermDebtNoncurrent + LongTermDebtCurrent), plus ShortTermBorrowings, CommercialPaper |
| equity | StockholdersEquity |
| diluted\_shares | WeightedAverageNumberOfDilutedSharesOutstanding; fallback dei:EntityCommonStockSharesOutstanding, only if dated within 120 days of the latest period (otherwise left out with a warning, and the valuation uses Yahoo shares outstanding) |
| eps\_diluted | EarningsPerShareDiluted |
| dps | CommonStockDividendsPerShareDeclared, CommonStockDividendsPerShareCashPaid |

**Derived:** EBITDA = operating\_income + d\_and\_a. FCF = cfo − capex − sbc. Net debt = total\_debt − cash − st\_investments.

**No debt:** if no current total\_debt value exists, total debt counts as 0 only when the latest 10-K has a balance sheet (stockholders’ equity at its year end) and no borrowing-like us-gaap tag, mapped or not, has a positive balance at or after that year end in any filing. Borrowing-like means the name contains Debt, Borrowing, NotesPayable, CommercialPaper, LoansPayable, SeniorNotes or LineOfCredit, and not Securities, Investment, Capacity, InterestRate, Receivable or Asset (so convertible notes block it; debt securities held and unused credit lines do not). The zero is recorded with the note “no debt on the 10-K balance sheet for FY ending …; treated as 0”. Otherwise total debt stays unavailable.

**Period rules**

- The same value appears in many filings. Keep the most recently filed value for each (tag, period\_start, period\_end), which picks up restatements.
- Annual = duration of 350–380 days from a 10-K. Quarterly = duration of 80–100 days.
- Fiscal Q4 flow values are often not reported separately. Derive them as FY − (Q1 + Q2 + Q3).
- TTM (trailing twelve months) = sum of the last 4 quarters for flows; latest value for balance-sheet items.
- Use only USD values; flag and skip other units.

## Valuation routing rules

Routing decides which methods run before any maths happens. It has two stages: company type from the SIC code, then data-quality checks. Every method that doesn’t run returns `status = "not_applicable"` with a human-readable `reason`. It never returns a number.

**Stage 1: company type from SIC**

| Company type | SIC codes | Methods allowed |
| --- | --- | --- |
| `bank` | 6020, 6021, 6022, 6029, 6035, 6036 | Justified P/B, DDM, peer P/B, peer P/E |
| `insurer` | 6311, 6321, 6331, 6351, 6361, 6399 | Justified P/B, DDM, peer P/B, peer P/E |
| `reit` | 6798 | None in v1. Return “REITs are valued on FFO, which isn’t in XBRL; out of scope for v1.” |
| `shell` | 6770 | None. Return “Blank-check company; no operating business to value.” |
| `utility` | 4911, 4922, 4923, 4924, 4931, 4932, 4939, 4941, 4991 | DCF, reverse DCF, DDM, peer EV/EBITDA, peer P/E |
| `general` | Everything else | DCF, reverse DCF, peer multiples, DDM if eligible |

Keep the SIC lists in one config module so they can be edited and tested.

**Stage 2: data-quality checks** (run in this order, on annual data)

| Check | Condition | Effect |
| --- | --- | --- |
| History | Fewer than 3 fiscal years of revenue and cash-flow data | Skip DCF and DDM; multiples only. Flag “limited history” |
| Negative FCF | FCF < 0 in 2 or more of the last 3 years | Skip DCF. Keep reverse DCF (solved on revenue growth at a target margin; see below). Use peer EV/Sales. Flag “pre-profit / speculative” |
| Negative earnings | TTM net income ≤ 0 | Skip peer P/E |
| Negative EBITDA | TTM EBITDA ≤ 0 | Skip peer EV/EBITDA; use EV/Sales |
| Negative equity | Latest equity ≤ 0 | Skip P/B and justified P/B. Reason: “negative book value, often from large buybacks” |
| DDM eligibility | Dividends paid in each of the last 5 fiscal years AND payout ratio (DPS ÷ diluted EPS, 3-year average) between 30% and 100% | Otherwise skip DDM |
| Peer count | Fewer than 4 peers with a valid value for a multiple | That multiple returns “insufficient peers” |
| Terminal-value share | Terminal value > 75% of DCF enterprise value | Keep the DCF but add a warning |

**Output of routing:** a `RoutingDecision` dataclass listing company type, the methods to run, the skipped methods with reasons, and the flags. It is saved inside `valuation_runs.results` so the UI and the LLM explanation can use it.

## Valuation methods, formulas and defaults

There are five methods, all pure functions of a `CompanyInputs` dataclass and an `Assumptions` dataclass. Every default below lives in config and can be overridden per run. All rates are decimals (0.05 = 5%).

### Default assumptions

| Assumption | Default | Rule |
| --- | --- | --- |
| Risk-free rate (rf) | Latest FRED DGS10 | Fallback 0.042 if FRED fails; log a warning |
| Equity risk premium (ERP) | 0.050 | Config |
| Beta window | 60 monthly returns vs SPY | Minimum 36; else beta = 1.0 with a flag |
| Beta adjustment | Blume: 0.67 × raw + 0.33 | Then clamp to \[0.5, 2.5\] |
| Pre-tax cost of debt (Kd) | Interest expense ÷ average total debt | Clamp to \[rf, rf + 0.08\]; fallback rf + 0.02 |
| Tax rate (t) | Income tax ÷ pretax income, 3-year average | Clamp to \[0.10, 0.30\]; fallback 0.21 if pretax ≤ 0 |
| Starting growth (g1) | Revenue CAGR over 5 years (3 if fewer available) | Clamp to \[−0.10, 0.25\] |
| Terminal growth (gT) | 0.025 | Must be ≤ rf |
| Projection horizon | 10 years | Linear fade from g1 to gT |
| Minimum spread | WACC − gT ≥ 0.01, Ke − g ≥ 0.01 | Otherwise raise `InvalidAssumptions` |

### 1. Cost of capital

```latex
K_e = r_f + \beta_{adj} \cdot ERP \qquad \beta_{adj} = 0.67\,\beta_{raw} + 0.33 \qquad \beta_{raw} = \frac{\mathrm{Cov}(r_i, r_m)}{\mathrm{Var}(r_m)}
```

```latex
WACC = \frac{E}{D+E} K_e + \frac{D}{D+E} K_d (1 - t)
```

E = market cap (price × diluted shares). D = book total debt. Returns are simple monthly returns from adjusted closes.

The user can set Ke directly (the required return on equity) instead of building it from ERP. The override then replaces rf + β × ERP everywhere: the DDM and justified P/B discount at it, and WACC is recomputed from it. ERP is not used while Ke is overridden, and Ke must exceed terminal growth by the minimum spread.

### 2. DCF (free cash flow to the firm)

Project revenue and a margin, not FCF directly.

- R0 = latest fiscal-year revenue.
- FCFF margin m = 3-year sum of (cfo − capex − sbc + interest\_expense × (1 − t)) ÷ 3-year sum of revenue. Adding back after-tax interest turns cash flow after interest into cash flow to the firm. Deducting SBC treats stock pay as a real cost.
- Growth in year t fades linearly from g1 to gT:

```latex
g_t = g_1 + (g_T - g_1)\frac{t-1}{9}, \quad t = 1..10 \qquad R_t = R_{t-1}(1+g_t) \qquad FCFF_t = m \cdot R_t
```

```latex
EV = \sum_{t=1}^{10} \frac{FCFF_t}{(1+WACC)^t} + \frac{FCFF_{10}(1+g_T)}{(WACC - g_T)(1+WACC)^{10}}
```

```latex
\text{Value per share} = \frac{EV - \text{net debt}}{\text{diluted shares}}
```

Use end-of-year discounting in v1 (mid-year convention is a later option). Output: value per share, EV, PV of the explicit period, PV of terminal value, terminal-value share of EV, and the full year-by-year table.

### 3. Reverse DCF

Solve for the g1 that makes DCF value per share equal the current price, holding m, WACC and gT fixed. Use `scipy.optimize.brentq` on the bracket \[−0.20, 0.60\]. If there is no root in the bracket, report “implied growth below −20%” or “above 60%”.

For pre-profit companies (negative FCF), the margin fades linearly from the current margin to a target margin by year 10. The target is the median peer FCFF margin, or 0.10 if there are no valid peers. State the target in the output.

Output: implied g1, implied 10-year revenue CAGR, and the company’s actual 5-year revenue CAGR for comparison.

### 4. Peer multiples (trailing only)

- EV = market cap + net debt. TTM values for flows; latest balance sheet for equity.
- Diluted EPS (TTM) is the reported value. If it is missing or stale, it is computed as TTM net income ÷ diluted shares (XBRL, else Yahoo shares outstanding), for the company and for each peer, and the source records "computed".
- For each multiple, collect peer values. Drop values ≤ 0 and values outside \[Q1 − 1.5×IQR, Q3 + 1.5×IQR\]. Require at least 4 remaining.
- Low / base / high = 25th / 50th / 75th percentile of peer multiples, each converted to a price:

| Multiple | Used for | Implied price |
| --- | --- | --- |
| P/E | Profitable companies, financials | M × diluted EPS (TTM) |
| EV/EBITDA | Profitable non-financials | (M × EBITDA − net debt) ÷ diluted shares |
| EV/Sales | Unprofitable non-financials | (M × revenue − net debt) ÷ diluted shares |
| P/B | Banks, insurers | M × book value per share |

The output lists every peer’s multiple so the user can see what drove the result.

### 5. Dividend discount model (two-stage)

- D0 = latest fiscal-year DPS. r = Ke.
- Stage 1, years 1–5: gs = 5-year DPS CAGR, clamped to \[0, 0.10\].
- Stage 2: gL = min(ROE\_avg × (1 − payout\_avg), gT), using 3-year averages.

```latex
P_0 = \sum_{t=1}^{5} \frac{D_0(1+g_s)^t}{(1+r)^t} + \frac{D_0(1+g_s)^5(1+g_L)}{(r - g_L)(1+r)^5}
```

### 6. Justified P/B (banks and insurers)

- ROE\_avg = average of net income ÷ average equity over 3–5 years.
- g = min(ROE\_avg × (1 − payout\_avg), gT).

```latex
\left(\frac{P}{B}\right)^{*} = \frac{ROE_{avg} - g}{K_e - g} \qquad P_0 = \left(\frac{P}{B}\right)^{*} \times BVPS
```

A bank earning below its cost of equity correctly gets a justified P/B below 1.

### Not included, and why

- **Graham number:** too crude to add information.
- **PEG and forward multiples:** need analyst estimates, which aren’t free.
- **Sum-of-the-parts:** XBRL segment data is inconsistent.
- **Monte Carlo over assumptions:** good v2 stretch goal.

## Ranges, scenarios and presentation

Each method returns a low / base / high value per share. The methods are shown side by side on a football-field chart and are never averaged into a single price target.

**How each method’s range is defined**

| Method | Low | Base | High |
| --- | --- | --- | --- |
| DCF | Bear scenario | Base scenario | Bull scenario |
| Reverse DCF | — (single number: implied growth) | — | — |
| Peer multiples | Peer 25th percentile | Peer median | Peer 75th percentile |
| DDM | r + 0.01, gL − 0.005 | Defaults | r − 0.01, gL + 0.005 (gL capped at gT) |
| Justified P/B | ROE − 0.02, Ke + 0.01 | Defaults | ROE + 0.02, Ke − 0.01 |

**DCF scenarios** (all inputs move together, in a consistent direction)

| Input | Bear | Base | Bull |
| --- | --- | --- | --- |
| Starting growth g1 | g1 − 0.05 (floor −0.10) | g1 | g1 + 0.05 (cap 0.30) |
| FCFF margin m | m × 0.85 | m | m × 1.15 |
| WACC | WACC + 0.01 | WACC | WACC − 0.01 |
| Terminal growth gT | gT − 0.005 | gT | gT + 0.005 (cap rf) |

**DCF sensitivity table:** rows = WACC from base − 0.01 to base + 0.01 in 0.005 steps (5 rows). Columns = gT of 0.015, 0.020, 0.025, 0.030, 0.035, dropping any above rf. Cells where WACC − gT < 0.01 are `null` and shown as “—”. Highlight the base cell.

**What every valuation result shows**

1. The football-field chart: one horizontal bar per method from low to high, a marker at base, a vertical line at the current price, and skipped methods listed underneath with their reasons.
2. The reverse DCF sentence, e.g. “The current price implies 11.2% revenue growth a year for 10 years, against 7.4% over the last 5 years.”
3. The DCF sensitivity table and terminal-value share, with the warning if it’s above 75%.
4. A table of every assumption used and where it came from (FRED, computed, default, user override).
5. A dispersion note when the highest base value is more than 2× the lowest: “Methods disagree widely; see the reasons.”

**Result schema (stored in `valuation_runs.results`)**

```json
{
  "company_type": "general",
  "price": 187.40,
  "methods": [
    {"method": "dcf", "status": "ok", "low": 142.1, "base": 176.8, "high": 231.5,
     "warnings": ["terminal value is 78% of EV"], "details": {}},
    {"method": "ddm", "status": "not_applicable", "reason": "No dividends paid in 3 of the last 5 years"}
  ],
  "reverse_dcf": {"implied_g1": 0.112, "implied_cagr_10y": 0.071, "historical_cagr_5y": 0.074},
  "sensitivity": {"wacc": [], "g_terminal": [], "values": [[]]},
  "assumptions": {"rf": {"value": 0.0431, "source": "FRED DGS10 2026-12-18"}},
  "flags": []
}
```

(The numbers above illustrate the format only.)

## LLM research module

The LLM reads filings and writes research. Every factual claim must cite a filing section with a verbatim quote, and code checks each quote before anything is shown. The LLM never does valuation maths and never gives buy/sell/hold opinions.

**Research outputs**

| Output | Input sections | What it produces |
| --- | --- | --- |
| Business profile | Latest 10-K Item 1 | How the company makes money, segments, customers, geography, in plain English (≤ 250 words) |
| Peer set | 10-K Item 1 competition text + SIC candidates + full-text search hits | Up to 10 ranked peers (aim 5–10), each with a reason and evidence (see pipeline below) |
| Risk-factor changes | Item 1A of the last two 10-Ks | Risks added, removed and materially reworded, each with both quotes |
| Management themes | Item 7 (MD&A) of the latest 10-K and 10-Qs + earnings releases (8-K Ex 99.1) | Recurring themes, guidance changes and tone shifts quarter over quarter |
| Valuation explainer | `valuation_runs.results` (JSON only, no filings) | Why methods were skipped, what drives the range, what the reverse DCF implies. Numbers must match the JSON exactly |

For risk-factor changes, code first lines up the two years' Item 1A paragraphs (fuzzy matching) and sends only the added, removed and reworded paragraphs; the LLM records which changes are material. Item 1A often runs past 100,000 characters, so this keeps requests small.

When only one annual risk-factor source exists (a company’s first year after listing), the risk-factor output summarises the main risks and says “first annual disclosure; no year-on-year comparison yet” instead of a comparison.

**Citation contract**

Every output uses structured output (Anthropic tool use with a JSON schema and a forced `tool_choice`). Each claim looks like:

```json
{
  "claim": "Services revenue grew faster than hardware and is now a larger share of gross profit.",
  "citations": [
    {"accession": "0000320193-26-000105", "section": "Item 7", "quote": "exact words copied from the filing"}
  ]
}
```

**Citation check (`research/citations.py`)**

1. Normalise whitespace and Unicode quotes in both the quote and the section text.
2. The quote must appear in the named section of the named filing (exact match after normalisation; allow a fuzzy ratio ≥ 95 for minor OCR or encoding issues).
3. Claims with no valid citation are removed from the output and counted.
4. Store `citations_valid` (share of claims kept). If it’s below 80%, re-run once with the failures listed in the prompt. Then show what survives with a “partially verified” badge.
5. For the valuation explainer, every number in the text must match a value in the results JSON (after rounding), or the sentence is removed.

**Peer pipeline (`research/peers.py`)**

1. **Named competitors:** the LLM extracts company names from 10-K Item 1 (usually a section called Competition), each with its quote.
2. **Same industry:** pull other companies with the same 4-digit SIC code (EDGAR company list by SIC). If there are fewer than 5, widen to the 3-digit code. Rank by market cap closeness, using public float from the XBRL frames API (`dei:EntityPublicFloat`) as the size measure.
3. **Named by others:** use EDGAR full-text search for 10-Ks from the last 2 years that mention the company’s name near “compet”. Their filers become candidates.
4. **Rank:** the LLM merges the candidates and returns up to 10 peers (aiming for 5–10), each with a one-line reason and which sources it came from. It may not add a company that isn’t in the candidate list, and it leaves out candidates whose business or scale makes their multiples meaningless, even if fewer than 5 remain; the multiples method then reports insufficient peers rather than a misleading value.
5. **Validate:** every peer must resolve to a CIK and ticker in `company_tickers.json` and have XBRL financials. Drop the rest.
6. Ingest the validated peers’ financials and price (no documents and no price history) so the multiples method can use them.

**Context and cost**

- Send only the sections a task needs, never whole filings.
- If a section is longer than 60,000 characters, split it into chunks, summarise each with citations, then combine.
- Cache every output in `research_outputs`, keyed by input hash + prompt version + model. A repeat request costs nothing.
- Log tokens in and out per call. Show the running cost on the CLI.
- Prompts live as versioned files in `research/prompts/` (e.g. `peers_v1.md`). Changing a prompt means bumping its version.
- Model name and max tokens come from config. No temperature is sent: current Claude models reject one, and repeat requests are served from the cache instead.

**Model and cost controls**

- Default model: Claude Haiku 5.5 (`claude-haiku-5-5`), the cheapest current Claude model. Config allows a per-task override (e.g. `LLM_MODEL_PEERS`) in case one task needs a stronger model; don’t change it unless a task’s citation rate stays below target.
- Keep every request under 100,000 input tokens. Haiku 5.5 is billed at a higher rate above that. The 60,000-character chunks above stay well under it.
- Put the shared system prompt and instructions first and mark them for prompt caching; cached input is billed at a small fraction of the normal rate.
- Pre-compute research for the demo companies with the Message Batches API, which is billed at half price but can take hours.
- Track spend in the database (tokens × price from config). When the daily cap (default $1, configurable) is reached, the deployed app stops starting new research and shows cached results only.

**System prompt rules shared by all tasks**

- Use only the supplied text. If the text doesn’t say it, don’t claim it.
- Quote exactly; don’t paraphrase inside `quote`.
- No recommendations, price targets or opinions on whether to buy.
- Say “not disclosed in the filings” rather than guessing.

## Interfaces: CLI and Streamlit

The CLI covers every step, for development and testing. The Streamlit app is the demo.

**CLI (`invest-ai`, Typer)**

| Command | What it does |
| --- | --- |
| `invest-ai resolve "apple"` | Shows the top 5 matches with CIK and exchange |
| `invest-ai ingest AAPL [--refresh]` | Runs ingestion, showing each step and what was cached vs fetched |
| `invest-ai value AAPL [--erp 0.055] [--ke 0.09] [--gT 0.02] [--growth-adj 0.02] [--margin-mult 1.1]` | Runs valuation with optional overrides; prints the summary table |
| `invest-ai research AAPL [--only peers]` \[--batch\] | Runs the LLM research tasks; prints citation-check rates and token cost |
| `invest-ai report AAPL --out report.md` | Writes a Markdown report with everything above |
| `invest-ai db upgrade` | Runs Alembic migrations |

**Streamlit app (`app/streamlit_app.py`)**

1. A search box. Matches appear as a list to confirm.
2. An ingestion progress panel that polls `ingestion_jobs`.
3. A **Valuation** tab: football-field chart (Plotly), reverse DCF sentence, scenario table, sensitivity heatmap, assumptions table. A sidebar has sliders for ERP, cost of equity (the required return; setting it disables the ERP slider), terminal growth and the growth/margin adjustments, which re-run the pure valuation functions instantly. Slider results are not saved.
4. A **Research** tab: business profile, peer table (with reasons and sources), risk-factor changes, management themes. Each claim has an expandable citation showing the quote and a link to the filing on sec.gov.
5. A footer with the disclaimer, data sources and data as-of dates.

## Testing and acceptance criteria

The valuation maths is tested against hand-computed answers to the cent. Everything that touches the network is tested offline against saved fixtures. CI runs with no API keys and no internet.

**Test database:** unit tests use no database. Integration tests run against PostgreSQL 17: the Neon `test` branch locally (`TEST_DATABASE_URL`), a Postgres service container in GitHub Actions. Each test runs in a transaction that is rolled back. SQLite is not used anywhere.

**Golden valuation tests** (assert to 2 decimal places unless stated)

| # | Function | Inputs | Expected |
| --- | --- | --- | --- |
| V1 | WACC | E = 800, D = 200, Ke = 0.10, Kd = 0.05, t = 0.21 | 0.0879 |
| V2 | DCF | R0 = 1,000; g1 = 0.10; gT = 0.025; m = 0.15; WACC = 0.09; net debt = 200; shares = 100; 10 years, linear fade, end-of-year | PV explicit = 1,394.01; PV terminal = 1,827.36; EV = 3,221.37; value/share = 30.21; terminal share = 0.5673 (4 dp) |
| V3 | Reverse DCF | V2 inputs with price = 30.21 | implied g1 = 0.1000 (±0.0005) |
| V4 | Reverse DCF | V2 inputs with price = 30.00 | implied g1 = 0.0984 (±0.0005) |
| V5 | Peer P/E | Peer P/Es \[10, 12, 15, 18, 20, 60\], EPS = 5.00, numpy default percentiles | 60 dropped as outlier; low/base/high = 60.00 / 75.00 / 90.00 |
| V6 | Peer EV/EBITDA | Median multiple 10, EBITDA = 500, net debt = 1,000, shares = 200 | base = 20.00 |
| V7 | DDM two-stage | D0 = 2.00, gs = 0.06, gL = 0.03, r = 0.08 | stage 1 PV = 9.46; terminal PV = 37.52; value = 46.98 |
| V8 | Justified P/B | ROE = 0.12, g = 0.025, Ke = 0.10, BVPS = 50 | 63.33 |
| V9 | DCF guard | WACC = 0.03, gT = 0.025 | raises `InvalidAssumptions` |

Recompute V2–V8 independently in a spreadsheet before handing this to Claude Code.

**Routing tests:** one fixture per rule, asserting which methods run and the exact reason text.

- A bank (SIC 6022) gets justified P/B, DDM, P/B and P/E, and no DCF.
- A REIT (SIC 6798) and a shell (SIC 6770) get no methods, with reasons.
- Negative FCF in 2 of 3 years skips the DCF and keeps the reverse DCF.
- Negative equity skips P/B.
- Dividends in only 4 of 5 years skips the DDM.
- 3 valid peers gives “insufficient peers”.
- A terminal share above 75% adds the warning.

**Data tests**

- XBRL mapping: saved companyfacts JSON for 5 real companies with different tags (AAPL, KO, JPM, NVDA, ANT). Assert revenue, FCF and diluted shares for one fiscal year against figures you looked up in the 10-K.
- Fiscal Q4 derivation and the restatement rule (latest filing wins).
- Freshness: with a fake clock, a second call within TTL makes no HTTP request; after TTL it does. Use `respx` to mock httpx.
- Resolver: exact ticker match, fuzzy name match returning 5 options, and nothing silently auto-picked.

**LLM tests (no API calls)**

- A fake LLM client returns canned JSON. Assert that claims with fabricated quotes are removed and `citations_valid` is computed correctly.
- The peer ranker can’t add a company that isn’t in the candidate list; validation drops unresolvable tickers.
- The valuation explainer drops sentences whose numbers don’t match the results JSON.
- A cache hit makes zero LLM calls.

**Acceptance criteria for the POC**

- [ ] `invest-ai report` works end to end for AAPL, KO, JPM, NVDA and ANT (Anthropic), with the right methods chosen for each.
- [ ] A second run of the same ticker within TTL makes no SEC or LLM calls.
- [ ] All golden tests pass; total test coverage of `valuation/` ≥ 90%.
- [ ] At least 90% of LLM claims pass the citation check across the 5 companies.
- [ ] `ruff`, `mypy --strict` on `valuation/`, and `pytest` pass in GitHub Actions.
- [ ] README covers setup, architecture, design decisions and limitations.
- [ ] The deployed app shows the 5 demo companies without an access code and without new LLM calls.
- [ ] Ingesting a new ticker or running research on the deployed app requires the access code, and the daily LLM cap is enforced.
- [ ] Live LLM cost for one new company stays under $0.10, measured from the stored token counts.

## Build order for Claude Code

Build in nine milestones, one prompt each. Give Claude Code this spec plus one milestone at a time, and don’t start the next until the current one’s tests pass. Valuation comes before the LLM work because research depends on it, and pure maths is the easiest part to verify.

1. **Skeleton:** `pyproject.toml` (setuptools, pip + venv), src layout, config, Neon connection settings (`DATABASE_URL`, `TEST_DATABASE_URL`), Alembic, ruff/mypy/pytest, GitHub Actions with a Postgres service container. *Done when:* `pytest` runs an empty suite in CI.
2. **Valuation core:** dataclasses, WACC, DCF, reverse DCF, multiples, DDM, justified P/B, scenarios, sensitivity. Pure functions, no I/O. *Done when:* golden tests V1–V9 pass.
3. **Routing:** company type, data-quality checks, `RoutingDecision`. *Done when:* all routing tests pass.
4. **SEC sources and XBRL normalisation:** rate-limited client, resolver, companyfacts mapping, period rules. *Done when:* the 5 fixture companies normalise correctly offline.
5. **Ingestion, storage, freshness:** DB models, S3 uploads, documents and section splitting, yfinance, FRED, beta, jobs with heartbeats. *Done when:* `invest-ai ingest AAPL` works live against Postgres and S3, and a second run within TTL makes no requests.
6. **Valuation engine wired to data:** `invest-ai value` end to end, results saved to `valuation_runs`. *Done when:* the 5 companies get the right methods.
7. **LLM research:** client, prompts, citation check, profile, peers, risk diff, management themes, explainer, cache, spend tracking and daily cap, batch mode. *Done when:* LLM tests pass offline and live runs reach ≥ 90% valid citations.
8. **Report and Streamlit:** Markdown report, Streamlit app with access code, README. *Done when:* the app works locally end to end.
9. **Deploy:** Neon database and migrations, pre-loaded demo companies, Streamlit Community Cloud, secrets. *Done when:* all acceptance criteria are ticked on the deployed app.

**Standing instructions to give Claude Code with every milestone**

- Follow this spec. If something in it is ambiguous or seems wrong, stop and ask; don’t guess.
- Write the tests first for anything in `valuation/`.
- No network calls in unit tests. Record fixtures once with a script in `scripts/record_fixtures.py`.
- Keep functions small and typed; dataclasses for inputs and outputs.

## Deployment

The demo runs on Streamlit Community Cloud with a Neon Postgres database and the S3 bucket. Hosting costs $0; the only running costs are S3 (cents at this scale) and LLM calls, which a daily cap limits.

| Component | Service | Limits that matter |
| --- | --- | --- |
| App | [Streamlit Community Cloud](https://docs.streamlit.io/deploy/streamlit-community-cloud/manage-your-app), free | About 1 GB memory; sleeps after 12 hours without traffic and takes a moment to wake |
| Database | [Neon](https://neon.com/faqs/free-plan-limits-and-quotas) Postgres, free plan | 1 GB storage and 100 compute-hours a month per project; pauses after 5 minutes idle, with a short wake-up delay |
| Files | AWS S3 | Billed per GB stored and per request |
| LLM | Anthropic API, Claude Haiku 5.5 ([pricing](https://platform.claude.com/docs/en/about-claude/pricing)) | Daily cap enforced in code; also set a spend limit in the Anthropic Console |
| Code | GitHub repository | Streamlit deploys from it; no secrets in the repo |

Free-plan limits change. Check them again when you deploy.

**Who can do what on the deployed app**

- Anyone with the link can browse the pre-loaded demo companies, served from the database and S3 with no new LLM calls.
- Ingesting a new ticker or running new research needs an access code (`APP_ACCESS_CODE` in secrets, compared with `hmac.compare_digest`). You share it with reviewers.
- When the daily LLM cap is reached, new research is refused with a clear message.

**Deployment steps**

1. Use the Neon project's `production` branch, set up before milestone 1. Copy its connection string, with `sslmode=require`.
2. From your machine, run `alembic upgrade head` with `DATABASE_URL` pointing at Neon. Migrations never run automatically when the app starts.
3. Pre-load the 5 demo companies against the production database and the `prod/` S3 prefix: `invest-ai ingest`, then `invest-ai research --batch` (Message Batches API, half price).
4. In Streamlit Community Cloud, connect the GitHub repo, set the main file to `app/streamlit_app.py` and Python to 3.12. Add a `requirements.txt` containing `.` so the package installs from `pyproject.toml`; confirm this works on the first deploy.
5. Add secrets in the app’s settings (TOML): `DATABASE_URL`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_REGION`, `S3_BUCKET`, `S3_PREFIX`, `ANTHROPIC_API_KEY`, `FRED_API_KEY`, `SEC_USER_AGENT`, `APP_ACCESS_CODE`, `LLM_DAILY_BUDGET_USD`.
6. Smoke test: open each demo company, then ingest one new ticker with the access code.

**Rules for the code**

- Settings come only from environment variables and secrets, so the same code runs locally and hosted. At start-up, the app copies `st.secrets` into the environment before loading settings.
- Use `st.cache_data` for database reads in the UI, with a short TTL.
- Yahoo often throttles requests from cloud servers. When a Yahoo call fails, try Tiingo (when `TIINGO_API_KEY` is set). When both fail, use the last stored price and show its date; a new ticker with no price at all can’t be valued, and the app says so plainly. The price shows which source supplied it.
- The app must work with Neon waking from idle: use SQLAlchemy `pool_pre_ping=True` and retry the first connection.

## Known limitations and open questions

These go in the README as-is. Stating them plainly is part of what makes the project credible.

**Limitations**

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

**Decisions**

- **Demo companies:** AAPL, KO, JPM, NVDA and ANT (Anthropic). Between them they show the general DCF path (AAPL), a steady dividend payer where the DCF and DDM run side by side (KO), a high-growth company where the reverse DCF matters most (NVDA), the bank path with justified P/B and peer P/B (JPM; no DDM, because its 3-year payout ratio is below the 30% minimum), and a newly listed company with limited history (ANT).
- **Daily LLM cap:** $1.
- **Price data:** yfinance first; Tiingo as the fallback when `TIINGO_API_KEY` is set (free plan, personal use). Each price records which source supplied it.
