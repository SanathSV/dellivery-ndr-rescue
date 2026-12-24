"""Phase 4 T2: signed tokens, the shared password, Bearer headers and the try limiter (PHASE_04 D3, D4, D6)."""

from app.auth import CHAT, DESK, Signer, TryLimiter, bearer, password_ok


class Clock:
    def __init__(self, t: float = 1000.0):
        self.t = t

    def __call__(self) -> float:
        return self.t


def test_a_token_round_trips_and_expires():
    clock = Clock()
    s = Signer("secret-1", clock=clock)
    token, exp = s.sign(DESK, 60, n="Priya")
    assert exp == 1060 and s.verify(token, DESK)["n"] == "Priya"
    clock.t = 1061
    assert s.verify(token, DESK) is None


def test_a_token_is_bound_to_its_kind_and_its_secret():
    s = Signer("secret-1")
    token, _ = s.sign(CHAT, 60, c="conv-1")
    assert s.verify(token, DESK) is None and s.verify(token, CHAT)["c"] == "conv-1"
    assert Signer("secret-2").verify(token, CHAT) is None


def test_tampered_or_junk_tokens_are_refused():
    s = Signer("secret-1")
    token, _ = s.sign(DESK, 60, n="Priya")
    body, mac = token.split(".")
    forged = Signer("other").sign(DESK, 60, n="Admin")[0].split(".")[0] + "." + mac
    for bad in (None, "", "abc", "a.b.c", forged, body + "." + mac[:-2] + "AA", "." + mac):
        assert s.verify(bad, DESK) is None


def test_without_a_secret_tokens_last_only_for_this_process():
    a, b = Signer(None), Signer("")
    token, _ = a.sign(DESK, 60, n="x")
    assert a.verify(token, DESK) is not None and b.verify(token, DESK) is None


def test_password_and_bearer():
    assert password_ok("pw", "pw") and not password_ok("pw ", "pw")
    assert not password_ok("", "") and not password_ok("pw", None) and not password_ok(None, "pw")
    assert bearer("Bearer abc") == "abc" and bearer("bearer  abc ") == "abc"
    assert bearer(None) is None and bearer("Basic abc") is None and bearer("Bearer") is None


def test_the_limiter_locks_after_the_misses_and_unlocks_later():
    clock = Clock()
    lim = TryLimiter(3, 900, clock=clock)
    assert [lim.miss("AWB1") for _ in range(3)] == [False, False, True]
    assert lim.locked_for("AWB1") == 900 and lim.locked_for("AWB2") == 0
    clock.t += 899
    assert lim.locked_for("AWB1") == 1
    clock.t += 2
    assert lim.locked_for("AWB1") == 0 and lim.miss("AWB1") is False  # a fresh count after the lock


def test_a_success_clears_the_count():
    lim = TryLimiter(2, 60, clock=Clock())
    lim.miss("k")
    lim.clear("k")
    assert lim.miss("k") is False
