# Agentic Investment Research

A personal Python project that runs a multi-agent investment research pipeline using the Anthropic API and free public data. You give it a ticker or a question, and it produces a markdown research note and a PDF.

## What it does

Run `python equity_research.py AAPL` and the system:

1. Plans the research approach using Claude Opus as a coordinator.
2. Calls tools to gather data. By default that means yfinance for prices and fundamentals, FRED for macro series, the local ChromaDB index for reference material, and the Anthropic web search tool for anything recent.
3. Hands focused data packages to up to six specialist agents (Claude Sonnet). Each one is a thin wrapper around a methodology written in plain markdown:
   - Fundamentals (business quality, margins, ROIC, free cash flow, capital allocation)
   - Valuation (multiples, peer comparison, DCF inputs, football field, price target)
   - Macro (cycle position, rates, yield curve, sector tailwind or headwind)
   - Sentiment (narrative state, catalyst proximity, news synthesis)
   - Risk (bear case, downside quantification, risk taxonomy)
   - Knowledge (framework citations from the local knowledge base if you have one)
4. Sends every specialist output, plus the raw data the coordinator gathered, to a senior analyst (Claude Opus) that writes the final markdown report.
5. Renders the markdown to a PDF with a cover page and a citation appendix.

Two side tools are included:

- `python valuation.py AAPL` prints a multiples and peer comparison snapshot from yfinance. No LLM calls, no cost.
- `python scripts/briefing.py` produces a daily market briefing and can email it via Gmail SMTP. Used as the morning summary, not as part of the research pipeline.

A few support scripts live under `scripts/`: `fetch.py`, `intake.py`, `ingest.py`, `portfolio.py`, `backup.py`, `run_daily.py`, `search.py`. They handle the daily-operations side of the project. See Setup and How to run.

## How it works

```
USER
  python equity_research.py AAPL
        |
        v
COORDINATOR (Claude Opus, ReAct loop with tools)
  tools available:
    get_price_history, get_macro_series, get_news, get_portfolio,
    get_crypto_prices, get_fundamentals,
    get_valuation_multiples, get_peer_multiples, get_earnings_history,
    get_dcf_inputs,
    search_knowledge, search_frameworks, search_historical,
    web_search (Anthropic native),
    call_specialist (dispatches to one of six specialist agents),
    finalize_for_senior (ends the loop)
        |
        v  the coordinator dispatches as needed
        |
  Fundamentals / Valuation / Macro / Sentiment / Risk / Knowledge
  (Claude Sonnet, each returns a pydantic-validated JSON object)
        |
        v
SENIOR ANALYST (Claude Opus)
  reads every specialist output + the gathered data,
  writes the final markdown report,
  returns a SeniorAnalystOutput object
        |
        v
PDF RENDERER (reportlab)
  reports/research/RCR_{TICKER}_{YYYY-MM-DD}.pdf
```

The coordinator decides which specialists to call and when to stop. There is a deterministic fallback in `src/agents/coordinator.py`: if the coordinator gathers data but never calls `call_specialist`, the orchestrator dispatches a sensible default set (for a ticker question: fundamentals, valuation, risk, knowledge, plus macro and sentiment if relevant data is available). This stops the coordinator from quietly skipping the multi-agent layer.

There is a cost guard in `BaseAgent`. At 90% of the cap defined in `firm_config.yml`, the coordinator gets a "wrap up" user message injected. At 100%, the loop terminates and the senior writes the report from whatever is in hand. The default cap is $2.00.

## Data setup

This repo ships no data. You build your own data layer. There are three levels.

### Level 1: works immediately, only needs an Anthropic API key

The system runs with just `ANTHROPIC_API_KEY` set. In this mode the coordinator gets its data from:

- yfinance (live fundamentals, multiples, peer comps, earnings history, price history)
- FRED via `fredapi`, if you set `FRED_API_KEY` (free signup at https://fred.stlouisfed.org/docs/api/api_key.html)
- Anthropic web search, for anything not covered above

Tools that read from local SQLite will return empty results and the coordinator will move on. The knowledge agent will return empty framework citations because the ChromaDB index is empty. The senior writes the report from whatever was gathered.

### Level 2: local price and macro history

Run the fetchers to populate a local SQLite database with price history, macro series, news, and crypto prices.

```bash
python scripts/fetch.py --group daily      # yfinance + FRED + CoinGecko
python scripts/fetch.py --group hourly     # RSS feeds
python scripts/fetch.py --group weekly     # FRED weekly + FireCrawl
python scripts/fetch.py --status           # see what was fetched
```

What gets pulled is controlled by `watchlist.yml`. Edit that file to track different tickers or series. The database lives at `$SHARED_DATA_DIR/data/investment.db`. By default that resolves to `../investment-data/data/investment.db`, a sibling folder next to this repo.

With Level 2 data, the coordinator can use `get_price_history`, `get_macro_series`, `get_news`, and the rest of the local tools. The senior gets richer raw-data snapshots to cite.

### Level 3: knowledge base in ChromaDB

The knowledge agent searches a ChromaDB collection called `investment_knowledge`. The repo starts with it empty. You populate it by dropping investment documents into the `inbox/` folder and running:

```bash
python scripts/intake.py
```

The intake router handles PDFs and EPUBs by extracting text and chunking it into the ChromaDB collection. CSVs and other file types route to the SQLite ingestors. Anything it cannot classify ends up in `inbox/_failed/` with a `.reason` file explaining why.

For larger bulk imports, place files under `$SHARED_DATA_DIR/raw_data/manual/` and run `python scripts/ingest.py`. The bulk ingestors handle the Berkshire letters folder, the CFA materials, and various Kaggle datasets if they match the expected layout.

The richer the documents you load, the better the knowledge agent's citations become. With nothing loaded, it returns "no relevant frameworks found" and the senior writes around that gap.

### `SHARED_DATA_DIR` in `.env`

All data folders live under one root that is shared with anything else you build on top of this repo (briefings, portfolio history, backups). The default is `../investment-data`, a sibling folder. If you want the data somewhere else, set `SHARED_DATA_DIR=/absolute/path/in/.env`.

The honest summary: output quality scales with data. A run on a fresh clone with just the Anthropic key works, but the knowledge agent will not have much to say. With Level 2 in place the macro and valuation agents get sharper. With Level 3 the knowledge agent earns its keep.

## Setup

```bash
git clone <repo-url>
cd <repo-folder>
python -m venv venv
source venv/bin/activate          # Windows: venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env
# Edit .env, see below for what to fill in.
```

### API keys

Required:

- `ANTHROPIC_API_KEY`. Without this no LLM agent runs.

Recommended:

- `FRED_API_KEY`. Free. Used by the FRED fetcher to pull macro series into SQLite, and the FRED fetcher will skip gracefully if missing.

Optional:

- `COINGECKO_API_KEY`. Free tier works without a key. Used by the crypto fetcher.
- `FIRECRAWL_API_KEY`. Free tier exists. Used by the FireCrawl fetcher to crawl investor letter websites for the ChromaDB index.
- `GMAIL_SENDER`, `GMAIL_APP_PASSWORD`, `GMAIL_RECEIVER`. For `scripts/briefing.py --email`. Use a Gmail App Password, not your account password.

### Firm config

Fork the repo and edit `firm_config.yml` to set your own firm name, director, models, and cost cap. The PDF cover page and every agent's system prompt read from this file. The current config in the repo uses one specific firm name; you should change it before you publish anything from your own fork.

The internal Python namespace for this config is `cfg.FIRM` for back-compatibility reasons. That is implementation detail, not branding; it does not appear in the report output.

### Optional personal config

```bash
cp portfolio.example.yml portfolio.yml             # then edit
cp portfolio_watchlist.example.yml portfolio_watchlist.yml
```

Both files are gitignored. They are read by `portfolio.py` (current NAV, P&L, allocation) and referenced indirectly by `briefing.py` (daily snapshot to a local SQLite table). The research pipeline itself does not require a portfolio.

If you also want the senior analyst to reference personal investment principles in its reports, create a `principles.yml` (also gitignored). The repo does not ship an example for this file because its contents are entirely personal; format is free-form YAML that the knowledge agent passes through to its prompt.

## How to run

```bash
# Main entry point: agentic equity research, produces markdown + PDF.
python equity_research.py AAPL
python equity_research.py NVDA --depth full
python equity_research.py "what does the inverted yield curve signal"

# Dry run: exercises the pipeline and PDF render with a stub. No API cost.
python equity_research.py AAPL --dry-run

# Standalone valuation snapshot from yfinance. No LLM, no cost.
python valuation.py AAPL
python valuation.py AAPL --peers MSFT,GOOGL,META --history 4

# Daily operations (live under scripts/).
python scripts/fetch.py --group daily       # populate the SQLite layer
python scripts/fetch.py --status            # check what was fetched
python scripts/intake.py                    # drain inbox/ into ChromaDB or SQLite
python scripts/briefing.py                  # daily market briefing
python scripts/briefing.py --print          # also print to stdout
python scripts/briefing.py --email          # send via Gmail SMTP (needs GMAIL_* in .env)
python scripts/portfolio.py                 # NAV, P&L, allocation
python scripts/backup.py                    # snapshot the SQLite DB
python scripts/run_daily.py                 # all of the above in one command

# Search the ChromaDB knowledge base directly.
python scripts/search.py "margin of safety"
```

Output for research runs lands in `reports/research/`. Output for daily briefings lands in `reports/briefings/`. Both folders are gitignored.

## Sample output

Below is the executive summary section from a real run on AAPL (`python equity_research.py AAPL`, recorded 2026-05-18). The run made 11 API calls, dispatched all six specialist agents, produced a 15,878 character markdown body with 11 citations, and cost $0.9437 total. Em-dashes in the original output have been replaced with regular punctuation here to match the style of this README; otherwise the excerpt is verbatim from the saved report.

> **Bottom line: Apple is one of the highest-quality businesses in global equity markets, but at $297.84 the stock is priced for perfection and offers no margin of safety.** The trailing P/E of 36.1x and forward P/E of 31.1x represent a 42-60% premium to mega-cap tech peers on comparable or slower revenue growth (16.6% YoY vs. peer median 18.3%) (yfinance, AAPL.info; get_peer_multiples). We rate AAPL **HOLD**. The franchise deserves a premium, but not this premium at this point in the cycle.
>
> The investment case rests on the durability of Apple's ecosystem moat and the secular mix shift toward high-margin Services revenue, which together justify above-market multiples. The bull thesis requires continued double-digit EPS growth, sustained Services acceleration, and no regulatory impairment of App Store economics. All achievable, but fully embedded in the price.
>
> The single biggest risk is a convergence of multiple compression and earnings impairment: a bear scenario applying peer-median multiples (22-25x forward P/E) to recession-stressed EPS ($8.50-$8.65) yields $195-$215 per share, roughly 28-35% downside. The Google search-default payment (~$18-20B annually, ~15-18% of EPS) is an identifiable, under-priced tail risk that could catalyse a re-rating.

Cost breakdown for that run:

| Agent | Cost |
|---|---:|
| Coordinator (Opus) | $0.4046 |
| Senior Analyst (Opus) | $0.2456 |
| Fundamentals (Sonnet) | $0.0894 |
| Risk (Sonnet) | $0.0770 |
| Knowledge (Sonnet) | $0.0474 |
| Valuation (Sonnet) | $0.0390 |
| Macro (Sonnet) | $0.0248 |
| Sentiment (Sonnet) | $0.0159 |
| **Total** | **$0.9437** |

The full PDF contains 11 sections in this order: Executive Summary, Investment Thesis, Valuation, Business Quality, Macro Context, Sentiment and Catalysts, Risks and Bear Case, Frameworks Applied, Strategic Options, Overall Assessment, Citation Appendix.

## Technical stack

| What | Package | Used for |
|---|---|---|
| LLM | `anthropic` | Coordinator, specialists, senior, briefing synthesis |
| Vector store | `chromadb` | Local knowledge base for the knowledge agent |
| Embeddings | `sentence-transformers` | `all-MiniLM-L6-v2` for ChromaDB |
| SQL | sqlite3 (stdlib) | Local data store at `$SHARED_DATA_DIR/data/investment.db` |
| Schemas | `pydantic` | Every specialist output is validated |
| PDF | `reportlab` | The research report renderer |
| Data | `yfinance` | Fundamentals, multiples, peer comps, earnings, prices |
| Macro | `fredapi` | FRED series |
| News | `feedparser` | RSS fetcher |
| Web scrape | `beautifulsoup4`, `lxml` | EPUB cleanup, document ingestion, FireCrawl results |
| PDF read | `pypdf`, `ebooklib` | Document ingestor |
| HTTP | `requests`, `tenacity` | Fetcher session with retries |
| Config | `pyyaml`, `python-dotenv` | Reads `firm_config.yml` and `.env` |
| Excel | `openpyxl`, `xlrd<2.0` | `openpyxl` is the pandas .xlsx backend; `xlrd` reads the legacy Shiller `.xls` |
| Markdown | `markdown` | Senior's markdown body to HTML for the PDF and email |
| Progress | `tqdm` | Bulk ingest progress bars |
| Dataframes | `pandas` | Used throughout for tabular work |

Everything in `requirements.txt` is imported somewhere in the codebase.

## Known limitations

- The repo ships no data. The user builds their own data layer, as described in Data setup.
- ChromaDB starts empty. The knowledge agent will return no framework citations until you load documents.
- Output quality scales with data. A run on a fresh clone with no local data is still a real run, but the knowledge and macro agents will produce thinner output.
- News fetched into SQLite is processed by the sentiment agent, but the senior analyst rarely includes a per-ticker headlines section in the report body. To be fixed in a future pass.
- No charts in PDFs. Valuation comparisons render as markdown tables, not matplotlib charts.
- No automated screening or coverage list. Run `valuation.py TICKER --peers ...` in a shell loop if you want to screen a basket.
- No real-time alerts. The briefing is a once-daily summary.
- No backtesting or performance attribution. `portfolio.py` snapshots NAV daily but does not compute time-weighted returns or attribution.
- The coordinator (Opus) sometimes skips `call_specialist` and answers the question itself from gathered data. The deterministic fallback in `coordinator.py` catches this and dispatches specialists anyway, so every run still uses the multi-agent layer. Net cost is roughly $0.05 to $0.10 of wasted coordinator tokens before the fallback kicks in.
- Fundamental data depth is bounded by what yfinance exposes. Deeper line items would need a paid feed, which is out of scope for this project.

## Project layout

```
.
├── README.md
├── ARCHITECTURE.md                 File inventory and data flow
├── LICENSE                         MIT
├── firm_config.yml                 Firm name, models, cost cap, specialist roster
├── config.py                       Path resolution, loads .env and firm_config.yml
├── query.py                        Library with pandas helpers, FX layer
├── .env / .env.example             API keys
├── requirements.txt
├── portfolio.example.yml
├── portfolio_watchlist.example.yml
├── watchlist.yml                   What the fetchers pull
│
├── equity_research.py              Main entry, runs the agentic pipeline
├── valuation.py                    Standalone valuation snapshot (no LLM)
│
├── scripts/                        Daily-ops scripts
│   ├── briefing.py                 Daily market briefing
│   ├── portfolio.py                NAV, P&L, allocation
│   ├── fetch.py                    CLI for the data fetchers
│   ├── intake.py                   Drain inbox/ into ChromaDB or SQLite
│   ├── ingest.py                   Bulk ingestion from raw_data/
│   ├── backup.py                   Snapshot the SQLite DB
│   ├── search.py                   Direct ChromaDB search
│   └── run_daily.py                Backup + fetch + briefing in one command
│
├── reports/                        Research notes, briefings, screening output (gitignored)
├── scheduler/                      Windows Task Scheduler XML templates
│
└── src/
    ├── agents/
    │   ├── base_agent.py           Anthropic SDK wrapper, cost tracking, ReAct loop
    │   ├── _specialist.py          Base class for the six specialists
    │   ├── coordinator.py          ReAct orchestrator, tool registry, fallback dispatch
    │   ├── senior_analyst.py       Final synthesis to SeniorAnalystOutput
    │   ├── fundamentals_analyst.py
    │   ├── valuation_analyst.py
    │   ├── macro_analyst.py
    │   ├── sentiment_analyst.py
    │   ├── risk_analyst.py
    │   ├── knowledge_analyst.py
    │   └── skills/
    │       ├── fundamentals/fundamentals_analyst.md
    │       ├── valuation/valuation_analyst.md
    │       ├── macro/macro_analyst.md
    │       ├── sentiment/sentiment_analyst.md
    │       ├── risk/risk_analyst.md
    │       ├── knowledge/knowledge_analyst.md
    │       └── senior/senior_analyst.md
    │
    ├── tools/
    │   ├── schemas.py              Pydantic models for every agent's output
    │   ├── query_tools.py          SQLite-backed tools for the coordinator
    │   ├── rag_tools.py            ChromaDB-backed tools
    │   ├── valuation_tools.py      yfinance multiples, peers, DCF inputs, earnings
    │   ├── web_search_tool.py      Anthropic web search adapter
    │   └── calc_tools.py           Placeholder stubs for future DCF, VaR helpers
    │
    ├── pdf/
    │   └── report_generator.py     reportlab renderer
    │
    ├── fetchers/
    │   ├── _base.py
    │   ├── yfinance_fetcher.py
    │   ├── fred_fetcher.py
    │   ├── rss_fetcher.py
    │   ├── coingecko_fetcher.py
    │   └── firecrawl_fetcher.py
    │
    ├── ingestors/                  Bulk-import handlers used by ingest.py
    ├── database.py                 SQLite schema and helpers
    ├── vector_store.py             ChromaDB helpers
    └── reporter.py                 Generates the data inventory report
```

## License and disclaimer

MIT, see `LICENSE`.

This is a personal project. Output is not investment advice and the author is not a registered investment advisor. Data comes from yfinance, FRED, RSS feeds, and other public sources under their own terms. If you act on this software's output, that is on you.
