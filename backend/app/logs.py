"""Masked logging (SAFE-01).

Every log line (ours, uvicorn's, libraries') passes through `redact()` before it is written:
- Keys: every TMS key the registry knows and the Sarvam key become their display form
  (`tms_654d…`). Values after `Bearer`, `api-subscription-key`, `tms_api_key` and `api_key`
  are removed, and anything shaped like a TMS key is shortened even if it was never registered.
- Customer digits, with the masker's own phone pattern (rules/masking.py): phone numbers become
  [PHONE], 6-digit runs (pincodes) [PIN], longer runs [NUM]. Digits inside identifiers (AWBs,
  conversation ids), decimals and short numbers (status codes, job ids, ports) stay: logs need them.
- Exception messages and tracebacks get the same treatment.

Names and addresses have no shape a filter can find. So the rules are: code never logs customer
text or NDR fields, SQLAlchemy never logs query parameters or rows (`hide_parameters=True` in
app.db, and its loggers are kept at WARNING here). tests/integration/test_logs.py runs a full
conversation with every logger at DEBUG and checks the output.

Remaining gap: a database driver quotes a value it cannot convert in its own error text. Digits
in it are still masked; a name would not be. Our code passes typed values, so that takes a bug.
"""

from __future__ import annotations

import logging
import re
import sys
import threading
from typing import TextIO

from app.rules.masking import PHONE_PATTERN

FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"

_secrets: set[str] = set()
_lock = threading.Lock()

_BEARER = re.compile(r"(?i)\b(bearer\s+)[^\s\"',}]+")
_KEY_FIELD = re.compile(r"(?i)((?:api-subscription-key|tms_api_key|api_key)[\"']?\s*[:=]\s*[\"']?)[^\s\"',}]+")
_TMS_KEY = re.compile(r"\btms_[0-9a-f]{16,}\b")
_PHONE = re.compile(rf"(?<![\w.]){PHONE_PATTERN}(?![\w])")
_LONG_DIGITS = re.compile(r"(?<![\w.])\d{6,}(?![\w])")


def display(secret: str) -> str:
    """How a key may appear in logs and screens: its first 8 characters."""
    return secret[:8] + "…"


def add_secret(value: str | None) -> None:
    """Never write this value to a log again (TMS keys, the Sarvam key).

    A URL is not a key: someone once sent the TMS base URL as `tms_api_key` to the eval hook, and
    every TMS request line after that read `GET https://…/v1/ndr`."""
    if value and len(value.strip()) >= 8 and "://" not in value:
        with _lock:
            _secrets.add(value.strip())


def redact(text: str) -> str:
    with _lock:
        known = sorted(_secrets, key=len, reverse=True)
    for secret in known:
        if secret in text:
            text = text.replace(secret, display(secret))
    text = _BEARER.sub(r"\1[REDACTED]", text)
    text = _KEY_FIELD.sub(r"\1[REDACTED]", text)
    text = _TMS_KEY.sub(lambda m: display(m.group(0)), text)
    text = _PHONE.sub("[PHONE]", text)
    return _LONG_DIGITS.sub(lambda m: "[PIN]" if len(m.group(0)) == 6 else "[NUM]", text)


class RedactFilter(logging.Filter):
    """Attached to every handler, so it sees each record before it is written."""

    def filter(self, record: logging.LogRecord) -> bool:
        if record.name == "uvicorn.access" and isinstance(record.args, tuple):
            # uvicorn's access formatter unpacks the args; keep the tuple, clean the strings.
            record.args = tuple(redact(a) if isinstance(a, str) else a for a in record.args)
        else:
            try:
                message = record.getMessage()
            except Exception:  # noqa: BLE001 - a broken format string must not stop logging
                message = f"{record.msg!s} {record.args!s}"
            record.msg, record.args = redact(message), None
        if record.exc_info and not record.exc_text:
            record.exc_text = logging.Formatter().formatException(record.exc_info)
        if record.exc_text:
            record.exc_text = redact(record.exc_text)
        if record.stack_info:
            record.stack_info = redact(record.stack_info)
        return True


def make_handler(stream: TextIO | None = None) -> logging.Handler:
    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(logging.Formatter(FORMAT))
    handler.addFilter(RedactFilter())
    handler._ndr_masked = True  # type: ignore[attr-defined]
    return handler


def configure(level: str = "INFO") -> None:
    """Idempotent. Run once at app start (after uvicorn has set up its own loggers)."""
    root = logging.getLogger()
    if not any(getattr(h, "_ndr_masked", False) for h in root.handlers):
        root.addHandler(make_handler())
        root.setLevel(level.upper())
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, RedactFilter) for f in handler.filters):
                handler.addFilter(RedactFilter())
    # Never log SQL parameters or result rows, whatever the root level is.
    for name in ("sqlalchemy.engine", "sqlalchemy.pool", "sqlalchemy.orm"):
        logging.getLogger(name).setLevel(logging.WARNING)
