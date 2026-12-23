"""T8: sliding-window limiter (TMS-03) with a fake clock."""

import pytest

from app.limiter import SlidingWindowLimiter


class FakeTime:
    def __init__(self) -> None:
        self.t = 1000.0

    def now(self) -> float:
        return self.t

    async def sleep(self, seconds: float) -> None:
        self.t += seconds


async def test_never_more_than_26_in_any_60s_window():
    ft = FakeTime()
    lim = SlidingWindowLimiter(26, now=ft.now)
    sent: list[float] = []
    for _ in range(200):
        await lim.acquire(sleep=ft.sleep)
        sent.append(ft.t)
        ft.t += 0.1  # callers try to go much faster than allowed
    for i, start in enumerate(sent):
        in_window = sum(1 for t in sent[i:] if t < start + 60)
        assert in_window <= 26
    # and it is not needlessly slow: 200 sends take about 7 windows
    assert sent[-1] - sent[0] < 8 * 60


async def test_pause_blocks_until_it_expires():
    ft = FakeTime()
    lim = SlidingWindowLimiter(26, now=ft.now)
    lim.pause(20)
    assert lim.wait_time() == pytest.approx(20)
    await lim.acquire(sleep=ft.sleep)
    assert ft.t == pytest.approx(1020)


def test_pause_never_shortens_an_existing_pause():
    ft = FakeTime()
    lim = SlidingWindowLimiter(26, now=ft.now)
    lim.pause(30)
    lim.pause(5)
    assert lim.wait_time() == pytest.approx(30)


def test_window_frees_up_after_60_seconds():
    ft = FakeTime()
    lim = SlidingWindowLimiter(2, now=ft.now)
    lim.record()
    lim.record()
    assert lim.wait_time() == pytest.approx(60)
    ft.t += 60
    assert lim.wait_time() == 0 and lim.in_window() == 0


def test_rate_must_be_positive():
    with pytest.raises(ValueError):
        SlidingWindowLimiter(0)


async def test_min_interval_spaces_sends_evenly():
    ft = FakeTime()
    lim = SlidingWindowLimiter(50, now=ft.now, min_interval_s=1.2)
    sent = []
    for _ in range(5):
        await lim.acquire(sleep=ft.sleep)
        sent.append(ft.t)
    gaps = [b - a for a, b in zip(sent, sent[1:])]
    assert all(g == pytest.approx(1.2) for g in gaps)
