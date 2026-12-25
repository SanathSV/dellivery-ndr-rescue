"""Phase 2 T1: booking-claim and self-confirm lexicon for the new playbooks (R1, R7)."""

import pytest

from app.rules.claims import find_claims, find_self_confirmation


@pytest.mark.parametrize(
    "text",
    [
        "Your address has been updated",
        "I've updated the address",
        "The payment link has been sent",
        "I have sent you the payment link",
        "Your order has been cancelled",
        "The parcel will be returned to the seller",
        "Return has been initiated",
        "Address update ho gaya",
        "Link bhej diya hai",
        "Order cancel kar diya",
        "Hum return kar denge",
        "पता अपडेट हो गया",
        "लिंक भेज दिया है",
        "ऑर्डर रद्द हो जाएगा",
        "முகவரி புதுப்பிக்கப்பட்டது",
        "இணைப்பு அனுப்பப்பட்டது",
        "ஆர்டர் ரத்து செய்யப்பட்டது",
        "பார்சல் திருப்பி அனுப்பப்படும்",
        "మీ ఆర్డర్ బుక్ చేశాము",
        "లింక్ పంపాము",
        "ఆర్డర్ రద్దు చేశాము",
        "ನಿಮ್ಮ ಆರ್ಡರ್ ಬುಕ್ ಆಗಿದೆ",
        "ಲಿಂಕ್ ಕಳುಹಿಸಲಾಗಿದೆ",
        "ವಿಳಾಸ ಬದಲಾಯಿಸಲಾಗಿದೆ",
    ],
)
def test_claims_of_phase_2_actions_are_caught(text):
    assert find_claims(text)


@pytest.mark.parametrize(
    "text",
    [
        "Could you share your house number, a landmark and the pincode?",
        "That pincode looks incomplete. Could you send all 6 digits?",
        "Would you like to pay online instead?",
        "Do you still want this order, or should we return it?",
        "Kya aap ise wapas bhejna chahte hain?",
        "Kripya apna pincode bhejiye",
        "क्या आप ऑनलाइन भुगतान करना चाहेंगे?",
        "உங்கள் பின்கோடு அனுப்புங்கள்",
        "మీ పిన్ కోడ్ పంపండి",
        "ఏ రోజు వీలవుతుంది?",
        "ನಿಮ್ಮ ಪಿನ್ ಕೋಡ್ ಕಳುಹಿಸಿ",
        "ಯಾವ ದಿನ ಅನುಕೂಲ?",
    ],
)
def test_ordinary_questions_are_not_claims(text):
    assert not find_claims(text)


@pytest.mark.parametrize(
    "text",
    ["Shall I update the address?", "Should I cancel it?", "Should I send the link?", "Address update kar du?",
     "Order cancel kar dein?"],
)
def test_the_model_asking_for_a_yes_itself_is_caught(text):
    assert find_self_confirmation(text)
