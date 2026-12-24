"""Per-key TMS job queue (TMS-02..09).

Every TMS write is a row in `jobs`. One worker per TMS key sends jobs one at a time,
in priority order, through the key's rate limiter.

Lanes used in Phase 1:  P0 opt-out writes · P1 confirmed writes (earliest date first) ·
P3 verify-after-failure reads.

Rules this module guarantees (the engine does not have to remember them):
- The Idempotency-Key is `{ndr_id}:{action}`, stored when the job is created and sent on
  every attempt. The database refuses a second job with the same key (one write per key).
- The job is saved as `sending` BEFORE each call, so a crash mid-call is resent with the
  same key on restart (safe: the TMS replays the original result).
- 5xx / timeouts: retry with the same key after 2, 4, 8, 16, 32 s (+ jitter), `retry_max`
  retries. Then a P3 `GET /v1/shipments/{awb}` decides: change present -> done,
  otherwise failed (`write_failed`).
- 429: pause the key (Retry-After, capped), resend the same job with the same key.
- 4xx (422, 409 OPTED_OUT, ...): never retried; the job fails with the code in `result`.
- Every 2xx is checked against the request; a mismatch fails the job (`tms_mismatch`).
- An NDR's opt-out waits for that NDR's unfinished confirmed write (decision A).
- Chains (TMS-09): an address or payment-mode write comes first, the re-attempt `depends_on` it.
  If the parent fails, its waiting dependents are cancelled and never sent, except an opt-out,
  which always goes out (decision A only delays it).

Business decisions (desk items, BAD_DATE -> next working day, customer messages) are
made by the caller, via `wait_for()` or an `on_finished` callback.
"""

from __future__ import annotations

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from sqlalchemy import exists, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.clock import Clock, SystemClock
from app.models import Event, Job
from app.tms.client import Outcome, TmsClient, TmsResult
from app.limiter import SlidingWindowLimiter

log = logging.getLogger(__name__)

P0_OPT_OUT = 0
P1_WRITE = 1
P3_VERIFY = 3

TERMINAL = ("done", "failed", "cancelled")
ACTIVE = ("queued", "sending", "verifying")
WRITE_ACTIONS = ("reattempt", "opt-out", "address", "payment-mode", "rto")
_ADDRESS_FIELDS = ("line1", "landmark", "city", "pincode")


@dataclass(frozen=True)
class QueueConfig:
    rate_per_min: int = 26
    retry_max: int = 5  # retries after the first send -> waits of 2, 4, 8, 16, 32 s
    backoff_base_s: float = 2.0
    backoff_cap_s: float = 60.0
    jitter_s: float = 1.0
    max_retry_after_s: float = 60.0
    idle_poll_s: float = 1.0


@dataclass(frozen=True)
class JobView:
    id: int
    tms_key_id: int
    kind: str
    action: str
    ndr_pk: int | None
    awb: str
    conversation_id: str | None
    payload: dict[str, Any] | None
    idempotency_key: str | None
    priority: int
    status: str
    attempts: int
    depends_on: int | None
    last_error: str | None
    result: dict[str, Any] | None

    @classmethod
    def of(cls, j: Job) -> JobView:
        return cls(
            j.id, j.tms_key_id, j.kind, j.action, j.ndr_pk, j.awb, j.conversation_id, j.payload,
            j.idempotency_key, j.priority, j.status, j.attempts, j.depends_on, j.last_error, j.result,
        )

    @property
    def finished(self) -> bool:
        return self.status in TERMINAL


ClientFor = Callable[[int], TmsClient]
OnFinished = Callable[[JobView], Awaitable[None]]


def idempotency_key(ndr_id: str, action: str) -> str:
    return f"{ndr_id}:{action}"


def matches_request(action: str, request: dict[str, Any] | None, data: Any, verifying: bool = False) -> bool:
    """TMS-07: does a write response (or, with `verifying`, a later shipment read) show the requested change?

    A payment-mode response must carry the payment link (the customer needs it). A shipment read
    only has to show PREPAID_PENDING: we have not checked that it lists the link."""
    if not isinstance(data, dict):
        return False
    request = request or {}
    if action == "reattempt":
        return data.get("next_attempt") == {"date": request.get("date"), "slot": request.get("slot")}
    if action == "opt-out":
        return data.get("opted_out") is True
    if action == "address":
        echoed = data.get("address")
        return isinstance(echoed, dict) and all(echoed.get(k) == request.get(k) for k in _ADDRESS_FIELDS)
    if action == "payment-mode":
        return data.get("payment_mode") == "PREPAID_PENDING" and (verifying or bool(data.get("payment_link")))
    if action == "rto":
        return data.get("status") == "RTO_CONFIRMED"
    raise ValueError(f"no verification rule for {action!r}")


def _summary(result: TmsResult) -> dict[str, Any]:
    """What goes into events: outcome and the fields we verify, never the full body (PII)."""
    out: dict[str, Any] = {"outcome": result.outcome.value, "status": result.status}
    if result.code:
        out["code"] = result.code
    if isinstance(result.data, dict):
        for k in ("status", "next_attempt", "opted_out", "payment_mode"):
            if k in result.data:
                out[f"tms_{k}"] = result.data[k]
    return out


class JobQueue:
    def __init__(
        self,
        sessionmaker: async_sessionmaker[AsyncSession],
        client_for: ClientFor,
        config: QueueConfig | None = None,
        clock: Clock | None = None,
        rng: random.Random | None = None,
        autostart: bool = True,
    ):
        self._sm = sessionmaker
        self._client_for = client_for
        self.config = config or QueueConfig()
        self._clock = clock or SystemClock()
        self._rng = rng or random.Random()
        self._autostart = autostart
        self._workers: dict[int, asyncio.Task[None]] = {}
        self._wakes: dict[int, asyncio.Event] = {}
        self._limiters: dict[int, SlidingWindowLimiter] = {}
        self._rate_limited_in_a_row: dict[int, int] = {}
        self._done: dict[int, asyncio.Event] = {}
        self.on_finished: list[OnFinished] = []

    # --- public API --------------------------------------------------------------

    def limiter(self, tms_key_id: int) -> SlidingWindowLimiter:
        if tms_key_id not in self._limiters:
            self._limiters[tms_key_id] = SlidingWindowLimiter(self.config.rate_per_min)
        return self._limiters[tms_key_id]

    async def enqueue_write(
        self,
        *,
        tms_key_id: int,
        action: str,
        awb: str,
        ndr_id: str,
        ndr_pk: int | None = None,
        conversation_id: str | None = None,
        payload: dict[str, Any] | None = None,
        depends_on: int | None = None,
    ) -> int:
        """Create the write job (or return the existing one with the same key). Returns its id.

        `depends_on`: the job waits until that one has finished; if it failed, this one is
        cancelled (TMS-09). An opt-out finds its own parent (decision A) and ignores this."""
        if action not in WRITE_ACTIONS:
            raise ValueError(f"unsupported write action {action!r}")
        key = idempotency_key(ndr_id, action)
        priority = P0_OPT_OUT if action == "opt-out" else P1_WRITE
        async with self._sm() as s, s.begin():
            if action == "opt-out":
                depends_on = None
            if action == "opt-out" and ndr_pk is not None:
                # Decision A: the booking the customer already confirmed lands first.
                depends_on = await s.scalar(
                    select(Job.id)
                    .where(
                        Job.tms_key_id == tms_key_id,
                        Job.ndr_pk == ndr_pk,
                        Job.kind == "write",
                        Job.action != "opt-out",
                        Job.status.in_(ACTIVE),
                    )
                    .order_by(Job.id.desc())
                    .limit(1)
                )
            stmt = (
                pg_insert(Job)
                .values(
                    tms_key_id=tms_key_id, kind="write", action=action, ndr_pk=ndr_pk, awb=awb,
                    conversation_id=conversation_id, payload=payload or {}, idempotency_key=key,
                    priority=priority, due_at=self._clock.now(), depends_on=depends_on,
                )
                .on_conflict_do_nothing(
                    index_elements=[Job.tms_key_id, Job.idempotency_key],
                    index_where=text("idempotency_key IS NOT NULL"),
                )
                .returning(Job.id)
            )
            job_id = await s.scalar(stmt)
            if job_id is None:
                job_id = await s.scalar(
                    select(Job.id).where(Job.tms_key_id == tms_key_id, Job.idempotency_key == key)
                )
                log.info("job %s already exists for this idempotency key; not creating another", job_id)
            else:
                s.add(self._event(ndr_pk, conversation_id, "job_queued",
                                  {"job_id": job_id, "action": action, "idempotency_key": key,
                                   "priority": priority, "depends_on": depends_on}))
        self._kick(tms_key_id)
        return job_id  # type: ignore[return-value]

    async def pending_writes(self, tms_key_id: int) -> int:
        """Write jobs on this key not sent or answered yet (queued or sending). Feed reads wait while there
        are any (PHASE_03 D7: opt-outs and bookings first); the pacer pauses above PACER_MAX_QUEUE (INT-04)."""
        async with self._sm() as s:
            n = await s.scalar(select(func.count(Job.id)).where(
                Job.tms_key_id == tms_key_id, Job.kind == "write", Job.status.in_(("queued", "sending"))))
        return int(n or 0)

    async def get(self, job_id: int) -> JobView:
        async with self._sm() as s:
            job = await s.get(Job, job_id)
            if job is None:
                raise KeyError(job_id)
            return JobView.of(job)

    async def wait_for(self, job_id: int, timeout: float) -> JobView:
        """Wait until the job is done/failed/cancelled, or the timeout passes. Returns the latest state."""
        event = self._done.setdefault(job_id, asyncio.Event())  # before reading, so no finish is missed
        view = await self.get(job_id)
        if view.finished:
            self._done.pop(job_id, None)
            return view
        try:
            await asyncio.wait_for(event.wait(), timeout)
        except TimeoutError:
            pass
        return await self.get(job_id)

    async def rewrite(self, job_id: int, payload: dict[str, Any]) -> None:
        """Resend a job that the TMS rejected with a 422, with a new body and the SAME key.

        Allowed because a 422 is not stored under the key (verified in the sandbox).
        Used for BAD_DATE -> next working day.
        """
        async with self._sm() as s, s.begin():
            job = await s.get(Job, job_id, with_for_update=True)
            if job is None or job.status != "failed" or (job.result or {}).get("status") != 422:
                raise ValueError("only a job that failed with a 422 can be rewritten")
            job.payload, job.status, job.attempts, job.due_at = payload, "queued", 0, self._clock.now()
            job.last_error, job.result = None, None
            s.add(self._event(job.ndr_pk, job.conversation_id, "job_rewritten",
                              {"job_id": job.id, "idempotency_key": job.idempotency_key, "payload": payload}))
            key_id = job.tms_key_id
        self._kick(key_id)

    async def retry_failed(self, job_id: int) -> None:
        """Desk retry of a failed write: same payload, SAME idempotency key (TMS-06)."""
        async with self._sm() as s, s.begin():
            job = await s.get(Job, job_id, with_for_update=True)
            if job is None or job.kind != "write" or job.status != "failed":
                raise ValueError("only a failed write job can be retried")
            job.status, job.attempts, job.due_at, job.last_error = "queued", 0, self._clock.now(), None
            s.add(self._event(job.ndr_pk, job.conversation_id, "job_retry_requested",
                              {"job_id": job.id, "idempotency_key": job.idempotency_key}))
            key_id = job.tms_key_id
        self._kick(key_id)

    async def requeue(self, job_id: int, payload: dict[str, Any] | None = None, depends_on: int | None = None) -> None:
        """Desk (Phase 4): send a failed or cancelled write again under its SAME key (TMS-06).

        A new body is only allowed when the TMS can't have stored the old one: after a 422 (verified: a
        422 is not stored under the key) or when the job was never sent (cancelled after its parent
        failed). Otherwise the same body goes again, so a write that may have landed is replayed, not
        changed. `depends_on`: the chain's first job, when it is sent again too (TMS-09)."""
        async with self._sm() as s, s.begin():
            job = await s.get(Job, job_id, with_for_update=True)
            if job is None or job.kind != "write" or job.status not in ("failed", "cancelled"):
                raise ValueError("only a failed or cancelled write can be sent again")
            new_body = payload is not None and payload != (job.payload or {})
            if new_body and job.status != "cancelled" and (job.result or {}).get("status") != 422:
                raise ValueError("a write that may have reached the TMS can only be sent again as it was")
            if new_body:
                job.payload = payload
            job.status, job.attempts, job.due_at = "queued", 0, self._clock.now()
            job.last_error, job.result, job.depends_on = None, None, depends_on
            s.add(self._event(job.ndr_pk, job.conversation_id, "job_requeued",
                              {"job_id": job.id, "idempotency_key": job.idempotency_key, "new_body": new_body,
                               "depends_on": depends_on}))
            key_id = job.tms_key_id
        self._kick(key_id)

    async def recover(self) -> None:
        """At startup: jobs left `sending` by a crash go back to `queued`; start workers for open work."""
        async with self._sm() as s, s.begin():
            await s.execute(update(Job).where(Job.status == "sending").values(status="queued"))
            keys = (await s.scalars(select(Job.tms_key_id).where(Job.status.in_(ACTIVE)).distinct())).all()
        for k in keys:
            self.ensure_worker(k)

    def ensure_worker(self, tms_key_id: int) -> None:
        task = self._workers.get(tms_key_id)
        if task is None or task.done():
            self._wakes.setdefault(tms_key_id, asyncio.Event())
            self._workers[tms_key_id] = asyncio.create_task(self._worker(tms_key_id), name=f"tms-worker-{tms_key_id}")

    async def stop(self) -> None:
        tasks = list(self._workers.values())
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._workers.clear()

    # --- worker --------------------------------------------------------------------

    def _kick(self, tms_key_id: int) -> None:
        self._wakes.setdefault(tms_key_id, asyncio.Event()).set()
        if self._autostart:
            self.ensure_worker(tms_key_id)

    async def _worker(self, k: int) -> None:
        wake = self._wakes.setdefault(k, asyncio.Event())
        limiter = self.limiter(k)
        while True:
            try:
                job = await self._pick(k)
                if job is None:
                    wake.clear()
                    delay = await self._idle_delay(k)
                    if delay is None and self._autostart and not wake.is_set():
                        # Nothing queued for this key: stop instead of polling. The next enqueue starts a
                        # new worker (_kick). No await between this check and the return, so no job can
                        # slip in unseen. (Idle workers polling every second, one per key, slowed every
                        # request once test mode had made a few hundred keys.)
                        if self._workers.get(k) is asyncio.current_task():
                            del self._workers[k]
                        return
                    delay = delay if delay is not None else self.config.idle_poll_s
                    try:
                        await asyncio.wait_for(wake.wait(), delay)
                    except TimeoutError:
                        pass
                    continue
                await limiter.acquire()
                try:
                    result = await self._send(job)
                except Exception as exc:  # a bug, not a TMS answer: fail the job, don't leave it `sending`
                    log.exception("job %s could not be sent", job.id)
                    await self._finish(job.id, "failed", TmsResult(Outcome.REJECTED, message=type(exc).__name__),
                                       "internal_error", "tms_response")
                    continue
                await self._handle(job, result, limiter)
            except asyncio.CancelledError:
                raise
            except Exception:  # never let one bad job kill the key's worker
                log.exception("TMS worker for key %s hit an error; continuing", k)
                await asyncio.sleep(self.config.idle_poll_s)

    def _pickable(self, k: int):
        parent = aliased(Job)
        deps_done = exists().where(parent.id == Job.depends_on, parent.status.in_(TERMINAL))
        return (
            Job.tms_key_id == k,
            Job.status == "queued",
            (Job.depends_on.is_(None)) | deps_done,
        )

    async def _pick(self, k: int) -> JobView | None:
        now = self._clock.now()
        async with self._sm() as s, s.begin():
            job = await s.scalar(
                select(Job)
                .where(*self._pickable(k), Job.due_at <= now)
                .order_by(Job.priority, Job.payload["date"].astext.asc().nulls_last(), Job.due_at, Job.id)
                .limit(1)
                .with_for_update(skip_locked=True)
            )
            if job is None:
                return None
            job.status = "sending"  # saved BEFORE the call (TMS-05)
            job.attempts += 1
            s.add(self._event(job.ndr_pk, job.conversation_id, "tms_request",
                              {"job_id": job.id, "action": job.action, "attempt": job.attempts,
                               "idempotency_key": job.idempotency_key}))
            return JobView.of(job)

    async def _idle_delay(self, k: int) -> float | None:
        """Seconds until this key's next job is due (at most idle_poll_s); None when nothing is queued.

        A job waiting on another (`depends_on`) counts as queued, so the worker stays for it."""
        async with self._sm() as s:
            next_due = await s.scalar(select(func.min(Job.due_at)).where(*self._pickable(k)))
            if next_due is None:
                waiting = await s.scalar(select(func.count(Job.id)).where(Job.tms_key_id == k, Job.status == "queued"))
                return self.config.idle_poll_s if waiting else None
        seconds = (next_due - self._clock.now()).total_seconds()
        return min(max(seconds, 0.005), self.config.idle_poll_s)

    async def _send(self, job: JobView) -> TmsResult:
        client = self._client_for(job.tms_key_id)
        p = job.payload or {}
        if job.kind == "verify":
            return await client.get_shipment(job.awb)
        if job.action == "reattempt":
            return await client.reattempt(
                job.awb, p["date"], p["slot"], p.get("note"), idempotency_key=job.idempotency_key or ""
            )
        if job.action == "opt-out":
            return await client.opt_out(job.awb, idempotency_key=job.idempotency_key or "")
        if job.action == "address":
            return await client.update_address(job.awb, p["line1"], p.get("landmark"), p["city"], p["pincode"],
                                               idempotency_key=job.idempotency_key or "")
        if job.action == "payment-mode":
            return await client.set_payment_mode(job.awb, p.get("mode", "prepaid"),
                                                 idempotency_key=job.idempotency_key or "")
        if job.action == "rto":
            return await client.rto(job.awb, p.get("reason") or "customer_refused",
                                    idempotency_key=job.idempotency_key or "")
        raise ValueError(f"cannot send job kind={job.kind} action={job.action}")

    # --- outcomes ------------------------------------------------------------------

    def _backoff(self, failures: int) -> float:
        delay = min(self.config.backoff_base_s * (2 ** (failures - 1)), self.config.backoff_cap_s)
        return delay + self._rng.uniform(0, self.config.jitter_s)

    async def _handle(self, job: JobView, result: TmsResult, limiter: SlidingWindowLimiter) -> None:
        log.info("job %s %s/%s attempt %s -> %s %s", job.id, job.kind, job.action, job.attempts,
                 result.outcome.value, result.status)
        k = job.tms_key_id
        if result.outcome is Outcome.RATE_LIMITED:
            n = self._rate_limited_in_a_row.get(k, 0) + 1
            self._rate_limited_in_a_row[k] = n
            wait = result.retry_after_s if result.retry_after_s is not None else self._backoff(n)
            wait = min(wait, self.config.max_retry_after_s)
            limiter.pause(wait)
            await self._requeue(job, due_in=0.0, count_attempt=False,
                                event=("tms_rate_limited", {"pause_s": round(wait, 3), **_summary(result)}))
            return
        self._rate_limited_in_a_row[k] = 0

        if job.kind == "verify":
            await self._handle_verify(job, result)
            return

        if result.outcome is Outcome.OK:
            if matches_request(job.action, job.payload, result.data):
                await self._finish(job.id, "done", result, None, "tms_response")
            else:
                await self._finish(job.id, "failed", result, "tms_mismatch", "tms_response")
        elif result.outcome is Outcome.REJECTED:
            await self._finish(job.id, "failed", result, "rejected", "tms_response")
        elif job.attempts <= self.config.retry_max:
            delay = self._backoff(job.attempts)
            await self._requeue(job, due_in=delay, count_attempt=True,
                                event=("tms_retry_scheduled", {"in_s": round(delay, 3), **_summary(result)}))
        else:
            await self._start_verification(job, result)

    async def _handle_verify(self, vjob: JobView, result: TmsResult) -> None:
        parent_id = int((vjob.payload or {})["parent_id"])
        if result.outcome is Outcome.TRANSIENT and vjob.attempts <= self.config.retry_max:
            delay = self._backoff(vjob.attempts)
            await self._requeue(vjob, due_in=delay, count_attempt=True,
                                event=("tms_retry_scheduled", {"in_s": round(delay, 3), **_summary(result)}))
            return
        if result.outcome is Outcome.OK:
            await self._finish(vjob.id, "done", result, None, "tms_response")
            parent = await self.get(parent_id)
            present = matches_request(parent.action, parent.payload, result.data, verifying=True)
            await self._finish(parent_id, "done" if present else "failed", result,
                               None if present else "write_failed", "tms_verified",
                               extra={"change_present": present})
        else:
            await self._finish(vjob.id, "failed", result, "verify_failed", "tms_response")
            await self._finish(parent_id, "failed", result, "write_unknown", "tms_verified",
                               extra={"change_present": None})

    async def _requeue(self, job: JobView, due_in: float, count_attempt: bool,
                       event: tuple[str, dict[str, Any]]) -> None:
        async with self._sm() as s, s.begin():
            row = await s.get(Job, job.id, with_for_update=True)
            assert row is not None
            row.status = "queued"
            if not count_attempt:
                row.attempts = max(0, row.attempts - 1)  # a 429 was not an attempt at the write
            if due_in > 0:
                row.due_at = self._clock.now() + timedelta(seconds=due_in)
            s.add(self._event(row.ndr_pk, row.conversation_id, event[0], {"job_id": row.id, **event[1]}))

    async def _start_verification(self, job: JobView, last: TmsResult) -> None:
        async with self._sm() as s, s.begin():
            row = await s.get(Job, job.id, with_for_update=True)
            assert row is not None
            row.status = "verifying"
            row.result = {"outcome": last.outcome.value, "status": last.status, "message": last.message}
            s.add(Job(tms_key_id=row.tms_key_id, kind="verify", action="verify", ndr_pk=row.ndr_pk,
                      awb=row.awb, conversation_id=row.conversation_id, payload={"parent_id": row.id},
                      priority=P3_VERIFY, due_at=self._clock.now()))
            s.add(self._event(row.ndr_pk, row.conversation_id, "tms_verify_started",
                              {"job_id": row.id, "after_attempts": row.attempts}))
        self._kick(job.tms_key_id)

    async def _finish(self, job_id: int, status: str, result: TmsResult, error: str | None, event_type: str,
                      extra: dict[str, Any] | None = None) -> None:
        async with self._sm() as s, s.begin():
            row = await s.get(Job, job_id, with_for_update=True)
            assert row is not None
            row.status = status
            row.last_error = error
            row.result = {
                "outcome": result.outcome.value, "status": result.status, "code": result.code,
                "message": result.message, "data": result.data,
            }
            s.add(self._event(row.ndr_pk, row.conversation_id, event_type,
                              {"job_id": row.id, "job_status": status, "error": error,
                               **(extra or {}), **_summary(result)}))
            view = JobView.of(row)
            cancelled = await self._cancel_dependents(s, row) if status in ("failed", "cancelled") else []
        for v in [view, *cancelled]:
            if not v.finished:
                continue
            done = self._done.pop(v.id, None)
            if done:
                done.set()
            for cb in list(self.on_finished):
                try:
                    await cb(v)
                except Exception:
                    log.exception("on_finished callback failed for job %s", v.id)
        if view.finished:
            self._kick(view.tms_key_id)  # a dependent job may now be free to run

    async def _cancel_dependents(self, s: AsyncSession, parent: Job) -> list[JobView]:
        """TMS-09: the re-attempt after a failed address / payment-mode write is never sent.

        Opt-outs are not cancelled: they only wait (decision A). Cancelling cascades down the chain."""
        out: list[JobView] = []
        todo = [parent]
        while todo:
            p = todo.pop()
            rows = (await s.scalars(select(Job).where(Job.depends_on == p.id, Job.status == "queued",
                                                      Job.action != "opt-out").with_for_update())).all()
            for row in rows:
                row.status, row.last_error = "cancelled", "parent_failed"
                row.result = {"parent_id": p.id, "parent_status": p.status, "parent_error": p.last_error}
                s.add(self._event(row.ndr_pk, row.conversation_id, "job_cancelled",
                                  {"job_id": row.id, "parent_id": p.id, "reason": "parent_failed"}))
                out.append(JobView.of(row))
                todo.append(row)
        return out

    def _event(self, ndr_pk: int | None, conversation_id: str | None, type_: str,
               data: dict[str, Any]) -> Event:
        return Event(at=self._clock.now(), ndr_pk=ndr_pk, conversation_id=conversation_id,
                     actor="tms", type=type_, data=data)
