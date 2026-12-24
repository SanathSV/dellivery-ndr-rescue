"""Signed tokens and try limits for the console and the web chat (PHASE_04 D3, D4, D6). Stdlib only.

A token is `<payload>.<signature>`: the payload is base64url JSON, the signature HMAC-SHA256 of it with
DESK_TOKEN_SECRET. Every token has a kind (`desk` = an agent, `chat` = one customer's conversation) and
an expiry; a token of one kind is never accepted as the other. Tokens travel in the `Authorization`
header or a socket's first frame, never in a URL, so they don't end up in access logs.

`TryLimiter` counts misses per key (an AWB, a client address) in a window: after `max_misses` the key
is locked for `lockout_s`. It lives in memory: a restart clears it (pilot level, said in the README).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

DESK, CHAT = "desk", "chat"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Signer:
    def __init__(self, secret: str | None, clock: Callable[[], float] = time.time):
        """`secret` empty or None: a random one for this process (tokens die with a restart)."""
        self._key = (secret or "").encode("utf-8") or secrets.token_bytes(32)
        self._clock = clock

    def sign(self, kind: str, ttl_s: float, **claims: Any) -> tuple[str, float]:
        """A token of this kind for `ttl_s` seconds. Returns (token, expires_at as unix seconds)."""
        exp = self._clock() + ttl_s
        body = _b64(json.dumps({"k": kind, "exp": round(exp), **claims}, separators=(",", ":")).encode("utf-8"))
        return f"{body}.{self._mac(body)}", exp

    def verify(self, token: str | None, kind: str) -> dict[str, Any] | None:
        """The claims of a valid, unexpired token of this kind; None for anything else."""
        if not token or token.count(".") != 1 or len(token) > 2000:
            return None
        body, mac = token.split(".")
        if not hmac.compare_digest(mac, self._mac(body)):
            return None
        try:
            claims = json.loads(_unb64(body))
        except (ValueError, UnicodeDecodeError):
            return None
        if not isinstance(claims, dict) or claims.get("k") != kind:
            return None
        if not isinstance(claims.get("exp"), (int, float)) or claims["exp"] < self._clock():
            return None
        return claims

    def _mac(self, body: str) -> str:
        return _b64(hmac.new(self._key, body.encode("ascii"), hashlib.sha256).digest())


def password_ok(given: str | None, expected: str | None) -> bool:
    """Constant-time compare; an empty expected password never matches."""
    if not expected or given is None:
        return False
    return hmac.compare_digest(given.encode("utf-8"), expected.encode("utf-8"))


def bearer(header: str | None) -> str | None:
    if not header:
        return None
    scheme, _, token = header.partition(" ")
    return token.strip() or None if scheme.lower() == "bearer" else None


@dataclass
class TryLimiter:
    max_misses: int
    lockout_s: float
    clock: Callable[[], float] = time.monotonic
    _misses: dict[str, list[float]] = field(default_factory=dict)
    _locked_until: dict[str, float] = field(default_factory=dict)

    def locked_for(self, key: str) -> float:
        """Seconds this key stays locked (0 = not locked)."""
        until = self._locked_until.get(key)
        if until is None:
            return 0.0
        left = until - self.clock()
        if left <= 0:
            self._locked_until.pop(key, None)
            return 0.0
        return left

    def miss(self, key: str) -> bool:
        """Count one miss. Returns True when this miss locked the key."""
        now = self.clock()
        recent = [t for t in self._misses.get(key, []) if now - t < self.lockout_s] + [now]
        if len(recent) >= self.max_misses:
            self._misses.pop(key, None)
            self._locked_until[key] = now + self.lockout_s
            return True
        self._misses[key] = recent
        if len(self._misses) > 50_000:  # never grow without bound
            self._misses.pop(next(iter(self._misses)))
        return False

    def clear(self, key: str) -> None:
        self._misses.pop(key, None)
