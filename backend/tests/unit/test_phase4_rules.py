"""Phase 4: the cash-only wording (D18), the prepaid tool off per brand, the hub, and the metrics maths (D12)."""

import asyncio
from datetime import datetime, timedelta, timezone

import pytest

from app.agent import tools
from app.desk.metrics import MetricsConfig, median_minutes, ratio, rto_avoided
from app.live.hub import DESK, Hub, conversation_topic
from app.templates.messages import TEMPLATES

CASH_ONLY = sorted(k for k in TEMPLATES if k.endswith(".cash_only"))
LANGS = ("en", "hinglish", "hi", "ta", "te", "kn")
ONLINE_WORDS = ("online", "link", "upi", "card", "prepaid", "pay now", "ऑनलाइन", "लिंक", "ஆன்லைன", "இணைப்ப",  # Tamil stems
                "ఆన్లైన్", "లింక్", "ಆನ್ಲೈನ್", "ಲಿಂಕ್")


def test_every_cod_message_has_a_cash_only_twin_in_every_language():
    assert CASH_ONLY == ["opener.COD_NOT_READY.cash_only", "reminder.COD_NOT_READY.cash_only", "rephrase_cod.cash_only"]
    for key in CASH_ONLY:
        assert set(TEMPLATES[key]) == set(LANGS) == set(TEMPLATES[key.removesuffix(".cash_only")])


@pytest.mark.parametrize("key,lang", [(k, lang) for k in CASH_ONLY for lang in LANGS])
def test_cash_only_wording_never_offers_paying_online(key, lang):
    text = TEMPLATES[key][lang].lower()
    assert not any(w in text for w in ONLINE_WORDS), (key, lang)
    assert any(w in TEMPLATES[key.removesuffix(".cash_only")][lang].lower() for w in ONLINE_WORDS)  # the twin does


@pytest.mark.parametrize("lang", LANGS)
def test_cash_only_reminder_keeps_the_stop_line_and_the_opener_leaves_it_out(lang):
    assert "STOP" in TEMPLATES["reminder.COD_NOT_READY.cash_only"][lang]
    assert "STOP" not in TEMPLATES["opener.COD_NOT_READY.cash_only"][lang]  # like every opener (25 Dec)


def test_the_prepaid_tool_is_removed_and_refused_when_the_brand_says_no():
    names = [t["function"]["name"] for t in tools.schemas_for(False)]
    assert "stage_prepaid" not in names and "stage_reattempt" in names
    assert "stage_prepaid" in [t["function"]["name"] for t in tools.schemas_for(True)]
    ctx = tools.ToolContext(now=datetime(2026, 12, 22, 4, 30, tzinfo=timezone.utc), customer_text="pay online",
                            prepaid_allowed=False)
    out = tools.stage_prepaid(ctx, {"day_offset": 2, "slot": "morning"})
    assert out.result["ok"] is False and ctx.staged is None and out.effect is None


def test_rto_estimate_and_sensitivity():
    cfg = MetricsConfig(150, 200, 0.7)
    assert rto_avoided(10, 0.7, cfg) == (1050.0, 1400.0)
    assert rto_avoided(10, 0.5, cfg) == (750.0, 1000.0) and rto_avoided(0, 0.9, cfg) == (0.0, 0.0)


def test_medians_and_ratios():
    assert median_minutes([]) is None
    assert median_minutes([timedelta(minutes=m) for m in (1, 3, 10)]) == 3.0
    assert median_minutes([timedelta(minutes=m) for m in (2, 4)]) == 3.0
    assert ratio(1, 0) is None and ratio(1, 4) == 0.25


async def test_the_hub_fans_out_and_never_blocks():
    hub = Hub(queue_size=2)
    desk, conv, other = hub.subscribe(DESK), hub.subscribe(conversation_topic("c1")), hub.subscribe("conv:c2")
    hub.changed("c1", "message")
    assert desk.get_nowait() == {"type": "changed", "conversation_id": "c1", "kind": "message"}
    assert conv.get_nowait()["kind"] == "message" and other.empty()
    for _ in range(5):
        hub.changed("c1")  # a slow reader drops notices; the writer never waits
    assert desk.qsize() == 2
    hub.unsubscribe(DESK, desk)
    assert hub.subscribers(DESK) == 0
    await asyncio.sleep(0)
