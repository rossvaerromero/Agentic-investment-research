"""
System Configuration

Two layers:
  1. Paths and API keys, loaded from .env.
  2. Firm config, loaded from firm_config.yml into cfg.FIRM
     (cfg.FIRM.name, cfg.FIRM.research.max_cost_per_run, etc).

All code reads from this module exclusively. Personal data
(portfolio.yml, principles.yml, .env) is gitignored; firm config
(firm_config.yml) is committed.
"""
from __future__ import annotations

import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import yaml
from dotenv import load_dotenv

# override=True so .env beats any pre-existing shell env var (an empty
# shell var can otherwise shadow the real value silently).
load_dotenv(override=True)

# ── Paths ──────────────────────────────────────────────────────────────────
PROJECT_DIR = Path(__file__).parent

# Shared data layer. Default = sibling folder (../investment-data), which
# works out of the box if you clone this repo and the investment-data folder
# as siblings. Override with SHARED_DATA_DIR in .env if your data lives
# elsewhere.
SHARED_DATA_DIR = Path(os.getenv(
    "SHARED_DATA_DIR",
    str(PROJECT_DIR.parent / "investment-data")
))

DATA_DIR     = SHARED_DATA_DIR / "data"
RAW_DATA_DIR = SHARED_DATA_DIR / "raw_data" / "manual"
BACKUP_DIR   = SHARED_DATA_DIR / "backups"
INBOX_DIR    = SHARED_DATA_DIR / "inbox"
LOGS_DIR     = SHARED_DATA_DIR / "logs"
CHROMA_DIR   = DATA_DIR / "chroma"
DB_PATH      = DATA_DIR / "investment.db"

# Reports live in the project repo (gitignored output folder).
REPORTS_DIR  = PROJECT_DIR / "reports"

# Raw data subdirectories (resolved relative to RAW_DATA_DIR)
BH_LETTERS_DIR       = RAW_DATA_DIR / "Berkshire Hathaway Letters"
BOOKS_DIR            = RAW_DATA_DIR / "Books"
KAGGLE_DIR           = RAW_DATA_DIR / "Kaggle"
OTHER_DIR            = RAW_DATA_DIR / "OIther"
WORLDBANK_DIR        = RAW_DATA_DIR / "Worldbank-data"

HUGE_MARKET_ETF_DIR  = KAGGLE_DIR / "huge-market-data" / "Data" / "ETFs"
HUGE_MARKET_STK_DIR  = KAGGLE_DIR / "huge-market-data" / "Data" / "Stocks"
STOCK_MARKET_DIR     = KAGGLE_DIR / "stock_market_data"

# ── Performance constants ─────────────────────────────────────────────────
SQLITE_BATCH_SIZE = 5_000
CHROMA_BATCH_SIZE = 64
CHUNK_SIZE        = 1_000
CHUNK_OVERLAP     = 200

# ── ChromaDB / embeddings ─────────────────────────────────────────────────
EMBEDDING_MODEL   = "all-MiniLM-L6-v2"
CHROMA_COLLECTION = "investment_knowledge"

# ── API keys (loaded from .env; missing keys are OK, fetchers skip with warning)
FRED_API_KEY             = os.getenv("FRED_API_KEY") or None
COINGECKO_API_KEY        = os.getenv("COINGECKO_API_KEY") or None
FIRECRAWL_API_KEY        = os.getenv("FIRECRAWL_API_KEY") or None
FIRECRAWL_BASE_URL       = os.getenv("FIRECRAWL_BASE_URL", "https://api.firecrawl.dev")
OECD_API_KEY             = os.getenv("OECD_API_KEY") or None
ANTHROPIC_API_KEY        = os.getenv("ANTHROPIC_API_KEY") or None

# Gmail SMTP for briefing.py --email
GMAIL_SENDER             = os.getenv("GMAIL_SENDER") or None
GMAIL_APP_PASSWORD       = os.getenv("GMAIL_APP_PASSWORD") or None
GMAIL_RECEIVER           = os.getenv("GMAIL_RECEIVER") or None

# ── YAML config paths (live in the repo, not in SHARED_DATA_DIR) ──────────
WATCHLIST_YML           = PROJECT_DIR / "watchlist.yml"
PORTFOLIO_YML           = PROJECT_DIR / "portfolio.yml"
PORTFOLIO_WATCHLIST_YML = PROJECT_DIR / "portfolio_watchlist.yml"
PRINCIPLES_YML          = PROJECT_DIR / "principles.yml"
FIRM_CONFIG_YML         = PROJECT_DIR / "firm_config.yml"
FETCH_LOCK              = DATA_DIR / ".fetch.lock"


# ── Firm config loader (firm_config.yml -> cfg.FIRM) ──────────────────────
def _dict_to_namespace(d: Any) -> Any:
    """Recursively convert dicts to SimpleNamespace so `cfg.FIRM.name` works."""
    if isinstance(d, dict):
        return SimpleNamespace(**{k: _dict_to_namespace(v) for k, v in d.items()})
    if isinstance(d, list):
        return [_dict_to_namespace(v) for v in d]
    return d


def _load_firm_config() -> SimpleNamespace:
    """Load firm_config.yml into a SimpleNamespace tree. Sensible defaults on missing file."""
    if not FIRM_CONFIG_YML.exists():
        return SimpleNamespace(
            name="Unknown Firm",
            short_name="FIRM",
            director="?",
            tagline="",
            founded="",
            research=SimpleNamespace(default_depth="standard",
                                     max_cost_per_run=2.0,
                                     cost_soft_limit_pct=0.9,
                                     base_currency="USD",
                                     default_horizon="medium"),
            report=SimpleNamespace(style="director_briefing",
                                   output_format="pdf",
                                   include_cover_page=True,
                                   include_citation_appendix=True),
            models=SimpleNamespace(coordinator="claude-opus-4-6",
                                   agents="claude-sonnet-4-6",
                                   senior="claude-opus-4-6",
                                   compress="claude-haiku-4-5-20251001"),
            specialists=[],
            data=SimpleNamespace(shared_data_dir=str(SHARED_DATA_DIR)),
        )
    with open(FIRM_CONFIG_YML, "r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}
    return _dict_to_namespace(raw)


# Loaded firm config. Access as cfg.FIRM.name, cfg.FIRM.research.max_cost_per_run, etc.
FIRM = _load_firm_config()
