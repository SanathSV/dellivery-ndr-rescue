"""Voice notes in the web chat (27 Dec): Sarvam speech-to-text turns a short recording into text.

    POST {base}/speech-to-text   multipart: file, model (saaras:v4), mode (transcribe), language_code=unknown
    header api-subscription-key  →  {"request_id", "transcript", "language_code", ...}

At most 30 seconds of audio per call (Sarvam's limit for this endpoint; the page stops at 25). WebM/Opus
(Chrome, Firefox, Edge) and MP4/AAC (Safari) are both accepted as they are.

What it does NOT do, on purpose: the text never goes to the conversation from here. It goes back to the
customer's page, the customer reads it (and can change it), and sends it as an ordinary message, so the
usual path applies: STOP matched in code, then masking before the model. The audio is passed through in
memory only: never stored, never logged (it can hold a name or an address). Only its size is recorded.

The audio itself reaches Sarvam unmasked: that is why the page asks, every time, for nothing private in
the recording, and why the Sarvam workspace should keep no data (0-day retention) before this is on.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)

AUDIO_TYPES = {  # what the browsers' MediaRecorder gives, plus plain files; the file name tells Sarvam the format
    "audio/webm": "voice.webm", "audio/ogg": "voice.ogg", "audio/mp4": "voice.m4a", "audio/x-m4a": "voice.m4a",
    "audio/aac": "voice.aac", "audio/mpeg": "voice.mp3", "audio/wav": "voice.wav", "audio/x-wav": "voice.wav",
    "audio/wave": "voice.wav",
}


class SpeechError(Exception):
    """`kind`: bad_audio (unreadable or empty), busy (rate limit, overload, timeout: try again),
    unavailable (key, quota, or anything else on our side)."""

    def __init__(self, kind: str, status: int | None = None):
        super().__init__(kind)
        self.kind = kind
        self.status = status


@dataclass(frozen=True)
class Transcript:
    text: str
    language_code: str | None  # BCP-47, e.g. hi-IN; None if Sarvam detected none


class SarvamSpeech:
    def __init__(self, base_url: str, api_key: str, *, model: str = "saaras:v4", mode: str = "transcribe",
                 timeout_s: float = 20.0, transport: httpx.AsyncBaseTransport | None = None):
        self.model, self.mode = model, mode
        self._http = httpx.AsyncClient(base_url=base_url.rstrip("/"), timeout=timeout_s, transport=transport,
                                       headers={"api-subscription-key": api_key})

    async def transcribe(self, audio: bytes, content_type: str) -> Transcript:
        kind = (content_type or "").split(";")[0].strip().lower()
        name = AUDIO_TYPES.get(kind)
        if name is None or not audio:
            raise SpeechError("bad_audio")
        started = time.monotonic()
        try:
            res = await self._http.post("/speech-to-text", files={"file": (name, audio, kind)},
                                        data={"model": self.model, "mode": self.mode, "language_code": "unknown"})
        except httpx.TimeoutException:
            raise SpeechError("busy") from None
        except httpx.HTTPError:
            raise SpeechError("unavailable") from None
        ms = round((time.monotonic() - started) * 1000)
        if res.status_code == 400:
            raise SpeechError("bad_audio", 400)
        if res.status_code in (429, 500, 502, 503, 504):
            raise SpeechError("busy", res.status_code)
        if res.status_code != 200:
            log.warning("speech: Sarvam answered %s", res.status_code)  # 402 quota, 403 key: never the body
            raise SpeechError("unavailable", res.status_code)
        try:
            data = res.json()
            text = " ".join(str(data.get("transcript") or "").split())
        except (ValueError, AttributeError):
            raise SpeechError("unavailable", res.status_code) from None
        log.info("speech: %d bytes of %s in %d ms, language %s", len(audio), kind, ms, data.get("language_code"))
        return Transcript(text, data.get("language_code") or None)

    async def aclose(self) -> None:
        await self._http.aclose()
