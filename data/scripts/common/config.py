"""환경변수(.env) 로딩과 경로 상수."""
from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

DATA_DIR = Path(__file__).resolve().parents[2]
RAW_DIR = DATA_DIR / "raw"
PROCESSED_DIR = DATA_DIR / "processed"
SEED_DIR = DATA_DIR / "seed"

load_dotenv(DATA_DIR / ".env")


def env(name: str, default: str | None = None, required: bool = False) -> str:
    value = os.getenv(name, default)
    if required and not value:
        raise SystemExit(f"[config] .env 에 {name} 값이 없습니다. data/.env.example 참고")
    return value or ""
