"""Reworded opt-out safety net: catches the sample and our cases, never fires on other sample turns."""

import json

import pytest

from app.config import REPO_ROOT
from app.rules.optout import looks_like_opt_out


@pytest.mark.parametrize("text", [
    "stop bhejna band karo", "please stop messaging me", "don't text me again", "message mat bhejo",
    "मुझे और मैसेज मत भेजो", "எனக்கு மெசேஜ் அனுப்ப வேண்டாம்", "unsubscribe",
    "దయచేసి మెసేజ్ పంపకండి", "ನನಗೆ ಮೆಸೇಜ್ ಕಳುಹಿಸಬೇಡಿ",
])
def test_reworded_opt_outs(text):
    assert looks_like_opt_out(text)


@pytest.mark.parametrize("text", [
    "stop wasting my time", "don't call, just deliver tomorrow", "kal mat aana, parso aana", "परेशान मत करो",
    "தொல்லை செய்யாதீர்கள்", "nahi chahiye",
])
def test_not_opt_outs(text):
    assert not looks_like_opt_out(text)


def test_no_false_positives_in_the_300_samples():
    rows = [json.loads(line) for line in (REPO_ROOT / "data" / "sample_conversations.jsonl").read_text(
        encoding="utf-8").splitlines() if line.strip()]
    wrong = [t for r in rows if r["gold"]["action"] != "opt_out" for t in r["customer_turns"] if looks_like_opt_out(t)]
    assert wrong == []
