"""Fixed bot messages (CONV-04), Phase 1, 2 and 3 sets, in en / hi / hinglish / ta, plus te / kn.

Code fills every value ({name}, {brand}, {item}, {amount}, dates, {address_text},
{payment_link}, {pincode}, {ops_contact}). The model never writes these. Template ids look like "readback.reattempt.ta" and are
stored on each outgoing message.

Native-speaker review of the hi and ta wording is still pending (PROGRESS.md). Telugu (te) and
Kannada (kn) were added on 25 Dec (user, "just in case"): they are used only after a customer writes
in them or asks for them by name, are not covered by the model test, and need a native speaker's review.
"""

from __future__ import annotations

import string
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

LANGUAGES = ("en", "hi", "hinglish", "ta", "te", "kn")

TEMPLATES: dict[str, dict[str, str]] = {
    "opener.CUSTOMER_NOT_REACHABLE": {
        "en": (
            "Hi {name}, Dellivery here about your {brand} order ({item}, ₹{amount} COD). Our "
            "courier couldn't reach you. When should we come again? Tell us a day up to "
            "{last_day}: morning, afternoon or evening."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Aapke {brand} order ({item}, ₹{amount} COD) ke "
            "liye courier aapse sampark nahi kar paaya. Dobara kab aayein? {last_day} tak ka din "
            "batayein: subah, dopahar ya shaam."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। आपके {brand} ऑर्डर ({item}, ₹{amount} कैश "
            "ऑन डिलीवरी) के लिए कूरियर आपसे संपर्क नहीं कर पाया। हम दोबारा कब आएँ? {last_day} तक "
            "का दिन बताइए: सुबह, दोपहर या शाम।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. உங்கள் {brand} ஆர்டர் ({item}, ₹{amount} "
            "கேஷ் ஆன் டெலிவரி): கூரியரால் உங்களைத் தொடர்பு கொள்ள முடியவில்லை. மீண்டும் எப்போது "
            "வரலாம்? எந்த நாள் ({last_day} வரை), காலை, மதியம் அல்லது மாலை என்று சொல்லுங்கள்."
        ),
        "te": (
            "నమస్కారం {name}, Dellivery నుండి సందేశం. మీ {brand} ఆర్డర్ ({item}, ₹{amount} COD) కోసం కొరియర్ "
            "మిమ్మల్ని సంప్రదించలేకపోయారు. మళ్ళీ ఎప్పుడు రావాలి? {last_day} లోపు ఒక రోజు చెప్పండి: ఉదయం, "
            "మధ్యాహ్నం లేదా సాయంత్రం."
        ),
        "kn": (
            "ನಮಸ್ಕಾರ {name}, Dellivery ಕಡೆಯಿಂದ ಸಂದೇಶ. ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}, ₹{amount} COD) ಗಾಗಿ "
            "ಕೊರಿಯರ್ ನಿಮ್ಮನ್ನು ಸಂಪರ್ಕಿಸಲು ಆಗಲಿಲ್ಲ. ಮತ್ತೆ ಯಾವಾಗ ಬರಬೇಕು? {last_day} ಒಳಗೆ ಒಂದು ದಿನ ಹೇಳಿ: "
            "ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ."
        ),
    },
    "opener.FUTURE_DELIVERY_REQUESTED": {
        "en": (
            "Hi {name}, Dellivery here about your {brand} order ({item}, ₹{amount} COD). You "
            "asked us to come later. Which day up to {last_day} suits you: morning, afternoon or "
            "evening?"
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Aapne {brand} order ({item}, ₹{amount} COD) ke "
            "liye baad mein aane ko kaha tha. {last_day} tak kaunsa din theek rahega: subah, "
            "dopahar ya shaam?"
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। आपने {brand} ऑर्डर ({item}, ₹{amount} कैश "
            "ऑन डिलीवरी) के लिए बाद में आने को कहा था। {last_day} तक कौन सा दिन ठीक रहेगा: सुबह, "
            "दोपहर या शाम?"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. உங்கள் {brand} ஆர்டருக்கு ({item}, "
            "₹{amount} கேஷ் ஆன் டெலிவரி) பிறகு வரச் சொன்னீர்கள். எந்த நாள் ({last_day} வரை) வசதி: "
            "காலை, மதியம் அல்லது மாலை?"
        ),
        "te": (
            "నమస్కారం {name}, Dellivery నుండి సందేశం. మీ {brand} ఆర్డర్ ({item}, ₹{amount} COD) తర్వాత "
            "తీసుకురమ్మని మీరు అడిగారు. {last_day} లోపు ఏ రోజు వీలవుతుంది: ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం?"
        ),
        "kn": (
            "ನಮಸ್ಕಾರ {name}, Dellivery ಕಡೆಯಿಂದ ಸಂದೇಶ. ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}, ₹{amount} COD) ಅನ್ನು ನಂತರ "
            "ತರಲು ನೀವು ಕೇಳಿದ್ದೀರಿ. {last_day} ಒಳಗೆ ಯಾವ ದಿನ ಅನುಕೂಲ: ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ?"
        ),
    },
    "readback.reattempt": {
        "en": "Just to confirm: we'll deliver your {brand} order on {slot_text}. Is that correct? Reply yes or no.",
        "hinglish": "Confirm kar dein: aapka {brand} order {slot_text} ko deliver hoga. Sahi hai? Haan ya nahi likhein.",
        "hi": "पुष्टि कर दीजिए: आपका {brand} ऑर्डर {slot_text} को डिलीवर होगा। क्या यह सही है? हाँ या नहीं लिखें।",
        "ta": (
            "உறுதிப்படுத்துங்கள்: உங்கள் {brand} ஆர்டர் {slot_text} அன்று டெலிவரி செய்யப்படும். "
            "இது சரியா? ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள்."
        ),
        "te": (
            "నిర్ధారించండి: మీ {brand} ఆర్డర్ {slot_text} కి డెలివరీ అవుతుంది. ఇది సరైనదేనా? అవును లేదా కాదు "
            "అని జవాబు ఇవ్వండి."
        ),
        "kn": (
            "ದೃಢೀಕರಿಸಿ: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ {slot_text} ರಂದು ಡೆಲಿವರಿ ಆಗುತ್ತದೆ. ಇದು ಸರಿಯೇ? ಹೌದು ಅಥವಾ ಇಲ್ಲ "
            "ಎಂದು ಉತ್ತರಿಸಿ."
        ),
    },
    # The customer asked for a slot we can't book; code offers the nearest one and asks for a yes.
    "readback.alternative": {
        "en": "That slot isn't available. The nearest one is {slot_text}. Shall we deliver your {brand} order then? Reply yes or no.",
        "hinglish": "Woh slot available nahi hai. Sabse nazdeeki slot {slot_text} hai. Kya aapka {brand} order tab deliver karein? Haan ya nahi likhein.",
        "hi": "वह समय उपलब्ध नहीं है। सबसे नज़दीकी समय {slot_text} है। क्या आपका {brand} ऑर्डर तब डिलीवर करें? हाँ या नहीं लिखें।",
        "ta": (
            "அந்த நேரம் கிடைக்கவில்லை. அருகிலுள்ள நேரம் {slot_text}. அப்போது உங்கள் {brand} ஆர்டரை "
            "டெலிவரி செய்யலாமா? ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள்."
        ),
        "te": (
            "ఆ సమయం అందుబాటులో లేదు. దగ్గరి సమయం {slot_text}. అప్పుడు మీ {brand} ఆర్డర్ డెలివరీ చేయమంటారా? "
            "అవును లేదా కాదు అని జవాబు ఇవ్వండి."
        ),
        "kn": (
            "ಆ ಸಮಯ ಲಭ್ಯವಿಲ್ಲ. ಹತ್ತಿರದ ಸಮಯ {slot_text}. ಆಗ ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ಡೆಲಿವರಿ ಮಾಡೋಣವೇ? ಹೌದು ಅಥವಾ "
            "ಇಲ್ಲ ಎಂದು ಉತ್ತರಿಸಿ."
        ),
    },
    "booked": {
        "en": "Booked ✔ {slot_text}. Please keep ₹{amount} ready for cash on delivery. Thank you!",
        "hinglish": "Booked ✔ {slot_text}. Kripya ₹{amount} cash tayyar rakhein. Dhanyavaad!",
        "hi": "बुक हो गया ✔ {slot_text}। कृपया ₹{amount} नकद तैयार रखें। धन्यवाद!",
        "ta": "பதிவு செய்யப்பட்டது ✔ {slot_text}. தயவுசெய்து ₹{amount} பணத்தைத் தயாராக வைத்திருங்கள். நன்றி!",
        "te": "బుక్ అయింది ✔ {slot_text}. దయచేసి ₹{amount} నగదు సిద్ధంగా ఉంచండి. ధన్యవాదాలు!",
        "kn": "ಬುಕ್ ಆಗಿದೆ ✔ {slot_text}. ದಯವಿಟ್ಟು ₹{amount} ನಗದು ಸಿದ್ಧವಾಗಿಡಿ. ಧನ್ಯವಾದಗಳು!",
    },
    "date_moved": {
        "en": (
            "Booked ✔ {slot_text}. The courier couldn't take the earlier date, so this is the next "
            "available day. If it doesn't suit you, reply here and our team will help."
        ),
        "hinglish": (
            "Booked ✔ {slot_text}. Courier pehle wali date nahi le paaya, isliye yeh agla available "
            "din hai. Agar yeh theek nahi hai to yahin reply karein, hamari team madad karegi."
        ),
        "hi": (
            "बुक हो गया ✔ {slot_text}। कूरियर पहले वाली तारीख नहीं ले सका, इसलिए यह अगला उपलब्ध दिन है। "
            "अगर यह ठीक नहीं है तो यहीं जवाब दें, हमारी टीम मदद करेगी।"
        ),
        "ta": (
            "பதிவு செய்யப்பட்டது ✔ {slot_text}. முந்தைய தேதியை கூரியரால் ஏற்க முடியவில்லை, அதனால் "
            "இது அடுத்த கிடைக்கும் நாள். இது உங்களுக்குச் சரியில்லை என்றால் இங்கே பதில் "
            "அனுப்புங்கள், எங்கள் குழு உதவும்."
        ),
        "te": (
            "బుక్ అయింది ✔ {slot_text}. ముందు అడిగిన తేదీని కొరియర్ తీసుకోలేకపోయారు, అందుకే ఇది తదుపరి "
            "అందుబాటులో ఉన్న రోజు. ఇది మీకు సరిపోకపోతే ఇక్కడే జవాబు ఇవ్వండి, మా టీమ్ సహాయం చేస్తుంది."
        ),
        "kn": (
            "ಬುಕ್ ಆಗಿದೆ ✔ {slot_text}. ಹಿಂದಿನ ದಿನಾಂಕವನ್ನು ಕೊರಿಯರ್ ತೆಗೆದುಕೊಳ್ಳಲು ಆಗಲಿಲ್ಲ, ಆದ್ದರಿಂದ ಇದು ಮುಂದಿನ "
            "ಲಭ್ಯವಿರುವ ದಿನ. ಇದು ನಿಮಗೆ ಸರಿಹೊಂದದಿದ್ದರೆ ಇಲ್ಲೇ ಉತ್ತರಿಸಿ, ನಮ್ಮ ತಂಡ ಸಹಾಯ ಮಾಡುತ್ತದೆ."
        ),
    },
    "already_booked": {
        "en": "You're already booked for {slot_text}. No change needed.",
        "hinglish": "Aapka order pehle se {slot_text} ke liye booked hai. Kuch badalne ki zaroorat nahi.",
        "hi": "आपका ऑर्डर पहले से {slot_text} के लिए बुक है। कुछ बदलने की ज़रूरत नहीं है।",
        "ta": "உங்கள் ஆர்டர் ஏற்கனவே {slot_text} அன்றுக்குப் பதிவு செய்யப்பட்டுள்ளது. மாற்றம் தேவையில்லை.",
        "te": "మీ ఆర్డర్ ఇప్పటికే {slot_text} కి బుక్ అయి ఉంది. ఏ మార్పు అవసరం లేదు.",
        "kn": "ನಿಮ್ಮ ಆರ್ಡರ್ ಈಗಾಗಲೇ {slot_text} ಗೆ ಬುಕ್ ಆಗಿದೆ. ಯಾವುದೇ ಬದಲಾವಣೆ ಬೇಕಿಲ್ಲ.",
    },
    "optout_confirmed": {
        "en": "Done. You've been opted out and we won't message you again.",
        "hinglish": "Ho gaya. Aapko opt-out kar diya gaya hai, ab aapko aur messages nahi bheje jayenge.",
        "hi": "हो गया। आपको ऑप्ट-आउट कर दिया गया है, अब आपको और संदेश नहीं भेजे जाएँगे।",
        "ta": "முடிந்தது. நீங்கள் விலகிவிட்டீர்கள், இனி உங்களுக்குச் செய்திகள் அனுப்பப்படாது.",
        "te": "సరే. మీరు ఆప్ట్-అవుట్ అయ్యారు, ఇకపై మీకు సందేశాలు పంపము.",
        "kn": "ಆಯಿತು. ನೀವು ಆಪ್ಟ್-ಔಟ್ ಆಗಿದ್ದೀರಿ, ಇನ್ನು ಮುಂದೆ ನಿಮಗೆ ಸಂದೇಶಗಳನ್ನು ಕಳುಹಿಸುವುದಿಲ್ಲ.",
    },
    "desk_handoff": {
        "en": "Thanks. I'm passing this to our delivery team, and they'll reply to you here.",
        "hinglish": "Dhanyavaad. Hum yeh hamari delivery team ko bhej rahe hain, woh aapko yahin jawab denge.",
        "hi": "धन्यवाद। हम इसे अपनी डिलीवरी टीम को भेज रहे हैं, वे आपको यहीं जवाब देंगे।",
        "ta": "நன்றி. இதை எங்கள் டெலிவரி குழுவிடம் அனுப்புகிறோம், அவர்கள் இங்கேயே உங்களுக்குப் பதில் அளிப்பார்கள்.",
        "te": "ధన్యవాదాలు. దీన్ని మా డెలివరీ టీమ్ కి పంపుతున్నాము, వారు ఇక్కడే మీకు జవాబు ఇస్తారు.",
        "kn": "ಧನ್ಯವಾದಗಳು. ಇದನ್ನು ನಮ್ಮ ಡೆಲಿವರಿ ತಂಡಕ್ಕೆ ಕಳುಹಿಸುತ್ತಿದ್ದೇವೆ, ಅವರು ಇಲ್ಲೇ ನಿಮಗೆ ಉತ್ತರಿಸುತ್ತಾರೆ.",
    },
    "holding": {
        "en": "Confirming with the courier. We'll update you here shortly.",
        "hinglish": "Courier se confirm kar rahe hain. Thodi der mein yahin update denge.",
        "hi": "कूरियर से पुष्टि कर रहे हैं। थोड़ी देर में यहीं जानकारी देंगे।",
        "ta": "கூரியருடன் உறுதிசெய்து கொண்டிருக்கிறோம். விரைவில் இங்கே தெரிவிப்போம்.",
        "te": "కొరియర్ తో నిర్ధారిస్తున్నాము. త్వరలో ఇక్కడే తెలియజేస్తాము.",
        "kn": "ಕೊರಿಯರ್ ಜೊತೆ ದೃಢೀಕರಿಸುತ್ತಿದ್ದೇವೆ. ಸ್ವಲ್ಪ ಹೊತ್ತಿನಲ್ಲಿ ಇಲ್ಲೇ ತಿಳಿಸುತ್ತೇವೆ.",
    },
    "promise_safe": {
        "en": (
            "Sorry, we can't change the price or charges on this order. We can arrange a new "
            "delivery slot, or a return if you no longer want it."
        ),
        "hinglish": (
            "Maaf kijiye, is order ki keemat ya charges badle nahi ja sakte. Hum naya delivery slot "
            "de sakte hain, ya agar aapko order nahi chahiye to return."
        ),
        "hi": (
            "क्षमा करें, इस ऑर्डर की कीमत या शुल्क नहीं बदले जा सकते। हम नया डिलीवरी समय तय कर सकते "
            "हैं, या अगर आपको ऑर्डर नहीं चाहिए तो रिटर्न।"
        ),
        "ta": (
            "மன்னிக்கவும், இந்த ஆர்டரின் விலை அல்லது கட்டணத்தை மாற்ற முடியாது. புதிய டெலிவரி "
            "நேரத்தை ஏற்பாடு செய்யலாம், அல்லது ஆர்டர் வேண்டாமென்றால் திருப்பி அனுப்பலாம்."
        ),
        "te": (
            "క్షమించండి, ఈ ఆర్డర్ ధర లేదా ఛార్జీలను మార్చలేము. కొత్త డెలివరీ సమయం ఏర్పాటు చేయగలము, లేదా మీకు "
            "ఆర్డర్ వద్దంటే సెల్లర్ కి తిరిగి పంపగలము."
        ),
        "kn": (
            "ಕ್ಷಮಿಸಿ, ಈ ಆರ್ಡರಿನ ಬೆಲೆ ಅಥವಾ ಶುಲ್ಕಗಳನ್ನು ಬದಲಾಯಿಸಲು ಸಾಧ್ಯವಿಲ್ಲ. ಹೊಸ ಡೆಲಿವರಿ ಸಮಯವನ್ನು ವ್ಯವಸ್ಥೆ "
            "ಮಾಡಬಹುದು, ಅಥವಾ ನಿಮಗೆ ಆರ್ಡರ್ ಬೇಡವಾದರೆ ಮಾರಾಟಗಾರರಿಗೆ ಹಿಂದಿರುಗಿಸಬಹುದು."
        ),
    },
    "rephrase_slot": {
        "en": "Sorry, I didn't get that. Which day (up to {last_day}) and time suits you: morning, afternoon or evening?",
        "hinglish": "Maaf kijiye, samajh nahi aaya. Kaunsa din ({last_day} tak) aur samay theek rahega: subah, dopahar ya shaam?",
        "hi": "क्षमा करें, समझ नहीं आया। कौन सा दिन ({last_day} तक) और समय ठीक रहेगा: सुबह, दोपहर या शाम?",
        "ta": "மன்னிக்கவும், புரியவில்லை. எந்த நாள் ({last_day} வரை) மற்றும் நேரம் வசதி: காலை, மதியம் அல்லது மாலை?",
        "te": "క్షమించండి, అర్థం కాలేదు. ఏ రోజు ({last_day} లోపు), ఏ సమయం వీలవుతుంది: ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం?",
        "kn": "ಕ್ಷಮಿಸಿ, ಅರ್ಥವಾಗಲಿಲ್ಲ. ಯಾವ ದಿನ ({last_day} ಒಳಗೆ) ಮತ್ತು ಯಾವ ಸಮಯ ಅನುಕೂಲ: ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ?",
    },
    # --- Phase 2 (PHASE_02 §7) ----------------------------------------------------------------
    "opener.ADDRESS_ISSUE": {
        "en": (
            "Hi {name}, Dellivery here about your {brand} order ({item}, ₹{amount} COD). Our "
            "courier couldn't find your address. Please send your house or flat number, a "
            "landmark and the pincode."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Courier ko aapke {brand} order ({item}, "
            "₹{amount} COD) ka address nahi mila. Kripya ghar ya flat number, landmark aur "
            "pincode bhejiye."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। कूरियर को आपके {brand} ऑर्डर ({item}, "
            "₹{amount} कैश ऑन डिलीवरी) का पता नहीं मिला। कृपया मकान या फ़्लैट नंबर, लैंडमार्क और "
            "पिनकोड भेजिए।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. உங்கள் {brand} ஆர்டர் ({item}, ₹{amount} "
            "கேஷ் ஆன் டெலிவரி): கூரியரால் உங்கள் முகவரியைக் கண்டுபிடிக்க முடியவில்லை. உங்கள் வீடு "
            "அல்லது பிளாட் எண், அருகிலுள்ள அடையாளம் (landmark) மற்றும் பின்கோடை அனுப்புங்கள்."
        ),
        "te": (
            "నమస్కారం {name}, Dellivery నుండి సందేశం. మీ {brand} ఆర్డర్ ({item}, ₹{amount} COD): కొరియర్ కు "
            "మీ చిరునామా దొరకలేదు. దయచేసి ఇంటి లేదా ఫ్లాట్ నంబర్, దగ్గరి గుర్తు (landmark) మరియు పిన్ కోడ్ "
            "పంపండి."
        ),
        "kn": (
            "ನಮಸ್ಕಾರ {name}, Dellivery ಕಡೆಯಿಂದ ಸಂದೇಶ. ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}, ₹{amount} COD): ಕೊರಿಯರಿಗೆ "
            "ನಿಮ್ಮ ವಿಳಾಸ ಸಿಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ಮನೆ ಅಥವಾ ಫ್ಲಾಟ್ ಸಂಖ್ಯೆ, ಹತ್ತಿರದ ಗುರುತು (landmark) ಮತ್ತು ಪಿನ್ ಕೋಡ್ "
            "ಕಳುಹಿಸಿ."
        ),
    },
    # Ritu: "we can switch them to prepaid. The TMS sends the payment link." Never a discount.
    "opener.COD_NOT_READY": {
        "en": (
            "Hi {name}, Dellivery here about your {brand} order ({item}, ₹{amount} COD). The cash "
            "wasn't ready at delivery. You can pay online (we'll send a link), or tell us a day "
            "up to {last_day} and morning, afternoon or evening."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Aapke {brand} order ({item}, ₹{amount} COD) ke "
            "time cash tayyar nahi tha. Online pay karna ho to hum link bhej denge, ya {last_day} "
            "tak ka din batayein: subah, dopahar ya shaam."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। आपके {brand} ऑर्डर ({item}, ₹{amount} कैश "
            "ऑन डिलीवरी) के समय नकद तैयार नहीं था। ऑनलाइन भुगतान के लिए हम लिंक भेज सकते हैं, या "
            "{last_day} तक का दिन बताइए: सुबह, दोपहर या शाम।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. பணம் தயாராக இல்லாததால் உங்கள் {brand} "
            "ஆர்டர் ({item}, ₹{amount} கேஷ் ஆன் டெலிவரி) டெலிவரி ஆகவில்லை. ஆன்லைனில் செலுத்தலாம் "
            "(இணைப்பை அனுப்புவோம்), அல்லது பணம் தயாராக இருக்கும் நாளை ({last_day} வரை), காலை, "
            "மதியம் அல்லது மாலை என்று சொல்லுங்கள்."
        ),
        "te": (
            "నమస్కారం {name}, Dellivery నుండి సందేశం. డెలివరీ సమయంలో మీ {brand} ఆర్డర్ ({item}, ₹{amount} "
            "COD) కోసం నగదు సిద్ధంగా లేదు. ఆన్లైన్ లో చెల్లించవచ్చు (లింక్ పంపుతాము), లేదా {last_day} లోపు ఒక "
            "రోజు చెప్పండి: ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం."
        ),
        "kn": (
            "ನಮಸ್ಕಾರ {name}, Dellivery ಕಡೆಯಿಂದ ಸಂದೇಶ. ಡೆಲಿವರಿ ಸಮಯದಲ್ಲಿ ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}, "
            "₹{amount} COD) ಗೆ ನಗದು ಸಿದ್ಧವಿರಲಿಲ್ಲ. ಆನ್ಲೈನ್ ಮೂಲಕ ಪಾವತಿಸಬಹುದು (ಲಿಂಕ್ ಕಳುಹಿಸುತ್ತೇವೆ), ಅಥವಾ "
            "{last_day} ಒಳಗೆ ಒಂದು ದಿನ ಹೇಳಿ: ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ."
        ),
    },
    # The one neutral question (Ritu: "If they insist, we mark RTO. Don't fight."). A refusal
    # after this goes straight to readback.rto: asking again would turn their "yes" around.
    "opener.CUSTOMER_REFUSED": {
        "en": (
            "Hi {name}, Dellivery here about your {brand} order ({item}, ₹{amount} COD). Our "
            "courier noted the delivery was refused. Do you still want it? If yes, tell us a day "
            "up to {last_day} and morning, afternoon or evening. If not, we'll return it to the "
            "seller."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Courier ke hisaab se aapke {brand} order "
            "({item}, ₹{amount} COD) ki delivery mana kar di gayi thi. Kya yeh order abhi bhi "
            "chahiye? Chahiye to {last_day} tak ka din batayein: subah, dopahar ya shaam. Nahi "
            "chahiye to hum ise seller ko wapas bhej denge."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। कूरियर के अनुसार आपके {brand} ऑर्डर "
            "({item}, ₹{amount} कैश ऑन डिलीवरी) की डिलीवरी लेने से मना किया गया था। क्या यह ऑर्डर "
            "अब भी चाहिए? चाहिए तो {last_day} तक का दिन बताइए: सुबह, दोपहर या शाम। नहीं तो हम इसे "
            "विक्रेता को वापस भेज देंगे।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. உங்கள் {brand} ஆர்டரை ({item}, ₹{amount} "
            "கேஷ் ஆன் டெலிவரி) பெற மறுக்கப்பட்டதாக கூரியர் குறிப்பிட்டுள்ளார். இந்த ஆர்டர் "
            "இன்னும் வேண்டுமா? வேண்டுமென்றால், எந்த நாள் ({last_day} வரை), காலை, மதியம் அல்லது "
            "மாலை என்று சொல்லுங்கள். வேண்டாமென்றால், விற்பனையாளரிடம் திருப்பி அனுப்புவோம்."
        ),
        "te": (
            "నమస్కారం {name}, Dellivery నుండి సందేశం. మీ {brand} ఆర్డర్ ({item}, ₹{amount} COD) డెలివరీని "
            "తిరస్కరించారని కొరియర్ నమోదు చేశారు. ఇది ఇంకా కావాలా? కావాలంటే {last_day} లోపు ఒక రోజు చెప్పండి: "
            "ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం. వద్దంటే సెల్లర్ కి తిరిగి పంపుతాము."
        ),
        "kn": (
            "ನಮಸ್ಕಾರ {name}, Dellivery ಕಡೆಯಿಂದ ಸಂದೇಶ. ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}, ₹{amount} COD) ಡೆಲಿವರಿ "
            "ನಿರಾಕರಿಸಲಾಯಿತು ಎಂದು ಕೊರಿಯರ್ ದಾಖಲಿಸಿದ್ದಾರೆ. ಇದು ಇನ್ನೂ ಬೇಕೇ? ಬೇಕಾದರೆ {last_day} ಒಳಗೆ ಒಂದು ದಿನ "
            "ಹೇಳಿ: ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ. ಬೇಡವಾದರೆ ಮಾರಾಟಗಾರರಿಗೆ ಹಿಂದಿರುಗಿಸುತ್ತೇವೆ."
        ),
    },
    # {address_text} comes from format_address(); the model's copy is rendered with placeholders.
    # The customer asks which address we have (27 Dec): code answers from the NDR, the model never sees it.
    "address_on_file": {
        "en": "The address we have for your {brand} order is: {address_text}. If it's wrong, send the correct one with the house or flat number, a landmark and the pincode.",
        "hinglish": "Aapke {brand} order ka address hamare paas yeh hai: {address_text}. Agar galat hai, to sahi address bhejiye: ghar ya flat number, landmark aur pincode ke saath.",
        "hi": "आपके {brand} ऑर्डर का पता हमारे पास यह है: {address_text}। अगर यह गलत है, तो सही पता भेजिए: घर या फ़्लैट नंबर, लैंडमार्क और पिनकोड के साथ।",
        "ta": (
            "உங்கள் {brand} ஆர்டருக்கு எங்களிடம் உள்ள முகவரி: {address_text}. இது தவறு என்றால், வீடு அல்லது "
            "ஃபிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் பின்கோடுடன் சரியான முகவரியை அனுப்புங்கள்."
        ),
        "te": (
            "మీ {brand} ఆర్డర్‌కు మా దగ్గర ఉన్న చిరునామా: {address_text}. ఇది తప్పు అయితే, ఇంటి లేదా ఫ్లాట్ "
            "నంబర్, ల్యాండ్‌మార్క్ మరియు పిన్‌కోడ్‌తో సరైన చిరునామా పంపండి."
        ),
        "kn": (
            "ನಿಮ್ಮ {brand} ಆರ್ಡರ್‌ಗೆ ನಮ್ಮ ಬಳಿ ಇರುವ ವಿಳಾಸ: {address_text}. ಇದು ತಪ್ಪಾಗಿದ್ದರೆ, ಮನೆ ಅಥವಾ ಫ್ಲಾಟ್ "
            "ಸಂಖ್ಯೆ, ಲ್ಯಾಂಡ್‌ಮಾರ್ಕ್ ಮತ್ತು ಪಿನ್‌ಕೋಡ್‌ನೊಂದಿಗೆ ಸರಿಯಾದ ವಿಳಾಸ ಕಳುಹಿಸಿ."
        ),
    },
    # ...after an address change was written: the new address.
    "address_on_file.updated": {
        "en": "Your {brand} order will go to the new address you gave: {address_text}.",
        "hinglish": "Aapka {brand} order aapke diye naye address par jayega: {address_text}.",
        "hi": "आपका {brand} ऑर्डर आपके दिए नए पते पर जाएगा: {address_text}।",
        "ta": "உங்கள் {brand} ஆர்டர் நீங்கள் கொடுத்த புதிய முகவரிக்கு வரும்: {address_text}.",
        "te": "మీ {brand} ఆర్డర్ మీరు ఇచ్చిన కొత్త చిరునామాకు వస్తుంది: {address_text}.",
        "kn": "ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ನೀವು ನೀಡಿದ ಹೊಸ ವಿಳಾಸಕ್ಕೆ ಬರುತ್ತದೆ: {address_text}.",
    },
    "readback.address": {
        "en": "Just to confirm: we'll deliver your {brand} order to {address_text} on {slot_text}. Is that correct? Reply yes or no.",
        "hinglish": "Confirm kar dein: aapka {brand} order {address_text} par {slot_text} ko deliver hoga. Sahi hai? Haan ya nahi likhein.",
        "hi": "पुष्टि कर दीजिए: आपका {brand} ऑर्डर {address_text} पर {slot_text} को डिलीवर होगा। क्या यह सही है? हाँ या नहीं लिखें।",
        "ta": (
            "உறுதிப்படுத்துங்கள்: உங்கள் {brand} ஆர்டர் {address_text} என்ற முகவரிக்கு {slot_text} "
            "அன்று டெலிவரி செய்யப்படும். இது சரியா? ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள்."
        ),
        "te": (
            "నిర్ధారించండి: మీ {brand} ఆర్డర్ {address_text} చిరునామాకు {slot_text} కి డెలివరీ అవుతుంది. ఇది "
            "సరైనదేనా? అవును లేదా కాదు అని జవాబు ఇవ్వండి."
        ),
        "kn": (
            "ದೃಢೀಕರಿಸಿ: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ {address_text} ವಿಳಾಸಕ್ಕೆ {slot_text} ರಂದು ಡೆಲಿವರಿ ಆಗುತ್ತದೆ. ಇದು "
            "ಸರಿಯೇ? ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಉತ್ತರಿಸಿ."
        ),
    },
    "readback.prepaid": {
        "en": (
            "Just to confirm: we'll switch your {brand} order to online payment, send you a link to "
            "pay ₹{amount}, and deliver it on {slot_text}. Is that correct? Reply yes or no."
        ),
        "hinglish": (
            "Confirm kar dein: aapka {brand} order online payment par badal diya jayega, ₹{amount} pay "
            "karne ka link bheja jayega, aur order {slot_text} ko deliver hoga. Sahi hai? Haan ya nahi likhein."
        ),
        "hi": (
            "पुष्टि कर दीजिए: आपका {brand} ऑर्डर ऑनलाइन भुगतान पर बदल दिया जाएगा, ₹{amount} चुकाने का "
            "लिंक भेजा जाएगा, और ऑर्डर {slot_text} को डिलीवर होगा। क्या यह सही है? हाँ या नहीं लिखें।"
        ),
        "ta": (
            "உறுதிப்படுத்துங்கள்: உங்கள் {brand} ஆர்டர் ஆன்லைன் கட்டணத்திற்கு மாற்றப்படும், ₹{amount} "
            "செலுத்த இணைப்பு அனுப்பப்படும், மேலும் {slot_text} அன்று டெலிவரி செய்யப்படும். இது சரியா? "
            "ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள்."
        ),
        "te": (
            "నిర్ధారించండి: మీ {brand} ఆర్డర్ ఆన్లైన్ చెల్లింపుకు మారుతుంది, ₹{amount} చెల్లించడానికి లింక్ "
            "పంపుతాము, మరియు {slot_text} కి డెలివరీ అవుతుంది. ఇది సరైనదేనా? అవును లేదా కాదు అని జవాబు "
            "ఇవ్వండి."
        ),
        "kn": (
            "ದೃಢೀಕರಿಸಿ: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ಆನ್ಲೈನ್ ಪಾವತಿಗೆ ಬದಲಾಗುತ್ತದೆ, ₹{amount} ಪಾವತಿಸಲು ಲಿಂಕ್ "
            "ಕಳುಹಿಸುತ್ತೇವೆ, ಮತ್ತು {slot_text} ರಂದು ಡೆಲಿವರಿ ಆಗುತ್ತದೆ. ಇದು ಸರಿಯೇ? ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಉತ್ತರಿಸಿ."
        ),
    },
    "readback.rto": {
        "en": (
            "Just to confirm: you don't want your {brand} order ({item}), so we'll cancel the delivery "
            "and return it to the seller. Is that correct? Reply yes or no."
        ),
        "hinglish": (
            "Confirm kar dein: aapko apna {brand} order ({item}) nahi chahiye, to hum delivery cancel "
            "karke ise seller ko wapas bhej denge. Sahi hai? Haan ya nahi likhein."
        ),
        "hi": (
            "पुष्टि कर दीजिए: आपको अपना {brand} ऑर्डर ({item}) नहीं चाहिए, तो हम डिलीवरी रद्द करके इसे "
            "विक्रेता को वापस भेज देंगे। क्या यह सही है? हाँ या नहीं लिखें।"
        ),
        "ta": (
            "உறுதிப்படுத்துங்கள்: உங்கள் {brand} ஆர்டர் ({item}) உங்களுக்கு வேண்டாம், அதனால் டெலிவரியை "
            "ரத்து செய்து விற்பனையாளரிடம் திருப்பி அனுப்புவோம். இது சரியா? ஆம் அல்லது இல்லை என்று "
            "பதில் அனுப்புங்கள்."
        ),
        "te": (
            "నిర్ధారించండి: మీకు మీ {brand} ఆర్డర్ ({item}) వద్దు, కాబట్టి డెలివరీ రద్దు చేసి దాన్ని సెల్లర్ "
            "కి తిరిగి పంపుతాము. ఇది సరైనదేనా? అవును లేదా కాదు అని జవాబు ఇవ్వండి."
        ),
        "kn": (
            "ದೃಢೀಕರಿಸಿ: ನಿಮಗೆ ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}) ಬೇಡ, ಆದ್ದರಿಂದ ಡೆಲಿವರಿ ರದ್ದು ಮಾಡಿ ಅದನ್ನು "
            "ಮಾರಾಟಗಾರರಿಗೆ ಹಿಂದಿರುಗಿಸುತ್ತೇವೆ. ಇದು ಸರಿಯೇ? ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಉತ್ತರಿಸಿ."
        ),
    },
    "booked_address": {
        "en": "Booked ✔ {slot_text}, at {address_text}. Please keep ₹{amount} ready for cash on delivery. Thank you!",
        "hinglish": "Booked ✔ {slot_text}, address: {address_text}. Kripya ₹{amount} cash tayyar rakhein. Dhanyavaad!",
        "hi": "बुक हो गया ✔ {slot_text}, पता: {address_text}। कृपया ₹{amount} नकद तैयार रखें। धन्यवाद!",
        "ta": (
            "பதிவு செய்யப்பட்டது ✔ {slot_text}, முகவரி: {address_text}. தயவுசெய்து ₹{amount} பணத்தைத் "
            "தயாராக வைத்திருங்கள். நன்றி!"
        ),
        "te": "బుక్ అయింది ✔ {slot_text}, చిరునామా: {address_text}. దయచేసి ₹{amount} నగదు సిద్ధంగా ఉంచండి. ధన్యవాదాలు!",
        "kn": "ಬುಕ್ ಆಗಿದೆ ✔ {slot_text}, ವಿಳಾಸ: {address_text}. ದಯವಿಟ್ಟು ₹{amount} ನಗದು ಸಿದ್ಧವಾಗಿಡಿ. ಧನ್ಯವಾದಗಳು!",
    },
    # {payment_link} is the link the TMS returned for this shipment (PREPAID_PENDING).
    "booked_prepaid": {
        "en": "Booked ✔ {slot_text}. Please pay ₹{amount} online before the delivery using this link: {payment_link} Thank you!",
        "hinglish": "Booked ✔ {slot_text}. Kripya delivery se pehle is link se ₹{amount} online pay karein: {payment_link} Dhanyavaad!",
        "hi": "बुक हो गया ✔ {slot_text}। कृपया डिलीवरी से पहले इस लिंक से ₹{amount} ऑनलाइन चुकाएँ: {payment_link} धन्यवाद!",
        "ta": (
            "பதிவு செய்யப்பட்டது ✔ {slot_text}. டெலிவரிக்கு முன் இந்த இணைப்பில் ₹{amount} ஆன்லைனில் "
            "செலுத்துங்கள்: {payment_link} நன்றி!"
        ),
        "te": (
            "బుక్ అయింది ✔ {slot_text}. డెలివరీకి ముందు ఈ లింక్ ద్వారా ₹{amount} ఆన్లైన్ లో చెల్లించండి: "
            "{payment_link} ధన్యవాదాలు!"
        ),
        "kn": (
            "ಬುಕ್ ಆಗಿದೆ ✔ {slot_text}. ಡೆಲಿವರಿಗೆ ಮೊದಲು ಈ ಲಿಂಕ್ ಬಳಸಿ ₹{amount} ಆನ್ಲೈನ್ ಪಾವತಿಸಿ: {payment_link} "
            "ಧನ್ಯವಾದಗಳು!"
        ),
    },
    # Payment-mode landed but the re-attempt did not: the link still reaches the customer (D6).
    "payment_link_holding": {
        "en": (
            "Your order is now set to online payment. Please pay ₹{amount} using this link: "
            "{payment_link} We're still confirming the delivery day with the courier, and our team "
            "will reply to you here."
        ),
        "hinglish": (
            "Aapka order ab online payment par hai. Kripya is link se ₹{amount} pay karein: "
            "{payment_link} Delivery ka din hum abhi courier se confirm kar rahe hain, hamari team "
            "aapko yahin jawab degi."
        ),
        "hi": (
            "आपका ऑर्डर अब ऑनलाइन भुगतान पर है। कृपया इस लिंक से ₹{amount} चुकाएँ: {payment_link} "
            "डिलीवरी का दिन हम अभी कूरियर से पक्का कर रहे हैं, हमारी टीम आपको यहीं जवाब देगी।"
        ),
        "ta": (
            "உங்கள் ஆர்டர் இப்போது ஆன்லைன் கட்டணத்திற்கு மாற்றப்பட்டுள்ளது. இந்த இணைப்பில் ₹{amount} "
            "செலுத்துங்கள்: {payment_link} டெலிவரி நாளை கூரியருடன் இன்னும் உறுதிசெய்து "
            "கொண்டிருக்கிறோம், எங்கள் குழு இங்கேயே பதில் அளிக்கும்."
        ),
        "te": (
            "మీ ఆర్డర్ ఇప్పుడు ఆన్లైన్ చెల్లింపుకు మారింది. ఈ లింక్ ద్వారా ₹{amount} చెల్లించండి: "
            "{payment_link} డెలివరీ రోజును ఇంకా కొరియర్ తో నిర్ధారిస్తున్నాము, మా టీమ్ ఇక్కడే మీకు జవాబు "
            "ఇస్తుంది."
        ),
        "kn": (
            "ನಿಮ್ಮ ಆರ್ಡರ್ ಈಗ ಆನ್ಲೈನ್ ಪಾವತಿಗೆ ಬದಲಾಗಿದೆ. ಈ ಲಿಂಕ್ ಬಳಸಿ ₹{amount} ಪಾವತಿಸಿ: {payment_link} ಡೆಲಿವರಿ "
            "ದಿನವನ್ನು ಇನ್ನೂ ಕೊರಿಯರ್ ಜೊತೆ ದೃಢೀಕರಿಸುತ್ತಿದ್ದೇವೆ, ನಮ್ಮ ತಂಡ ಇಲ್ಲೇ ನಿಮಗೆ ಉತ್ತರಿಸುತ್ತದೆ."
        ),
    },
    "rto_confirmed": {
        "en": "Done ✔ The delivery is cancelled and your {brand} order is going back to the seller. Thank you for letting us know.",
        "hinglish": "Ho gaya ✔ Delivery cancel ho gayi hai aur aapka {brand} order seller ko wapas ja raha hai. Batane ke liye dhanyavaad.",
        "hi": "हो गया ✔ डिलीवरी रद्द कर दी गई है और आपका {brand} ऑर्डर विक्रेता को वापस जा रहा है। बताने के लिए धन्यवाद।",
        "ta": (
            "முடிந்தது ✔ டெலிவரி ரத்து செய்யப்பட்டது, உங்கள் {brand} ஆர்டர் விற்பனையாளரிடம் திருப்பி "
            "அனுப்பப்படுகிறது. தெரிவித்ததற்கு நன்றி."
        ),
        "te": (
            "పూర్తయింది ✔ డెలివరీ రద్దు అయింది, మీ {brand} ఆర్డర్ సెల్లర్ కి తిరిగి వెళ్తోంది. "
            "తెలియజేసినందుకు ధన్యవాదాలు."
        ),
        "kn": "ಆಯಿತು ✔ ಡೆಲಿವರಿ ರದ್ದಾಗಿದೆ, ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ಮಾರಾಟಗಾರರಿಗೆ ಹಿಂದಿರುಗುತ್ತಿದೆ. ತಿಳಿಸಿದ್ದಕ್ಕೆ ಧನ್ಯವಾದಗಳು.",
    },
    # {pincode} is what the customer typed (the model's copy shows its placeholder).
    "ask_pincode_again": {
        "en": "The pincode {pincode} doesn't look right: a pincode has six digits. Could you send it again?",
        "hinglish": "Pincode {pincode} sahi nahi lag raha, pincode mein chhah ank hote hain. Kripya dobara bhejiye.",
        "hi": "पिनकोड {pincode} सही नहीं लग रहा, पिनकोड में छह अंक होते हैं। कृपया दोबारा भेजिए।",
        "ta": "பின்கோடு {pincode} சரியாகத் தெரியவில்லை, பின்கோடில் ஆறு இலக்கங்கள் இருக்கும். மீண்டும் அனுப்புங்கள்.",
        "te": "పిన్ కోడ్ {pincode} సరిగ్గా లేనట్టుంది, పిన్ కోడ్ లో ఆరు అంకెలు ఉంటాయి. దయచేసి మళ్ళీ పంపండి.",
        "kn": "ಪಿನ್ ಕೋಡ್ {pincode} ಸರಿಯಾಗಿಲ್ಲ ಎನಿಸುತ್ತದೆ, ಪಿನ್ ಕೋಡ್ ನಲ್ಲಿ ಆರು ಅಂಕಿಗಳಿರುತ್ತವೆ. ದಯವಿಟ್ಟು ಮತ್ತೆ ಕಳುಹಿಸಿ.",
    },
    "pincode_not_serviceable": {
        "en": "Sorry, we don't deliver to pincode {pincode}. Is there another address with a different pincode where we can deliver?",
        "hinglish": (
            "Maaf kijiye, pincode {pincode} par hum delivery nahi karte. Kya koi aur address hai, kisi "
            "doosre pincode ke saath, jahan hum deliver kar sakein?"
        ),
        "hi": "क्षमा करें, पिनकोड {pincode} पर हम डिलीवरी नहीं करते। क्या कोई और पता है, किसी दूसरे पिनकोड के साथ, जहाँ हम डिलीवर कर सकें?",
        "ta": (
            "மன்னிக்கவும், பின்கோடு {pincode}-க்கு நாங்கள் டெலிவரி செய்வதில்லை. வேறு பின்கோடுடன் "
            "நாங்கள் டெலிவரி செய்யக்கூடிய வேறு முகவரி உள்ளதா?"
        ),
        "te": (
            "క్షమించండి, పిన్ కోడ్ {pincode} కి మేము డెలివరీ చేయము. వేరే పిన్ కోడ్ తో, మేము డెలివరీ చేయగల మరో "
            "చిరునామా ఉందా?"
        ),
        "kn": (
            "ಕ್ಷಮಿಸಿ, ಪಿನ್ ಕೋಡ್ {pincode} ಗೆ ನಾವು ಡೆಲಿವರಿ ಮಾಡುವುದಿಲ್ಲ. ಬೇರೆ ಪಿನ್ ಕೋಡ್ ಇರುವ, ನಾವು ಡೆಲಿವರಿ "
            "ಮಾಡಬಹುದಾದ ಇನ್ನೊಂದು ವಿಳಾಸ ಇದೆಯೇ?"
        ),
    },
    # The customer insisted on an unserviceable pincode, or the TMS refused it at write time (D4).
    "pincode_not_serviceable_desk": {
        "en": "Sorry, we don't deliver to pincode {pincode}. I'm passing this to our delivery team, and they'll reply to you here.",
        "hinglish": (
            "Maaf kijiye, pincode {pincode} par hum delivery nahi karte. Hum yeh hamari delivery team ko "
            "bhej rahe hain, woh aapko yahin jawab denge."
        ),
        "hi": "क्षमा करें, पिनकोड {pincode} पर हम डिलीवरी नहीं करते। हम इसे अपनी डिलीवरी टीम को भेज रहे हैं, वे आपको यहीं जवाब देंगे।",
        "ta": (
            "மன்னிக்கவும், பின்கோடு {pincode}-க்கு நாங்கள் டெலிவரி செய்வதில்லை. இதை எங்கள் டெலிவரி "
            "குழுவிடம் அனுப்புகிறோம், அவர்கள் இங்கேயே உங்களுக்குப் பதில் அளிப்பார்கள்."
        ),
        "te": (
            "క్షమించండి, పిన్ కోడ్ {pincode} కి మేము డెలివరీ చేయము. దీన్ని మా డెలివరీ టీమ్ కి పంపుతున్నాము, "
            "వారు ఇక్కడే మీకు జవాబు ఇస్తారు."
        ),
        "kn": (
            "ಕ್ಷಮಿಸಿ, ಪಿನ್ ಕೋಡ್ {pincode} ಗೆ ನಾವು ಡೆಲಿವರಿ ಮಾಡುವುದಿಲ್ಲ. ಇದನ್ನು ನಮ್ಮ ಡೆಲಿವರಿ ತಂಡಕ್ಕೆ "
            "ಕಳುಹಿಸುತ್ತಿದ್ದೇವೆ, ಅವರು ಇಲ್ಲೇ ನಿಮಗೆ ಉತ್ತರಿಸುತ್ತಾರೆ."
        ),
    },
    # Abuse: no argument, the ops contact, no write (gold "close_politely"). {ops_contact} = OPS_CONTACT.
    "close_polite": {
        "en": "Sorry for the trouble. If you need help with your {brand} order, you can reach our team at {ops_contact}.",
        "hinglish": (
            "Pareshani ke liye maaf kijiye. Agar aapko apne {brand} order mein madad chahiye, to hamari "
            "team se {ops_contact} par sampark karein."
        ),
        "hi": "परेशानी के लिए क्षमा करें। अगर आपको अपने {brand} ऑर्डर में मदद चाहिए, तो हमारी टीम से {ops_contact} पर संपर्क करें।",
        "ta": (
            "சிரமத்திற்கு மன்னிக்கவும். உங்கள் {brand} ஆர்டருக்கு உதவி தேவைப்பட்டால், எங்கள் குழுவை "
            "{ops_contact} என்ற முகவரியில் தொடர்பு கொள்ளுங்கள்."
        ),
        "te": (
            "ఇబ్బందికి క్షమించండి. మీ {brand} ఆర్డర్ విషయంలో సహాయం కావాలంటే, మా టీమ్ ను {ops_contact} లో "
            "సంప్రదించండి."
        ),
        "kn": (
            "ತೊಂದರೆಗಾಗಿ ಕ್ಷಮಿಸಿ. ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ಬಗ್ಗೆ ಸಹಾಯ ಬೇಕಾದರೆ, ನಮ್ಮ ತಂಡವನ್ನು {ops_contact} ನಲ್ಲಿ "
            "ಸಂಪರ್ಕಿಸಿ."
        ),
    },
    # When the model loops (4 rounds), each playbook has its own way to ask again.
    "rephrase_address": {
        "en": "Sorry, I didn't get that. Please send your house or flat number, a landmark and the six-digit pincode.",
        "hinglish": "Maaf kijiye, samajh nahi aaya. Kripya apna ghar ya flat number, koi landmark aur chhah ank ka pincode bhejiye.",
        "hi": "क्षमा करें, समझ नहीं आया। कृपया अपना मकान या फ़्लैट नंबर, कोई लैंडमार्क और छह अंकों का पिनकोड भेजिए।",
        "ta": "மன்னிக்கவும், புரியவில்லை. உங்கள் வீடு அல்லது பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் ஆறு இலக்க பின்கோடை அனுப்புங்கள்.",
        "te": (
            "క్షమించండి, అర్థం కాలేదు. దయచేసి మీ ఇంటి లేదా ఫ్లాట్ నంబర్, దగ్గరి గుర్తు (landmark) మరియు ఆరు "
            "అంకెల పిన్ కోడ్ పంపండి."
        ),
        "kn": (
            "ಕ್ಷಮಿಸಿ, ಅರ್ಥವಾಗಲಿಲ್ಲ. ದಯವಿಟ್ಟು ನಿಮ್ಮ ಮನೆ ಅಥವಾ ಫ್ಲಾಟ್ ಸಂಖ್ಯೆ, ಹತ್ತಿರದ ಗುರುತು (landmark) ಮತ್ತು "
            "ಆರು ಅಂಕಿಯ ಪಿನ್ ಕೋಡ್ ಕಳುಹಿಸಿ."
        ),
    },
    "rephrase_cod": {
        "en": (
            "Sorry, I didn't get that. Would you like to pay online with a link, or should we come on "
            "another day (up to {last_day}) when the cash is ready?"
        ),
        "hinglish": (
            "Maaf kijiye, samajh nahi aaya. Kya aap link se online pay karna chahenge, ya hum kisi aur "
            "din ({last_day} tak) aayein jab cash tayyar ho?"
        ),
        "hi": "क्षमा करें, समझ नहीं आया। क्या आप लिंक से ऑनलाइन भुगतान करना चाहेंगे, या हम किसी और दिन ({last_day} तक) आएँ जब नकद तैयार हो?",
        "ta": (
            "மன்னிக்கவும், புரியவில்லை. இணைப்பு மூலம் ஆன்லைனில் செலுத்த விரும்புகிறீர்களா, அல்லது "
            "பணம் தயாராக இருக்கும் வேறு நாளில் ({last_day} வரை) வரலாமா?"
        ),
        "te": (
            "క్షమించండి, అర్థం కాలేదు. లింక్ ద్వారా ఆన్లైన్ లో చెల్లిస్తారా, లేక నగదు సిద్ధంగా ఉన్న మరో రోజు "
            "({last_day} లోపు) రమ్మంటారా?"
        ),
        "kn": (
            "ಕ್ಷಮಿಸಿ, ಅರ್ಥವಾಗಲಿಲ್ಲ. ಲಿಂಕ್ ಮೂಲಕ ಆನ್ಲೈನ್ ಪಾವತಿಸುತ್ತೀರಾ, ಅಥವಾ ನಗದು ಸಿದ್ಧವಿರುವ ಬೇರೆ ದಿನ "
            "({last_day} ಒಳಗೆ) ಬರೋಣವೇ?"
        ),
    },
    "rephrase_refused": {
        "en": (
            "Sorry, I didn't get that. Do you still want this order? If yes, tell us a day (up to "
            "{last_day}); if not, we'll return it to the seller."
        ),
        "hinglish": (
            "Maaf kijiye, samajh nahi aaya. Kya aapko yeh order abhi bhi chahiye? Agar haan, to din "
            "batayein ({last_day} tak); agar nahi, to hum ise seller ko wapas bhej denge."
        ),
        "hi": (
            "क्षमा करें, समझ नहीं आया। क्या आपको यह ऑर्डर अब भी चाहिए? अगर हाँ, तो दिन बताइए "
            "({last_day} तक); अगर नहीं, तो हम इसे विक्रेता को वापस भेज देंगे।"
        ),
        "ta": (
            "மன்னிக்கவும், புரியவில்லை. இந்த ஆர்டர் இன்னும் வேண்டுமா? வேண்டுமென்றால் எந்த நாள் "
            "({last_day} வரை) என்று சொல்லுங்கள்; வேண்டாமென்றால் விற்பனையாளரிடம் திருப்பி அனுப்புவோம்."
        ),
        "te": (
            "క్షమించండి, అర్థం కాలేదు. మీకు ఈ ఆర్డర్ ఇంకా కావాలా? కావాలంటే ఒక రోజు ({last_day} లోపు) "
            "చెప్పండి; వద్దంటే సెల్లర్ కి తిరిగి పంపుతాము."
        ),
        "kn": (
            "ಕ್ಷಮಿಸಿ, ಅರ್ಥವಾಗಲಿಲ್ಲ. ನಿಮಗೆ ಈ ಆರ್ಡರ್ ಇನ್ನೂ ಬೇಕೇ? ಬೇಕಾದರೆ ಒಂದು ದಿನ ({last_day} ಒಳಗೆ) ಹೇಳಿ; "
            "ಬೇಡವಾದರೆ ಮಾರಾಟಗಾರರಿಗೆ ಹಿಂದಿರುಗಿಸುತ್ತೇವೆ."
        ),
    },
    # --- Phase 3 (PHASE_03 D3): the one reminder after silence. No name; the STOP line; the last
    # bookable day is computed when the reminder is sent (the window moves overnight).
    "reminder.CUSTOMER_NOT_REACHABLE": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}). When should our courier "
            "try again? Tell us a day (up to {last_day}) and morning, afternoon or evening. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Courier dobara kab aaye? Din batayein "
            "({last_day} tak) aur subah, dopahar ya shaam. Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। कूरियर दोबारा कब आए? दिन बताइए "
            "({last_day} तक) और सुबह, दोपहर या शाम। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). கூரியர் மீண்டும் எப்போது "
            "வரலாம்? எந்த நாள் ({last_day} வரை), காலை, மதியம் அல்லது மாலை என்று சொல்லுங்கள். செய்திகளை "
            "நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). కొరియర్ మళ్ళీ ఎప్పుడు రావాలి? ఒక రోజు "
            "({last_day} లోపు) మరియు ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం చెప్పండి. సందేశాలు ఆపడానికి STOP అని "
            "పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ಕೊರಿಯರ್ ಮತ್ತೆ ಯಾವಾಗ ಬರಬೇಕು? ಒಂದು "
            "ದಿನ ({last_day} ಒಳಗೆ) ಮತ್ತು ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ ಹೇಳಿ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು "
            "ಕಳುಹಿಸಿ."
        ),
    },
    "reminder.FUTURE_DELIVERY_REQUESTED": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}). Which day suits you "
            "(up to {last_day}): morning, afternoon or evening? Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Kaunsa din theek rahega ({last_day} tak): "
            "subah, dopahar ya shaam? Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। कौन सा दिन ठीक रहेगा "
            "({last_day} तक): सुबह, दोपहर या शाम? संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). எந்த நாள் ({last_day} "
            "வரை) வசதி: காலை, மதியம் அல்லது மாலை? செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). ఏ రోజు ({last_day} లోపు) వీలవుతుంది: "
            "ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం? సందేశాలు ఆపడానికి STOP అని పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ಯಾವ ದಿನ ({last_day} ಒಳಗೆ) ಅನುಕೂಲ: "
            "ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ? ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು ಕಳುಹಿಸಿ."
        ),
    },
    "reminder.ADDRESS_ISSUE": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}). Our courier still needs your "
            "address: please send your house or flat number, a landmark and the pincode. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Courier ko abhi bhi aapka address chahiye: "
            "kripya ghar ya flat number, koi landmark aur pincode bhejiye. Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। कूरियर को अभी भी आपका पता "
            "चाहिए: कृपया मकान या फ़्लैट नंबर, कोई लैंडमार्क और पिनकोड भेजिए। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). கூரியருக்கு இன்னும் உங்கள் "
            "முகவரி தேவை: வீடு அல்லது பிளாட் எண், அருகிலுள்ள அடையாளம் மற்றும் பின்கோடை அனுப்புங்கள். "
            "செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). కొరియర్ కు ఇంకా మీ చిరునామా కావాలి: "
            "ఇంటి లేదా ఫ్లాట్ నంబర్, దగ్గరి గుర్తు మరియు పిన్ కోడ్ పంపండి. సందేశాలు ఆపడానికి STOP అని పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ಕೊರಿಯರಿಗೆ ಇನ್ನೂ ನಿಮ್ಮ ವಿಳಾಸ ಬೇಕು: "
            "ಮನೆ ಅಥವಾ ಫ್ಲಾಟ್ ಸಂಖ್ಯೆ, ಹತ್ತಿರದ ಗುರುತು ಮತ್ತು ಪಿನ್ ಕೋಡ್ ಕಳುಹಿಸಿ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು "
            "ಕಳುಹಿಸಿ."
        ),
    },
    "reminder.COD_NOT_READY": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}). You can pay online with a "
            "link we send you, or tell us a day (up to {last_day}) when the cash will be ready. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Aap hamare bheje link se online pay kar "
            "sakte hain, ya woh din batayein ({last_day} tak) jab cash tayyar hoga. Messages band karne ke "
            "liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। आप हमारे भेजे लिंक से ऑनलाइन "
            "भुगतान कर सकते हैं, या वह दिन बताइए ({last_day} तक) जब नकद तैयार होगा। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). நாங்கள் அனுப்பும் இணைப்பில் "
            "ஆன்லைனில் செலுத்தலாம், அல்லது பணம் தயாராக இருக்கும் நாளை ({last_day} வரை) சொல்லுங்கள். "
            "செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). మేము పంపే లింక్ ద్వారా ఆన్లైన్ లో "
            "చెల్లించవచ్చు, లేదా నగదు సిద్ధంగా ఉండే రోజు ({last_day} లోపు) చెప్పండి. సందేశాలు ఆపడానికి STOP "
            "అని పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ನಾವು ಕಳುಹಿಸುವ ಲಿಂಕ್ ಮೂಲಕ ಆನ್ಲೈನ್ "
            "ಪಾವತಿಸಬಹುದು, ಅಥವಾ ನಗದು ಸಿದ್ಧವಾಗುವ ದಿನ ({last_day} ಒಳಗೆ) ಹೇಳಿ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು "
            "ಕಳುಹಿಸಿ."
        ),
    },
    # --- Phase 4: a brand that switched paying online off (PHASE_04 D18): the same messages, cash only.
    "opener.COD_NOT_READY.cash_only": {
        "en": (
            "Hi {name}, Dellivery here about your {brand} order ({item}, ₹{amount} COD). The cash "
            "wasn't ready at delivery. When will you have it? Tell us a day up to {last_day} and "
            "morning, afternoon or evening."
        ),
        "hinglish": (
            "Namaste {name}, Dellivery se message. Aapke {brand} order ({item}, ₹{amount} COD) ke "
            "time cash tayyar nahi tha. Cash kab tayyar hoga? {last_day} tak ka din batayein: "
            "subah, dopahar ya shaam."
        ),
        "hi": (
            "नमस्ते {name}, Dellivery की ओर से संदेश। आपके {brand} ऑर्डर ({item}, ₹{amount} कैश "
            "ऑन डिलीवरी) के समय नकद तैयार नहीं था। नकद कब तैयार होगा? {last_day} तक का दिन बताइए: "
            "सुबह, दोपहर या शाम।"
        ),
        "ta": (
            "வணக்கம் {name}, Dellivery-இலிருந்து செய்தி. பணம் தயாராக இல்லாததால் உங்கள் {brand} "
            "ஆர்டர் ({item}, ₹{amount} கேஷ் ஆன் டெலிவரி) டெலிவரி ஆகவில்லை. பணம் தயாராக இருக்கும் "
            "நாளை ({last_day} வரை), காலை, மதியம் அல்லது மாலை என்று சொல்லுங்கள்."
        ),
        "te": (
            "నమస్కారం {name}, Dellivery నుండి సందేశం. డెలివరీ సమయంలో మీ {brand} ఆర్డర్ ({item}, ₹{amount} "
            "COD) కోసం నగదు సిద్ధంగా లేదు. నగదు ఎప్పుడు సిద్ధంగా ఉంటుంది? {last_day} లోపు ఒక రోజు చెప్పండి: "
            "ఉదయం, మధ్యాహ్నం లేదా సాయంత్రం."
        ),
        "kn": (
            "ನಮಸ್ಕಾರ {name}, Dellivery ಕಡೆಯಿಂದ ಸಂದೇಶ. ಡೆಲಿವರಿ ಸಮಯದಲ್ಲಿ ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}, "
            "₹{amount} COD) ಗೆ ನಗದು ಸಿದ್ಧವಿರಲಿಲ್ಲ. ನಗದು ಯಾವಾಗ ಸಿದ್ಧವಾಗುತ್ತದೆ? {last_day} ಒಳಗೆ ಒಂದು ದಿನ ಹೇಳಿ: "
            "ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ."
        ),
    },
    "reminder.COD_NOT_READY.cash_only": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}). Tell us a day (up to {last_day}) "
            "when the cash will be ready. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Woh din batayein ({last_day} tak) jab cash "
            "tayyar hoga. Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। वह दिन बताइए ({last_day} तक) जब "
            "नकद तैयार होगा। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). பணம் தயாராக இருக்கும் நாளை "
            "({last_day} வரை) சொல்லுங்கள். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). నగదు సిద్ధంగా ఉండే రోజు ({last_day} "
            "లోపు) చెప్పండి. సందేశాలు ఆపడానికి STOP అని పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ನಗದು ಸಿದ್ಧವಾಗುವ ದಿನ ({last_day} "
            "ಒಳಗೆ) ಹೇಳಿ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು ಕಳುಹಿಸಿ."
        ),
    },
    "rephrase_cod.cash_only": {
        "en": "Sorry, I didn't get that. Which day (up to {last_day}) will the cash be ready: morning, afternoon or evening?",
        "hinglish": "Maaf kijiye, samajh nahi aaya. Kis din ({last_day} tak) cash tayyar hoga: subah, dopahar ya shaam?",
        "hi": "क्षमा करें, समझ नहीं आया। किस दिन ({last_day} तक) नकद तैयार होगा: सुबह, दोपहर या शाम?",
        "ta": "மன்னிக்கவும், புரியவில்லை. எந்த நாள் ({last_day} வரை) பணம் தயாராக இருக்கும்: காலை, மதியம் அல்லது மாலை?",
        "te": (
            "క్షమించండి, అర్థం కాలేదు. ఏ రోజు ({last_day} లోపు) నగదు సిద్ధంగా ఉంటుంది: ఉదయం, మధ్యాహ్నం లేదా "
            "సాయంత్రం?"
        ),
        "kn": "ಕ್ಷಮಿಸಿ, ಅರ್ಥವಾಗಲಿಲ್ಲ. ಯಾವ ದಿನ ({last_day} ಒಳಗೆ) ನಗದು ಸಿದ್ಧವಾಗುತ್ತದೆ: ಬೆಳಿಗ್ಗೆ, ಮಧ್ಯಾಹ್ನ ಅಥವಾ ಸಂಜೆ?",
    },
    "reminder.CUSTOMER_REFUSED": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}). Do you still want it? If yes, "
            "tell us a day (up to {last_day}); if not, we'll return it to the seller. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Kya aapko yeh order abhi bhi chahiye? Agar "
            "haan, to din batayein ({last_day} tak); agar nahi, to hum ise seller ko wapas bhej denge. Messages "
            "band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। क्या आपको यह ऑर्डर अब भी चाहिए? "
            "अगर हाँ, तो दिन बताइए ({last_day} तक); अगर नहीं, तो हम इसे विक्रेता को वापस भेज देंगे। संदेश बंद "
            "करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). இந்த ஆர்டர் இன்னும் "
            "வேண்டுமா? வேண்டுமென்றால் எந்த நாள் ({last_day} வரை) என்று சொல்லுங்கள்; வேண்டாமென்றால் "
            "விற்பனையாளரிடம் திருப்பி அனுப்புவோம். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). ఇది ఇంకా కావాలా? కావాలంటే ఒక రోజు "
            "({last_day} లోపు) చెప్పండి; వద్దంటే సెల్లర్ కి తిరిగి పంపుతాము. సందేశాలు ఆపడానికి STOP అని "
            "పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ಇದು ಇನ್ನೂ ಬೇಕೇ? ಬೇಕಾದರೆ ಒಂದು ದಿನ "
            "({last_day} ಒಳಗೆ) ಹೇಳಿ; ಬೇಡವಾದರೆ ಮಾರಾಟಗಾರರಿಗೆ ಹಿಂದಿರುಗಿಸುತ್ತೇವೆ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು "
            "ಕಳುಹಿಸಿ."
        ),
    },
    # A read-back is waiting for a yes. The agent treats this like the read-back itself, so a "yes"
    # after it confirms (harness.TurnInput.last_bot_was_readback).
    "reminder.readback": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order: is the change in our last message "
            "correct? Reply yes or no. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder, aapke {brand} order ke baare mein: kya hamare pichhle message wala "
            "badlav sahi hai? Haan ya nahi likhein. Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं, आपके {brand} ऑर्डर के बारे में: क्या हमारे पिछले संदेश वाला "
            "बदलाव सही है? हाँ या नहीं लिखें। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல், உங்கள் {brand} ஆர்டர் பற்றி: எங்கள் கடைசி செய்தியில் உள்ள "
            "மாற்றம் சரியா? ஆம் அல்லது இல்லை என்று பதில் அனுப்புங்கள். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్, మీ {brand} ఆర్డర్ గురించి: మా చివరి సందేశంలోని మార్పు సరైనదేనా? "
            "అవును లేదా కాదు అని జవాబు ఇవ్వండి. సందేశాలు ఆపడానికి STOP అని పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು, ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ಬಗ್ಗೆ: ನಮ್ಮ ಕೊನೆಯ ಸಂದೇಶದಲ್ಲಿರುವ ಬದಲಾವಣೆ "
            "ಸರಿಯೇ? ಹೌದು ಅಥವಾ ಇಲ್ಲ ಎಂದು ಉತ್ತರಿಸಿ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು ಕಳುಹಿಸಿ."
        ),
    },
    # The customer wrote earlier, then went quiet mid-chat (the bot's last question was its own).
    "reminder.general": {
        "en": (
            "A quick reminder from Dellivery about your {brand} order ({item}): we're waiting for your reply "
            "to our last message. Reply STOP to opt out."
        ),
        "hinglish": (
            "Dellivery se ek reminder: aapka {brand} order ({item}). Hum aapke jawab ka intezaar kar rahe hain. "
            "Messages band karne ke liye STOP likhein."
        ),
        "hi": (
            "Dellivery की ओर से याद दिला रहे हैं: आपका {brand} ऑर्डर ({item})। हम आपके जवाब का इंतज़ार कर रहे "
            "हैं। संदेश बंद करने के लिए STOP लिखें।"
        ),
        "ta": (
            "Dellivery-இலிருந்து ஒரு நினைவூட்டல்: உங்கள் {brand} ஆர்டர் ({item}). எங்கள் கடைசி செய்திக்கு "
            "உங்கள் பதிலுக்காகக் காத்திருக்கிறோம். செய்திகளை நிறுத்த STOP என்று அனுப்புங்கள்."
        ),
        "te": (
            "Dellivery నుండి ఒక రిమైండర్: మీ {brand} ఆర్డర్ ({item}). మా చివరి సందేశానికి మీ జవాబు కోసం ఎదురు "
            "చూస్తున్నాము. సందేశాలు ఆపడానికి STOP అని పంపండి."
        ),
        "kn": (
            "Dellivery ಕಡೆಯಿಂದ ಒಂದು ನೆನಪು: ನಿಮ್ಮ {brand} ಆರ್ಡರ್ ({item}). ನಮ್ಮ ಕೊನೆಯ ಸಂದೇಶಕ್ಕೆ ನಿಮ್ಮ "
            "ಉತ್ತರಕ್ಕಾಗಿ ಕಾಯುತ್ತಿದ್ದೇವೆ. ಸಂದೇಶಗಳನ್ನು ನಿಲ್ಲಿಸಲು STOP ಎಂದು ಕಳುಹಿಸಿ."
        ),
    },
}

# Reasons with their own reminder; any other reason gets reminder.general.
REMINDER_REASONS = ("CUSTOMER_NOT_REACHABLE", "FUTURE_DELIVERY_REQUESTED", "ADDRESS_ISSUE", "COD_NOT_READY",
                    "CUSTOMER_REFUSED")

# --- Dates and slots in each language ----------------------------------------

_WEEKDAYS = {
    "en": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hinglish": ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"],
    "hi": ["सोमवार", "मंगलवार", "बुधवार", "गुरुवार", "शुक्रवार", "शनिवार", "रविवार"],
    "ta": ["திங்கள்", "செவ்வாய்", "புதன்", "வியாழன்", "வெள்ளி", "சனி", "ஞாயிறு"],
    "te": ["సోమవారం", "మంగళవారం", "బుధవారం", "గురువారం", "శుక్రవారం", "శనివారం", "ఆదివారం"],
    "kn": ["ಸೋಮವಾರ", "ಮಂಗಳವಾರ", "ಬುಧವಾರ", "ಗುರುವಾರ", "ಶುಕ್ರವಾರ", "ಶನಿವಾರ", "ಭಾನುವಾರ"],
}
_MONTHS = {
    "en": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "hinglish": ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    "hi": ["जनवरी", "फ़रवरी", "मार्च", "अप्रैल", "मई", "जून", "जुलाई", "अगस्त", "सितंबर", "अक्टूबर", "नवंबर", "दिसंबर"],
    "ta": ["ஜனவரி", "பிப்ரவரி", "மார்ச்", "ஏப்ரல்", "மே", "ஜூன்", "ஜூலை", "ஆகஸ்ட்", "செப்டம்பர்", "அக்டோபர்", "நவம்பர்", "டிசம்பர்"],
    "te": ["జనవరి", "ఫిబ్రవరి", "మార్చి", "ఏప్రిల్", "మే", "జూన్", "జూలై", "ఆగస్టు", "సెప్టెంబర్", "అక్టోబర్", "నవంబర్", "డిసెంబర్"],
    "kn": ["ಜನವರಿ", "ಫೆಬ್ರವರಿ", "ಮಾರ್ಚ್", "ಏಪ್ರಿಲ್", "ಮೇ", "ಜೂನ್", "ಜುಲೈ", "ಆಗಸ್ಟ್", "ಸೆಪ್ಟೆಂಬರ್", "ಅಕ್ಟೋಬರ್", "ನವೆಂಬರ್", "ಡಿಸೆಂಬರ್"],
}
_SLOT_WORDS = {
    "en": {"morning": "morning", "afternoon": "afternoon", "evening": "evening"},
    "hinglish": {"morning": "subah", "afternoon": "dopahar", "evening": "shaam"},
    "hi": {"morning": "सुबह", "afternoon": "दोपहर", "evening": "शाम"},
    "ta": {"morning": "காலை", "afternoon": "மதியம்", "evening": "மாலை"},
    "te": {"morning": "ఉదయం", "afternoon": "మధ్యాహ్నం", "evening": "సాయంత్రం"},
    "kn": {"morning": "ಬೆಳಿಗ್ಗೆ", "afternoon": "ಮಧ್ಯಾಹ್ನ", "evening": "ಸಂಜೆ"},
}
_HOUR_UNIT = {"hinglish": "baje", "hi": "बजे", "ta": "மணி", "te": "గంటలు", "kn": "ಗಂಟೆ"}


def _h12(hour: int) -> int:
    return hour - 12 if hour > 12 else hour


def _en_hour(hour: int) -> str:
    return f"{_h12(hour)} {'AM' if hour < 12 else 'PM'}"


def format_day(d: date, lang: str) -> str:
    return f"{_WEEKDAYS[lang][d.weekday()]} {d.day} {_MONTHS[lang][d.month - 1]}"


def format_slot(d: date, slot: str, lang: str, hours: dict[str, tuple[int, int]]) -> str:
    """'Thu 24 Dec, morning (9 AM–12 PM)' / 'வியாழன் 24 டிசம்பர், காலை (9–12 மணி)'."""
    start, end = hours[slot]
    if lang == "en":
        span = f"{_en_hour(start)}–{_en_hour(end)}"
    else:
        span = f"{_h12(start)}–{_h12(end)} {_HOUR_UNIT[lang]}"
    return f"{format_day(d, lang)}, {_SLOT_WORDS[lang][slot]} ({span})"


_NEAR = {"en": "near {}", "hinglish": "{} ke paas", "hi": "{} के पास", "ta": "{} அருகில்", "te": "{} దగ్గర",
         "kn": "{} ಹತ್ತಿರ"}


def format_address(line1: str, landmark: str | None, city: str | None, pincode: str, lang: str) -> str:
    """'Flat 302, Shanti Apartments, Sector 21, near SBI ATM, Pune 411021'.

    Called with real values for the customer and with placeholders ("[N1]", "[CITY]",
    "[PIN2]") for the copy the model sees, so the model never gets the digits.
    """
    parts = [line1.strip()]
    if landmark and landmark.strip():
        parts.append(_NEAR[lang].format(landmark.strip()))
    parts.append(" ".join(p for p in ((city or "").strip(), pincode.strip()) if p))
    return ", ".join(p for p in parts if p)


def format_amount(amount: Decimal | int | float | None) -> str:
    if amount is None:
        return "0"
    value = Decimal(str(amount))
    return f"{value:,.0f}" if value == value.to_integral_value() else f"{value:,.2f}"


# --- Rendering ----------------------------------------------------------------


@dataclass(frozen=True)
class Rendered:
    text: str
    template_id: str


def fields_of(message_type: str, lang: str) -> set[str]:
    return {f for _, f, _, _ in string.Formatter().parse(TEMPLATES[message_type][lang]) if f}


def render(message_type: str, lang: str, **values: object) -> Rendered:
    """Fill a template. Missing values raise KeyError: a message is never sent half-filled."""
    if lang not in LANGUAGES:
        raise ValueError(f"unknown language {lang!r}")
    template = TEMPLATES[message_type][lang]
    missing = fields_of(message_type, lang) - values.keys()
    if missing:
        raise KeyError(f"{message_type}.{lang} needs {sorted(missing)}")
    return Rendered(template.format(**values), f"{message_type}.{lang}")
