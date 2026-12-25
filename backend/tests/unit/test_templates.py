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
    "address_text": "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, Pune 411021",
    "payment_link": "https://pay.dellivery.example/DLVTEST01",
    "pincode": "41102",
    "ops_contact": "support@dellivery.example",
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
def test_openers_are_short_and_leave_stop_out(lang):
    """25 Dec (user): the first message doesn't mention STOP and stays short. STOP still works at any
    time (CONV-09); the reminders and the chat page still mention it."""
    cap = 330 if lang in ("ta", "te", "kn") else 300  # Tamil, Telugu and Kannada words are longer in characters
    for t in m.TEMPLATES:
        if t.startswith("opener."):
            text = m.render(t, lang, **VALUES).text
            assert "STOP" not in text and len(text) <= cap, (t, lang, len(text))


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
        ("te", "గురువారం 24 డిసెంబర్, ఉదయం (9–12 గంటలు)"),
        ("kn", "ಗುರುವಾರ 24 ಡಿಸೆಂಬರ್, ಬೆಳಿಗ್ಗೆ (9–12 ಗಂಟೆ)"),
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


# --- Phase 2 (PHASE_02 T2) ---------------------------------------------------

PHASE_2_TYPES = [
    "opener.ADDRESS_ISSUE", "opener.COD_NOT_READY", "opener.CUSTOMER_REFUSED",
    "readback.address", "readback.prepaid", "readback.rto",
    "booked_address", "booked_prepaid", "payment_link_holding", "rto_confirmed",
    "ask_pincode_again", "pincode_not_serviceable", "pincode_not_serviceable_desk", "close_polite",
    "rephrase_address", "rephrase_cod", "rephrase_refused",
]


def test_phase_2_message_types_exist():
    assert set(PHASE_2_TYPES) <= set(m.TEMPLATES)


def test_every_reason_in_the_data_has_an_opener_that_core_can_fill(ndr_events):
    # core.py fills openers with exactly these values
    given = {"name", "brand", "item", "amount", "last_day"}
    for reason in {e["reason_code"] for e in ndr_events}:
        for lang in m.LANGUAGES:
            assert m.fields_of(f"opener.{reason}", lang) <= given, (reason, lang)


@pytest.mark.parametrize("t", [t for t in m.TEMPLATES if t.startswith("readback.")])
def test_every_readback_asks_for_a_yes_or_no(t):
    words = {"en": "yes or no", "hinglish": "Haan ya nahi", "hi": "हाँ या नहीं", "ta": "ஆம் அல்லது இல்லை",
             "te": "అవును లేదా కాదు", "kn": "ಹೌದು ಅಥವಾ ಇಲ್ಲ"}
    for lang in m.LANGUAGES:
        assert words[lang] in m.TEMPLATES[t][lang], (t, lang)


def test_the_payment_link_and_the_ops_contact_always_reach_the_customer():
    for lang in m.LANGUAGES:
        assert "payment_link" in m.fields_of("booked_prepaid", lang)
        assert "payment_link" in m.fields_of("payment_link_holding", lang)
        assert "ops_contact" in m.fields_of("close_polite", lang)
        assert "address_text" in m.fields_of("booked_address", lang)


@pytest.mark.parametrize(
    "lang, expected",
    [
        ("en", "Flat 302, Shanti Apartments, Sector 21, near SBI ATM, Pune 411021"),
        ("hinglish", "Flat 302, Shanti Apartments, Sector 21, SBI ATM ke paas, Pune 411021"),
        ("hi", "Flat 302, Shanti Apartments, Sector 21, SBI ATM के पास, Pune 411021"),
        ("ta", "Flat 302, Shanti Apartments, Sector 21, SBI ATM அருகில், Pune 411021"),
        ("te", "Flat 302, Shanti Apartments, Sector 21, SBI ATM దగ్గర, Pune 411021"),
        ("kn", "Flat 302, Shanti Apartments, Sector 21, SBI ATM ಹತ್ತಿರ, Pune 411021"),
    ],
)
def test_format_address(lang, expected):
    assert m.format_address("Flat 302, Shanti Apartments, Sector 21", "SBI ATM", "Pune", "411021", lang) == expected


def test_format_address_without_a_landmark_or_city():
    assert m.format_address("House 14, 2nd Cross", "", None, "411021", "en") == "House 14, 2nd Cross, 411021"


def test_the_models_copy_of_an_address_readback_has_no_digits():
    address = m.format_address("Flat [N1], Shanti Apartments, Sector [N2]", "SBI ATM", "[CITY]", "[PIN1]", "ta")
    r = m.render("readback.address", "ta", brand="Wakefit", address_text=address, slot_text="[SLOT]")
    assert not has_unmasked_digits(r.text)


def test_the_ops_contact_is_a_setting_with_a_placeholder_default(monkeypatch):
    from app.config import Settings

    monkeypatch.delenv("OPS_CONTACT", raising=False)
    assert Settings(_env_file=None).ops_contact == "support@dellivery.example"
    monkeypatch.setenv("OPS_CONTACT", "help@example.org")
    assert Settings(_env_file=None).ops_contact == "help@example.org"


# --- Phase 3: the one reminder (PHASE_03 D3) ----------------------------------------------------

REMINDERS = [t for t in m.TEMPLATES if t.startswith("reminder.")]


def test_every_reason_has_its_own_reminder_plus_readback_and_general(ndr_events):
    reasons = {e["reason_code"] for e in ndr_events}
    assert reasons <= set(m.REMINDER_REASONS)
    assert set(REMINDERS) == ({f"reminder.{r}" for r in m.REMINDER_REASONS} | {"reminder.readback", "reminder.general"}
                              | {"reminder.COD_NOT_READY.cash_only"})  # PHASE_04 D18


@pytest.mark.parametrize("lang", m.LANGUAGES)
def test_reminders_tell_the_customer_about_stop_and_never_use_the_name(lang):
    for t in REMINDERS:
        assert "STOP" in m.TEMPLATES[t][lang], (t, lang)
        assert "name" not in m.fields_of(t, lang), (t, lang)


def test_reminders_only_need_what_core_fills():
    for t in REMINDERS:
        for lang in m.LANGUAGES:
            assert m.fields_of(t, lang) <= {"brand", "item", "last_day"}, (t, lang)


def test_the_readback_reminder_asks_for_a_yes_or_no():
    words = {"en": "yes or no", "hinglish": "Haan ya nahi", "hi": "हाँ या नहीं", "ta": "ஆம் அல்லது இல்லை",
             "te": "అవును లేదా కాదు", "kn": "ಹೌದು ಅಥವಾ ಇಲ್ಲ"}
    for lang in m.LANGUAGES:
        assert words[lang] in m.TEMPLATES["reminder.readback"][lang], lang


def test_a_yes_after_the_readback_reminder_still_confirms():
    from app.agent.harness import READBACK_TEMPLATES

    assert all(f"reminder.readback.{lang}".startswith(READBACK_TEMPLATES) for lang in m.LANGUAGES)
    assert not "reminder.general.en".startswith(READBACK_TEMPLATES)
