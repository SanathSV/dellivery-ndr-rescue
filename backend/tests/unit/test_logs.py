"""T12 / SAFE-01: the log masker. No network, no database."""

import io
import logging

from app import logs


def test_customer_digits_and_keys_are_masked():
    logs.add_secret("unit-key-0123456789")
    cases = {
        "GET /v1/pincodes/560038 HTTP/1.1": "GET /v1/pincodes/[PIN] HTTP/1.1",
        "call +91 98765 43210 or 9876543210": "call [PHONE] or [PHONE]",
        "key unit-key-0123456789 used": "key unit-key… used",
        "shape tms_abcdef0123456789abcd": "shape tms_abcd…",
        "Authorization: Bearer secret-token-123": "Authorization: Bearer [REDACTED]",
        '{"tms_api_key": "anything-at-all"}': '{"tms_api_key": "[REDACTED]"}',
        "api-subscription-key: sk_live_xyz": "api-subscription-key: [REDACTED]",
        "card 4111111111111111": "card [NUM]",
        "पिन ५६००३८": "पिन [PIN]",  # Devanagari digits are digits too
    }
    for raw, expected in cases.items():
        assert logs.redact(raw) == expected, raw


def test_a_url_sent_as_a_key_does_not_hide_the_tms_host():
    logs.add_secret("https://tms.example.cloudfront.net")
    line = 'HTTP Request: GET https://tms.example.cloudfront.net/v1/ndr?awb=DLVS3BFCB22D "HTTP/1.1 200 OK"'
    assert logs.redact(line) == line


def test_ids_short_numbers_and_timings_survive():
    for line in ["job 42 attempt 3 -> 200 0.284s", "at 2026-12-23T17:07:43.123456 from 127.0.0.1:40572",
                 "c_510f11e0227849b19567b997 DLVS3BFCB22D NDRSF73E2B66", "tms_response tms_status"]:
        assert logs.redact(line) == line


def _capture(logger_name: str = "test.logs") -> tuple[logging.Logger, io.StringIO, logging.Handler]:
    buf = io.StringIO()
    handler = logs.make_handler(buf)
    logger = logging.getLogger(logger_name)
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    logger.propagate = False
    return logger, buf, handler


def test_messages_args_and_exceptions_are_masked():
    logger, buf, handler = _capture()
    try:
        logger.info("customer phone %s pin %s", 9876543210, "560038")
        try:
            raise ValueError("bad row: phone 98765 43210, key unit-key-0123456789")
        except ValueError:
            logger.exception("settling failed")
    finally:
        logger.removeHandler(handler)
    out = buf.getvalue()
    assert "9876543210" not in out and "560038" not in out and "98765 43210" not in out
    assert "unit-key-0123456789" not in out
    assert "[PHONE]" in out and "[PIN]" in out and "Traceback" in out and "ValueError" in out


def test_uvicorn_access_lines_keep_their_shape():
    """uvicorn's access formatter unpacks record.args, so the filter must keep the tuple."""
    record = logging.LogRecord("uvicorn.access", logging.INFO, __file__, 1, '%s - "%s %s HTTP/%s" %d',
                               ("1.2.3.4:5000", "GET", "/v1/pincodes/560038", "1.1", 200), None)
    assert logs.RedactFilter().filter(record)
    assert record.args == ("1.2.3.4:5000", "GET", "/v1/pincodes/[PIN]", "1.1", 200)


def test_configure_is_idempotent_and_silences_sql_logging():
    root = logging.getLogger()
    logs.configure("INFO")
    count = len(root.handlers)
    logs.configure("DEBUG")
    assert len(root.handlers) == count
    assert sum(getattr(h, "_ndr_masked", False) for h in root.handlers) == 1
    assert logging.getLogger("sqlalchemy.engine").level == logging.WARNING
