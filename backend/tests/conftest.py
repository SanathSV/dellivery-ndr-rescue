import json
from datetime import datetime

import pytest

from app.clock import IST
from app.config import REPO_ROOT


def ist(y: int, m: int, d: int, hh: int = 0, mm: int = 0) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=IST)


@pytest.fixture(scope="session")
def samples() -> list[dict]:
    path = REPO_ROOT / "data" / "sample_conversations.jsonl"
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]


@pytest.fixture(scope="session")
def ndr_events() -> list[dict]:
    path = REPO_ROOT / "data" / "ndr_events.jsonl"
    with open(path, encoding="utf-8") as f:
        return [json.loads(line) for line in f if line.strip()]
