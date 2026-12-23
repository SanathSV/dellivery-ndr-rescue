"""T5: message templates (CONV-04)."""

from datetime import date
from decimal import Decimal

import pytest

from app.rules import language, promises
from app.rules.masking import has_unmasked_digits
from app.rules.slots import DEFAULT
from app.templates import messages as m

VALUES = {
    "name": "Kavya Sharma",
    "brand": "Wakefit",
    "item": "Kurta",
    "amount": "399",
    "last_day": "Fri 25 Dec",
    "slot_text": "Thu 24 Dec, morning (9 AM–12 PM)",
}

ALL = [(t, lang) for t in m.TEMPLATES for lang in m.LANGUAGES]


def test_every_message_type_exists_in_every_language():
    for t, by_lang in m.TEMPLATES.items():
        assert set(by_lang) == set(m.LANGUAGES), t


def test_same_fields_in_every_language():
    for t in m.TEMPLATES:
        fields = {lang: m.fields_of(t, lang) for lang in m.LANGUAGES}
        assert len({frozenset(f) for f in fields.values()}) == 1, (t, fields)


@pytest.mark.parametrize("t, lang", ALL)
def test_renders_completely(t, lang):
    r = m.render(t, lang, **VALUES)
    assert "{" not in r.text and "}" not in r.text
    assert r.template_id == f"{t}.{lang}"


def test_missing_value_is_an_error():
    with pytest.raises(KeyError):
        m.render("booked", "en", slot_text="x")


@pytest.mark.parametrize("t, lang", ALL)
def test_no_template_makes_a_promise(t, lang):
    assert promises.is_safe(m.render(t, lang, **VALUES).text), (t, lang)


@pytest.mark.parametrize("t, lang", ALL)
def test_template_is_written_in_its_language(t, lang):
    text = m.render(t, lang, **{**VALUES, "name": "X"}).text
    assert language.detect(text) == lang, (t, lang, text)


@pytest.mark.parametrize("lang", m.LANGUAGES)
def test_openers_tell_the_customer_about_stop(lang):
    for t in m.TEMPLATES:
        if t.startswith("opener."):
            assert "STOP" in m.TEMPLATES[t][lang]


def test_templates_contain_no_hardcoded_numbers():
    for t, lang in ALL:
        assert not has_unmasked_digits(m.TEMPLATES[t][lang]), (t, lang)


@pytest.mark.parametrize(
    "lang, expected",
    [
        ("en", "Thu 24 Dec, morning (9 AM–12 PM)"),
        ("hinglish", "Thu 24 Dec, subah (9–12 baje)"),
        ("hi", "गुरुवार 24 दिसंबर, सुबह (9–12 बजे)"),
        ("ta", "வியாழன் 24 டிசம்பர், காலை (9–12 மணி)"),
    ],
)
def test_format_slot(lang, expected):
    assert m.format_slot(date(2026, 12, 24), "morning", lang, DEFAULT.hours) == expected


def test_format_slot_evening_en():
    assert m.format_slot(date(2026, 12, 26), "evening", "en", DEFAULT.hours) == "Sat 26 Dec, evening (4 PM–8 PM)"


@pytest.mark.parametrize(
    "amount, text", [(Decimal("399.00"), "399"), (1649, "1,649"), (Decimal("99.5"), "99.50"), (None, "0")]
)
def test_format_amount(amount, text):
    assert m.format_amount(amount) == text
