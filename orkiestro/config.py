"""Environment configuration (read lazily so tests can override os.environ)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# USD per 1M tokens: OpenRouter list prices (https://openrouter.ai/api/v1/models, read Dec 15, 2026).
# Only a fallback: run costs use the billed cost OpenRouter returns with each response.
MODEL_PRICES = {
    "google/gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50},
    "google/gemini-3.5-flash-lite": {"input": 0.30, "output": 2.50},
    "google/gemini-2.5-flash-lite": {"input": 0.10, "output": 0.40},
}
EMBED_PRICE = 0.15  # google/gemini-embedding-001
EMBED_DIM = 768
PRICES = {**MODEL_PRICES["google/gemini-3.1-flash-lite"], "embed": EMBED_PRICE}  # default model, kept for callers


def prices(model: str) -> dict:
    """Price table for a model; unknown models raise so a cost is never silently wrong."""
    if model not in MODEL_PRICES:
        raise KeyError(f"no price for model {model!r}; add it to MODEL_PRICES")
    return MODEL_PRICES[model]


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def database_url() -> str:
    return env("DATABASE_URL", "postgresql://orkiestro:orkiestro@localhost:5433/orkiestro")


def model() -> str:
    return env("ORK_MODEL", "google/gemini-3.1-flash-lite")


def embed_model() -> str:
    return env("ORK_EMBED_MODEL", "google/gemini-embedding-001")


def run_budget() -> float:
    return float(env("ORK_RUN_BUDGET_USD", "0.25"))


def daily_budget() -> float:
    """Cap on total LLM spend per UTC day across all runs (protects the public demo and the key's limit)."""
    return float(env("ORK_DAILY_BUDGET_USD", "0.10"))


def daily_budget_enforced() -> bool:
    """The daily cap protects the public demo; the eval harness turns it off for its one-off runs."""
    return env("ORK_DAILY_BUDGET_ENFORCE", "1") == "1"


def rate_per_hour() -> int:
    """New deletion requests allowed per visitor per hour (0 = no limit)."""
    return int(env("ORK_RATE_PER_HOUR", "4"))


def demo_mode() -> bool:
    return env("ORK_DEMO_MODE", "1") == "1"


def var_dir() -> Path:
    p = Path(env("ORK_VAR_DIR", "var"))
    return p if p.is_absolute() else ROOT / p


def reader_password() -> str:
    return env("ORK_READER_PASSWORD", "ork_reader_dev")


def executor_password() -> str:
    return env("ORK_EXECUTOR_PASSWORD", "ork_executor_dev")


def llm_timeout() -> float:
    return float(env("ORK_LLM_TIMEOUT_S", "12"))
