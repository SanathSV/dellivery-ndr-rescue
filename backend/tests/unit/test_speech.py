"""Voice notes (27 Dec): the Sarvam speech-to-text client, against a fake HTTP server."""

import httpx
import pytest

from app.speech import SarvamSpeech, SpeechError

AUDIO = b"\x1aE\xdf\xa3" + b"\x00" * 2000  # looks like the start of a WebM file


def speech(handler) -> SarvamSpeech:
    return SarvamSpeech("https://api.sarvam.test/", "sk-voice-123", transport=httpx.MockTransport(handler))


async def test_the_recording_goes_as_multipart_with_the_model_and_auto_language():
    seen = {}

    async def handler(request: httpx.Request) -> httpx.Response:
        seen["url"], seen["key"] = str(request.url), request.headers.get("api-subscription-key")
        seen["body"] = request.content
        return httpx.Response(200, json={"request_id": "r1", "transcript": "  kal  shaam ko\nbhej do ",
                                         "language_code": "hi-IN"})

    s = speech(handler)
    t = await s.transcribe(AUDIO, "audio/webm;codecs=opus")
    await s.aclose()
    assert (t.text, t.language_code) == ("kal shaam ko bhej do", "hi-IN")  # spaces tidied
    assert seen["url"] == "https://api.sarvam.test/speech-to-text" and seen["key"] == "sk-voice-123"
    body = seen["body"]
    for part in (b'name="file"; filename="voice.webm"', b"Content-Type: audio/webm", b'name="model"', b"saaras:v4",
                 b'name="mode"', b"transcribe", b'name="language_code"', b"unknown"):
        assert part in body, part
    assert AUDIO in body


@pytest.mark.parametrize("ctype, name", [("audio/mp4", "voice.m4a"), ("audio/ogg;codecs=opus", "voice.ogg"),
                                         ("audio/wav", "voice.wav")])
async def test_safari_and_other_formats_get_the_right_file_name(ctype, name):
    async def handler(request: httpx.Request) -> httpx.Response:
        assert f'filename="{name}"'.encode() in request.content
        return httpx.Response(200, json={"transcript": "ok", "language_code": None})

    t = await speech(handler).transcribe(AUDIO, ctype)
    assert (t.text, t.language_code) == ("ok", None)


@pytest.mark.parametrize("status, kind", [(400, "bad_audio"), (429, "busy"), (503, "busy"), (500, "busy"),
                                          (402, "unavailable"), (403, "unavailable")])
async def test_sarvam_errors_become_three_kinds(status, kind):
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, json={"error": {"message": "x", "code": "y"}})

    with pytest.raises(SpeechError) as e:
        await speech(handler).transcribe(AUDIO, "audio/webm")
    assert e.value.kind == kind and e.value.status == status


async def test_not_audio_or_empty_never_leaves_the_server():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise AssertionError("no call expected")

    for audio, ctype in ((AUDIO, "video/mp4"), (AUDIO, "text/plain"), (b"", "audio/webm")):
        with pytest.raises(SpeechError) as e:
            await speech(handler).transcribe(audio, ctype)
        assert e.value.kind == "bad_audio"


async def test_a_timeout_is_busy():
    async def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow")

    with pytest.raises(SpeechError) as e:
        await speech(handler).transcribe(AUDIO, "audio/webm")
    assert e.value.kind == "busy"
