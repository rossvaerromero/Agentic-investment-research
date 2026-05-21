# Architecture

A more detailed reference than the README. Lists every file in the repo,
explains the data flow, documents the configuration model.

## File inventory

### Top-level entry points

| File | Purpose |
|---|---|
| `equity_research.py` | Main agentic research pipeline, produces markdown + PDF |
| `valuation.py` | Standalone valuation snapshot (no LLM, no cost) |

### Top-level library and config

| File | Purpose |
|---|---|
| `config.py` | Path resolution, loads `.env` and `firm_config.yml` into `cfg.FIRM` |
| `query.py` | Pandas helpers, FX layer, portfolio loaders |
| `firm_config.yml` | Firm name, models, cost cap, specialist roster |
| `watchlist.yml` | Tickers and series the fetchers pull |
| `requirements.txt` | Python dependencies |
| `.env.example` | Template for `.env` (which is gitignored) |
| `.gitignore` | Excludes `.env`, personal YAMLs, data folders, reports |
| `LICENSE` | MIT |
| `README.md` | Public-facing project description |
| `ARCHITECTURE.md` | This file |

### Personal config (gitignored, examples committed)

| File | Purpose |
|---|---|
| `portfolio.yml` (gitignored) | Current holdings |
| `portfolio.example.yml` | Template for portfolio.yml |
| `portfolio_watchlist.yml` (gitignored) | Tickers being monitored |
| `portfolio_watchlist.example.yml` | Template |
| `principles.yml` (gitignored) | Free-form investment principles |
| `.env` (gitignored) | API keys |
| `CLAUDE.md` (gitignored) | Local session context for Claude |

### `scripts/` — daily-ops scripts

| Script | Purpose |
|---|---|
| `briefing.py` | Daily market briefing, optional Gmail SMTP send |
| `portfolio.py` | NAV, P&L, allocation, FX-normalised |
| `backup.py` | Snapshot SQLite to `backups/` with rotation |
| `fetch.py` | CLI for the data fetchers (yfinance, FRED, RSS, CoinGecko, FireCrawl) |
| `intake.py` | Drain `inbox/` into ChromaDB or SQLite based on file type |
| `ingest.py` | Bulk ingestion from `raw_data/manual/` |
| `search.py` | Direct semantic ChromaDB search |
| `run_daily.py` | Master orchestrator: backup + fetch + briefing |

Each script has a 3-line `sys.path` shim at the top so it can be run as
`python scripts/<name>.py` from the repo root.

### `src/agents/` — the agentic research pipeline

| File | Purpose |
|---|---|
| `base_agent.py` | Anthropic SDK wrapper, cost tracking, ReAct loop (`call_with_tools`), `call_validated` |
| `_specialist.py` | SpecialistAgent base class. Loads skill files, formats user messages, dispatches to `call_validated` |
| `coordinator.py` | ReAct orchestrator. Tool registry, `call_specialist` dispatch, deterministic fallback dispatcher |
| `senior_analyst.py` | Final synthesis into `SeniorAnalystOutput` |
| `fundamentals_analyst.py` | Business quality assessment |
| `valuation_analyst.py` | Multiples, peer comp, DCF, football field |
| `macro_analyst.py` | Cycle position, rates, yield curve |
| `sentiment_analyst.py` | Narrative state, catalyst proximity |
| `risk_analyst.py` | Bear case, risk taxonomy, downside scenario |
| `knowledge_analyst.py` | Framework citations from ChromaDB |

### `src/agents/skills/` — methodology templates

Loaded by `_specialist.py` into each agent's system prompt at runtime.

| Path | Purpose |
|---|---|
| `fundamentals/fundamentals_analyst.md` | A–F business quality grading methodology |
| `valuation/valuation_analyst.md` | Multiples + DCF + football field methodology |
| `macro/macro_analyst.md` | Cycle framework, real rates, yield curve interpretation |
| `sentiment/sentiment_analyst.md` | Narrative state, catalyst proximity, headline curation |
| `risk/risk_analyst.md` | Bear case structure, 4-tier risk taxonomy |
| `knowledge/knowledge_analyst.md` | Framework application with citation discipline |
| `senior/senior_analyst.md` | 11-section institutional report structure |

### `src/tools/` — the tool layer

| File | Purpose |
|---|---|
| `schemas.py` | Pydantic models for every agent output (FundamentalsAgentOutput etc.) |
| `query_tools.py` | SQLite-backed tools (price/macro/news/portfolio/crypto/fundamentals) |
| `rag_tools.py` | ChromaDB-backed tools (search_knowledge/frameworks/historical) |
| `valuation_tools.py` | yfinance-backed tools (multiples/peers/DCF inputs/earnings) |
| `web_search_tool.py` | Anthropic `web_search_20250305` adapter and Citation normaliser |
| `calc_tools.py` | Placeholder stubs for future DCF, VaR helpers |

### `src/pdf/`

| File | Purpose |
|---|---|
| `report_generator.py` | reportlab renderer (cover, markdown→flowables, citation appendix) |

### `src/fetchers/` — automated data fetchers (called by `scripts/fetch.py`)

| File | Purpose |
|---|---|
| `_base.py` | HTTP session, retry, lockfile, watermark helpers |
| `yfinance_fetcher.py` | Indices, FX, commodities, bonds, sector ETFs, personal positions |
| `fred_fetcher.py` | FRED macro time series with units and frequency |
| `rss_fetcher.py` | RSS feeds into `news_items` |
| `coingecko_fetcher.py` | Top-100 crypto plus Fear and Greed |
| `firecrawl_fetcher.py` | Investor letters and research-site crawls into ChromaDB |

### `src/ingestors/` — bulk-import handlers (called by `scripts/ingest.py`)

| File | Purpose |
|---|---|
| `price_data.py` | Kaggle-style price files |
| `crypto.py` | Crypto market caps CSV |
| `worldbank.py` | World Bank indicator ZIPs |
| `shiller.py` | Shiller CAPE `.xls` |
| `sentiment.py` | FinancialPhraseBank, Twitter sentiment |
| `fundamental.py` | Analyst ratings, tech employment, global GDP |
| `documents.py` | PDF/EPUB/TXT to ChromaDB chunks |
| `inbox_router.py` | Content-aware dispatch from `inbox/` |

### `src/` infrastructure

| File | Purpose |
|---|---|
| `database.py` | SQLite schema and helpers (`get_connection`, `batch_insert`, watermark) |
| `vector_store.py` | ChromaDB helpers (`get_collection`, `chunk_text`, `add_chunks`) |
| `reporter.py` | Generates `reports/data_inventory.md` and `reports/data_audit.json` |

### `scheduler/`

Windows Task Scheduler XML templates. `WorkingDirectory` is a placeholder
that must be substituted before registration (see `scheduler/README.md`).

| File | Purpose |
|---|---|
| `hourly_rss.xml` | Hourly: `scripts/fetch.py --group hourly` |
| `daily_briefing.xml` | Daily 07:00: fetch daily + briefing |
| `weekly_research.xml` | Sunday 09:00: `scripts/fetch.py --group weekly` |
| `README.md` | How to register and customise |

### `reports/` (gitignored output)

| Path | Purpose |
|---|---|
| `reports/research/` | Research notes from `equity_research.py` (md and pdf) |
| `reports/briefings/` | Daily briefings from `scripts/briefing.py` |
| `reports/screening/` | Reserved for future screening output |

## Data layer

All data lives in the folder set by `SHARED_DATA_DIR` in `.env`. Default
is `../investment-data` (sibling of this repo). Layout:

```
<SHARED_DATA_DIR>/
├── data/
│   ├── investment.db        SQLite (price history, macro, news, portfolio history, ...)
│   └── chroma/              ChromaDB collection: investment_knowledge
├── raw_data/manual/         Source files for bulk ingest
├── backups/                 Daily SQLite snapshots (7-day rotation)
├── inbox/                   Manual drop zone
└── logs/                    Runtime logs from fetchers, briefing, research
```

The repo ships no data; you build it yourself by running the fetchers and
the intake/ingest scripts. See README "Data setup" for the three levels.

## Agentic research control flow

```
USER
 │
 │  python equity_research.py <TICKER or QUESTION> [--depth quick|standard|full]
 ▼
equity_research.py
 │  1. Build research question from arg
 │  2. Print banner (firm name, models, cost cap)
 │  3. BaseAgent.reset_session()
 ▼
Coordinator (Opus)               --- ReAct loop ---
 │  System prompt: src/agents/coordinator.py SYSTEM_PROMPT
 │  Tools registered (all dispatched via Anthropic tool_use):
 │    query_tools (6):   get_price_history, get_macro_series,
 │                       get_news, get_portfolio,
 │                       get_crypto_prices, get_fundamentals
 │    rag_tools (3):     search_knowledge, search_frameworks,
 │                       search_historical
 │    valuation_tools(4): get_valuation_multiples,
 │                       get_peer_multiples,
 │                       get_earnings_history, get_dcf_inputs
 │    web_search:        Anthropic native, server-side
 │    call_specialist:   Dispatch to one of 6 analysts
 │    finalize_for_senior: End the loop
 │  State maintained per run:
 │    _raw_data_snapshots, _specialist_outputs, _tool_call_log,
 │    _summary_for_senior
 │  Cost guard:
 │    @ 90% cost cap -> inject "wrap up" user message
 │    @ 100%         -> force-terminate the loop
 ▼
[If Coordinator did not invoke call_specialist...]
 │  _fallback_dispatch(question) — heuristic:
 │    - ticker question  → fundamentals + valuation + risk + knowledge
 │                          (+ macro if FRED cached, + sentiment if news cached)
 │    - macro question   → macro + knowledge (+ sentiment)
 │    - concept question → knowledge
 ▼
6 Specialists (Sonnet, schema-validated)
 │  Each loads its skill template + receives the focused data package,
 │  calls call_validated() against its pydantic schema, retries once on
 │  failure, returns None on persistent failure (graceful degrade).
 ▼
Senior Analyst (Opus)
 │  System prompt: src/agents/skills/senior/senior_analyst.md
 │  Receives: question, specialist_outputs, raw_data snapshots,
 │            coordinator_summary
 │  Produces SeniorAnalystOutput via call_validated():
 │    ticker, rating (buy/hold/sell/n/a), conviction,
 │    price_target_range, one_line_thesis,
 │    markdown_body (institutional 11-section format),
 │    citation_appendix, cost_summary
 ▼
PDF Generator (reportlab)
 │  render_report(senior_output, out_path):
 │    - Cover page (firm brand, ticker, rating badge, metadata table)
 │    - Body (markdown → HTML → HTMLParser walker → reportlab flowables)
 │    - Citation appendix (grouped by source prefix)
 │    - Page header + footer with page numbers
 ▼
reports/research/{FIRM_SHORT}_{TICKER}_{YYYY-MM-DD}.{md,pdf}
```

## Cost characteristics

Calibrated from live runs:

| Run type | API calls | Specialists | Typical cost |
|---|---|---|---|
| `valuation.py AAPL` (no LLM) | 0 | 0 | $0.00 |
| `equity_research.py AAPL --dry-run` | 0 | 0 | $0.00 |
| `equity_research.py TICKER --depth quick` | ~5 | 1–2 | ~$0.30 |
| `equity_research.py TICKER --depth standard` | ~10 | 6 | ~$0.85 |
| `equity_research.py "concept question"` | ~3 | 1 (knowledge) | ~$0.40 |

Hard cap: `firm_config.research.max_cost_per_run` (default $2.00). Soft
cap at 90% injects a "wrap up" message into the Coordinator's loop.

## Configuration model

`firm_config.yml` is loaded into `cfg.FIRM` as a `SimpleNamespace` tree
at import time. Access pattern:

```python
import config as cfg
cfg.FIRM.name                              # firm name from firm_config.yml
cfg.FIRM.short_name                        # short brand identifier
cfg.FIRM.director                          # director name
cfg.FIRM.research.max_cost_per_run         # 2.00
cfg.FIRM.models.coordinator                # "claude-opus-4-6"
cfg.FIRM.models.agents                     # "claude-sonnet-4-6"
cfg.FIRM.specialists                       # list of 6 specialist names
```

Forkable: change `name`, `short_name`, `director` and the PDF cover page,
agent banner, and output filenames auto-rebrand. No code change required.

### `.env` keys

All loaded with `override=True` to defeat shell shadowing.

- `ANTHROPIC_API_KEY` — required for any LLM call
- `SHARED_DATA_DIR` — points at the shared data folder (default `../investment-data`)
- `FRED_API_KEY` — required for FRED fetcher
- `COINGECKO_API_KEY` — optional (free tier works without key)
- `FIRECRAWL_API_KEY`, `FIRECRAWL_BASE_URL` — for web doc scraping
- `OECD_API_KEY` — optional, not currently wired
- `GMAIL_SENDER`, `GMAIL_APP_PASSWORD`, `GMAIL_RECEIVER` — for `briefing.py --email`

## What works and what doesn't

### Works

- End-to-end agentic equity research pipeline
- All 6 specialists invoke and validate against pydantic schemas
- Coordinator ReAct loop over 13 tools
- Fallback dispatcher when Opus skips `call_specialist`
- PDF generator with cover, body, grouped citation appendix
- Standalone `valuation.py` (no LLM)
- Dry-run mode for `equity_research.py` (exercises pipeline + PDF without API cost)
- All daily-ops scripts under `scripts/` working from the new location
- FX-normalised portfolio NAV with multi-currency support

### Works with known issues

- **Coordinator often skips `call_specialist`** in favour of answering
  from gathered data. The fallback dispatcher catches this and runs
  specialists deterministically. Net waste ~$0.05–$0.10 per run.
- **Validation failures on the longest specialist outputs** occur ~10–20%
  of first attempts; retry succeeds most of the time, persistent failures
  degrade gracefully (Senior synthesises without that specialist).
- **Cost concentration**: Coordinator + Senior (both Opus) account for
  ~70% of cost per run.

### Not yet built

- Live charts in PDFs (matplotlib stock chart, sensitivity heatmaps)
- Coverage universe / automated screening
- Real-time alerts
- News surfaced in the research report body (sentiment agent processes
  it but the senior rarely includes a per-ticker headlines section)
- `calc_tools.py` actual implementations (DCF, VaR, ratio analysis)
- Backtesting / performance attribution

## Dependencies

See `requirements.txt`. Everything listed there is imported somewhere in
the codebase. Notable choices:

- `anthropic` — coordinator, specialists, senior, briefing synthesis
- `chromadb` + `sentence-transformers` — local knowledge base
- `pydantic` — every specialist output is schema-validated
- `reportlab` — pure-Python PDF generation (no GTK install needed)
- `yfinance` — fundamentals, multiples, peer comps, earnings, prices
- `fredapi` — FRED macro series
- `feedparser` — RSS fetcher
- `beautifulsoup4` + `lxml` — EPUB cleanup, FireCrawl results
- `pypdf` + `ebooklib` — document ingestor
- `xlrd<2.0` — legacy Shiller `.xls` reader (required pin)
- `openpyxl` — pandas .xlsx backend (transitive)

## Design decisions

1. **No MCP integrations.** Free data sources only (yfinance, FRED, SEC
   EDGAR, ChromaDB, RSS, Anthropic web search).
2. **Single-process, no Temporal/Airflow.** Whole pipeline in one Python
   process. Suitable for solo use; would need an external orchestrator
   for production multi-user deployment.
3. **Coordinator + fallback dispatcher.** Coordinator has full discretion,
   but a deterministic fallback ensures the multi-agent layer always runs.
4. **Schema-validated outputs over free text.** Every specialist returns
   a typed pydantic model. Forces precision and enables deterministic
   composition by the senior.
5. **Markdown body, not direct PDF.** Senior writes markdown; PDF is a
   pure rendering step. Lets the markdown be re-rendered into HTML, Word,
   or email digest without re-running the LLM.
6. **Skills as runtime-loaded `.md` files** (not Python strings). Edit a
   skill template without a Python redeploy.
7. **Cost cap enforced**, not advisory. Hard limit terminates the
   Coordinator loop; soft limit injects a "wrap up" nudge.
8. **On-command only.** Scheduler XMLs exist but are not registered by
   default.
