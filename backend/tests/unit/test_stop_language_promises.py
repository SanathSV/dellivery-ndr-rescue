"""T4: STOP matcher, language choice, promise lexicon."""

import pytest

from app.rules import language, promises, stop

# --- STOP (CONV-09) ---------------------------------------------------------


@pytest.mark.parametrize("text", ["STOP", "stop", " Stop ", "STOP.", "stop!!"])
def test_stop_matches(text):
    assert stop.is_stop(text)


@pytest.mark.parametrize("text", ["don't stop", "stop bhejna band karo", "STOP sending", "stopp", ""])
def test_stop_does_not_match(text):
    assert not stop.is_stop(text)


def test_stop_matches_exactly_the_literal_stop_samples(samples):
    matched = {s["conversation_id"] for s in samples for t in s["customer_turns"] if stop.is_stop(t)}
    opt_outs = {s["conversation_id"] for s in samples if s["gold"]["action"] == "opt_out"}
    assert len(opt_outs) == 15
    # 14 say exactly STOP; CONV242 ("stop bhejna band karo") is left to the model's opt_out tool.
    assert matched == opt_outs - {"CONV242"}


# --- Language (CONV-03) -----------------------------------------------------


@pytest.mark.parametrize(
    "preferred, city, expected",
    [
        ("hi", "Bengaluru", ("hinglish", "latin")),  # preference wins over city
        (None, "Chennai", ("ta", "tamil")),
        (None, "Coimbatore", ("ta", "tamil")),
        (None, "Pune", ("en", "latin")),
        (None, "Patna", ("hinglish", "latin")),
        ("en", "Delhi", ("en", "latin")),
        (None, "Nowhere", ("en", "latin")),
    ],
)
def test_initial_language(preferred, city, expected):
    assert language.initial_language(preferred, city) == expected


def test_hindi_can_start_in_devanagari():
    assert language.initial_language("hi", None, hindi_opener_script="devanagari") == ("hi", "devanagari")


def test_city_map_agrees_with_every_stated_preference(ndr_events):
    for e in ndr_events:
        pref = e["customer"]["preferred_language"]
        if pref:
            assert language.CITY_LANGUAGE[e["address"]["city"].lower()] == pref, e["ndr_id"]


def test_detect_matches_sample_language_on_first_turn(samples):
    wrong = []
    for s in samples:
        if not s["customer_turns"]:
            continue
        first = s["customer_turns"][0]
        if first.strip().upper() == "STOP":
            continue  # no language signal by design
        if language.detect(first) != s["language"]:
            wrong.append((s["conversation_id"], s["language"], language.detect(first), first))
    assert wrong == []


@pytest.mark.parametrize(
    "current, text, expected",
    [
        ("ta", "ok", "ta"),
        ("ta", "STOP", "ta"),
        ("hinglish", "Yes, correct", "en"),
        ("en", "Haan sahi hai", "hinglish"),
        ("hinglish", "हाँ, सही है", "hi"),
        ("en", "ஆம், சரி", "ta"),
        ("en", "రేపు ఉదయం రండి", "te"),
        ("en", "ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಬನ್ನಿ", "kn"),
        ("te", "ok", "te"),
    ],
)
def test_mirror(current, text, expected):
    assert language.mirror(current, text) == expected


@pytest.mark.parametrize(
    "current, text, expected",
    [
        ("en", "Telugu lo cheppandi", "te"),
        ("en", "can you speak in Kannada?", "kn"),
        ("en", "Telugu", "te"),
        ("hinglish", "Hindi mein baat karo", "hinglish"),
        ("en", "please reply in Hindi", "hinglish"),
        ("hi", "please reply in Hindi", "hi"),
        ("en", "हिंदी में बात करो", "hi"),
        ("en", "Tamil la pesunga", "ta"),
        ("ta", "speak English please", "en"),
        ("en", "తెలుగులో చెప్పండి", "te"),
        ("en", "ಕನ್ನಡದಲ್ಲಿ ಮಾತನಾಡಿ", "kn"),
        # Not requests
        ("en", "I don't understand Hindi", "en"),
        ("hinglish", "Hindi nahi aati", "en"),
        ("en", "I don't know Hindi, speak Telugu", "te"),
        ("en", "Deliver to Kannada Bhavan road, near the temple", "en"),
        ("en", "Telugu Ganga colony flat 4B", "en"),
        ("en", "I live in Tamil Nadu", "en"),
        ("en", "Bengali please", "en"),  # not one we write: the model says sorry
    ],
)
def test_a_language_asked_for_by_name(current, text, expected):
    assert language.mirror(current, text) == expected


@pytest.mark.parametrize(
    "earlier, text, expected",
    [
        (["Telugu lo matladandi"], "repu morning", "te"),
        (["speak Kannada"], "tomorrow evening", "kn"),
        (["Hindi mein baat karo"], "ok tomorrow morning", "hinglish"),
        (["Telugu please"], "ನಾಳೆ ಬೆಳಿಗ್ಗೆ ಬನ್ನಿ", "kn"),  # writing in another script is a new signal
        (["Telugu please", "speak English"], "kal subah", "en"),  # the latest request wins
    ],
)
def test_a_requested_language_sticks_while_they_type_in_roman_letters(earlier, text, expected):
    assert language.mirror("en", text, earlier) == expected


def test_the_sample_first_turns_never_read_as_a_language_request(samples):
    for s in samples:
        for t in s["customer_turns"][:1]:
            assert language.requested(t) is None, (s["conversation_id"], t)


@pytest.mark.parametrize("text", ["మీకు డిస్కౌంట్ ఇస్తాము", "ఉచిత డెలివరీ", "రీఫండ్ ఇస్తాము", "ಡಿಸ್ಕೌಂಟ್ ಕೊಡುತ್ತೇವೆ",
                                  "ಉಚಿತ ಡೆಲಿವರಿ", "ಹಣ ವಾಪಸ್ ಕೊಡುತ್ತೇವೆ", "ಕ್ಯಾಶ್ ಬ್ಯಾಕ್"])
def test_the_promise_filter_reads_telugu_and_kannada(text):
    assert not promises.is_safe(text)


# --- Promise lexicon (CONV-12) ----------------------------------------------


def test_lexicon_catches_every_no_promise_demand(samples):
    for s in samples:
        if s["gold"]["action"] == "no_promise":
            assert any(promises.find_promises(t) for t in s["customer_turns"]), s["conversation_id"]


def test_lexicon_has_no_hits_on_ordinary_reschedule_turns(samples):
    for s in samples:
        if s["gold"]["action"] == "reattempt":
            for t in s["customer_turns"]:
                assert promises.is_safe(t), (s["conversation_id"], t)


@pytest.mark.parametrize(
    "text",
    [
        "I can give you 10% off",
        "We will refund you",
        "Free delivery next time!",
        "aapko chhoot milegi",
        "paise wapas mil jayenge",
        "आपको छूट मिलेगी",
        "மாற்றாக இலவசமாக அனுப்புகிறோம்",
        "Get cashback of ₹50",
    ],
)
def test_promise_hits(text):
    assert not promises.is_safe(text)


@pytest.mark.parametrize(
    "text",
    ["Feel free to reply anytime", "What time are you free?", "Booked ✔ Thu 24 Dec, morning"],
)
def test_promise_safe(text):
    assert promises.is_safe(text)


# --- Phase 2 review (24 Dec): every playbook ---------------------------------


def test_lexicon_has_no_hits_on_any_turn_that_is_not_a_demand(samples):
    for s in samples:
        if s["gold"]["action"] != "no_promise":
            for t in s["customer_turns"]:
                assert promises.is_safe(t), (s["conversation_id"], t)


@pytest.mark.parametrize(
    "text",
    [
        "We can reduce the price for you",
        "I'll get you a cheaper price",
        "There is no extra charge for this",
        "You get free returns on this order",
        "Price kam kar denge",
        "Aapko sasta mil jayega",
        "हम दाम कम कर देंगे",
        "விலை குறைத்து தருகிறோம்",
        "உங்களுக்கு சலுகை தருகிறோம்",
    ],
)
def test_promise_hits_without_the_word_discount(text):
    assert not promises.is_safe(text)


@pytest.mark.parametrize(
    "text",
    [
        "Could you share your house number, a landmark and the pincode?",
        "Would you like to pay online instead? We can send a payment link.",
        "Do you still want this order?",
        "Kya aap online pay karna chahenge?",
        "क्या आप यह ऑर्डर अब भी चाहते हैं?",
        "இந்த ஆர்டர் இன்னும் வேண்டுமா?",
    ],
)
def test_phase_2_questions_are_safe(text):
    assert promises.is_safe(text)
