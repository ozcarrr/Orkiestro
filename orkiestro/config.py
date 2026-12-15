"""Environment configuration (read lazily so tests can override os.environ)."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")

# USD per 1M tokens. One place for all prices.
PRICES = {"input": 0.25, "output": 1.50, "embed": 0.15}


def env(name: str, default: str = "") -> str:
    return os.environ.get(name, default)


def database_url() -> str:
    return env("DATABASE_URL", "postgresql://orkiestro:orkiestro@localhost:5433/orkiestro")


def model() -> str:
    return env("ORK_MODEL", "gemini-3.1-flash-lite")


def embed_model() -> str:
    return env("ORK_EMBED_MODEL", "gemini-embedding-001")


def run_budget() -> float:
    return float(env("ORK_RUN_BUDGET_USD", "0.25"))


def demo_mode() -> bool:
    return env("ORK_DEMO_MODE", "1") == "1"


def var_dir() -> Path:
    p = Path(env("ORK_VAR_DIR", "var"))
    return p if p.is_absolute() else ROOT / p


def reader_password() -> str:
    return env("ORK_READER_PASSWORD", "ork_reader_dev")


def executor_password() -> str:
    return env("ORK_EXECUTOR_PASSWORD", "ork_executor_dev")
