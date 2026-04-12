"""
Scheduler schedule computation — unified next-run-at calculator.

Supports four schedule kinds:
  • "cron"   — standard cron expression (5/6 fields) via croniter, with timezone
  • "at"     — one-shot absolute timestamp (epoch seconds)
  • "every"  — fixed interval (seconds), anchored
  • "simple" — legacy HH:MM + repeat pattern (daily/weekdays/weekly/once)

Inspired by moltbot's schedule.ts but Pythonic and simpler.
"""

from __future__ import annotations

import datetime
import logging
import time
from typing import TYPE_CHECKING

from croniter import croniter

if TYPE_CHECKING:
    from cortex.scheduler.state import UserSchedule

logger = logging.getLogger(__name__)

# ── Constants ───────────────────────────────────────────────────────

MIN_REFIRE_GAP_S = 2.0       # Minimum gap between consecutive fires of the same schedule
MAX_TIMER_DELAY_S = 15.0     # Maximum sleep between timer wakes (cap for drift protection)


# ── Timezone helpers ────────────────────────────────────────────────

def _resolve_tz(tz_str: str) -> datetime.tzinfo:
    """Resolve IANA timezone string to a tzinfo, falling back to local."""
    if not tz_str:
        return datetime.datetime.now().astimezone().tzinfo  # type: ignore[return-value]
    try:
        import zoneinfo
        return zoneinfo.ZoneInfo(tz_str)
    except (ImportError, KeyError):
        logger.warning("Unknown timezone '%s', falling back to local", tz_str)
        return datetime.datetime.now().astimezone().tzinfo  # type: ignore[return-value]


# ── Core computation ────────────────────────────────────────────────

def compute_next_run_at(schedule: UserSchedule, now: float | None = None) -> float | None:
    """
    Compute the next run timestamp (epoch seconds) for a schedule.

    Returns None if the schedule should not fire again (e.g. expired one-shot).
    """
    now = now or time.time()
    kind = schedule.schedule_kind or "simple"

    if kind == "cron":
        return _next_cron(schedule, now)
    elif kind == "at":
        return _next_at(schedule, now)
    elif kind == "every":
        return _next_every(schedule, now)
    elif kind == "simple":
        return _next_simple(schedule, now)
    else:
        logger.warning("Unknown schedule_kind '%s' for schedule %s", kind, schedule.id)
        return None


def _next_cron(schedule: UserSchedule, now: float) -> float | None:
    """Compute next run for a cron expression schedule."""
    expr = schedule.cron_expr
    if not expr:
        return None

    try:
        tz = _resolve_tz(schedule.timezone)
        dt_now = datetime.datetime.fromtimestamp(now, tz=tz)
        cron = croniter(expr, dt_now)
        next_dt = cron.get_next(datetime.datetime)
        next_ts = next_dt.timestamp()

        # Safety: ensure next run is in the future
        if next_ts <= now:
            # Retry from 1 second ahead (edge case with sub-second precision)
            dt_retry = datetime.datetime.fromtimestamp(now + 1, tz=tz)
            cron2 = croniter(expr, dt_retry)
            next_dt2 = cron2.get_next(datetime.datetime)
            next_ts = next_dt2.timestamp()

        return next_ts if next_ts > now else None
    except (ValueError, KeyError, TypeError) as e:
        logger.error("Invalid cron expression '%s': %s", expr, e)
        return None


def _next_at(schedule: UserSchedule, now: float) -> float | None:
    """Compute next run for a one-shot 'at' schedule."""
    run_at = schedule.run_at
    if not run_at or run_at <= now:
        return None
    return run_at


def _next_every(schedule: UserSchedule, now: float) -> float | None:
    """Compute next run for a fixed-interval schedule."""
    interval = schedule.interval_s
    if not interval or interval <= 0:
        return None

    anchor = schedule.created_at or now
    if now < anchor:
        return anchor

    elapsed = now - anchor
    steps = int(elapsed / interval) + 1
    return anchor + steps * interval


def _next_simple(schedule: UserSchedule, now: float) -> float | None:
    """Compute next run for legacy simple (HH:MM + repeat) schedule.

    Backward compatible with the old check_user_schedules logic,
    but returns a precise timestamp instead of relying on HH:MM matching.
    """
    time_str = schedule.time  # "HH:MM"
    if not time_str or ":" not in time_str:
        return None

    try:
        hour, minute = int(time_str.split(":")[0]), int(time_str.split(":")[1])
    except (ValueError, IndexError):
        return None

    tz = _resolve_tz(schedule.timezone)
    dt_now = datetime.datetime.fromtimestamp(now, tz=tz)

    # Date constraint (one-shot with specific date)
    if schedule.date:
        try:
            parts = schedule.date.split("-")
            year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
            target = datetime.datetime(
                year, month, day, hour, minute, 0, 0, tzinfo=tz,
            )
            ts = target.timestamp()
            return ts if ts > now else None
        except (ValueError, IndexError):
            return None

    # Build candidate: today at HH:MM (use constructor for DST safety)
    candidate = datetime.datetime(
        dt_now.year, dt_now.month, dt_now.day, hour, minute, 0, 0, tzinfo=tz,
    )
    if candidate.timestamp() <= now:
        candidate += datetime.timedelta(days=1)

    repeat = schedule.repeat or "daily"

    if repeat == "once":
        # Already ran? Don't schedule again
        if schedule.last_run_at:
            return None
        return candidate.timestamp()

    if repeat == "daily":
        return candidate.timestamp()

    if repeat == "weekdays":
        # Skip to next weekday
        while candidate.weekday() >= 5:  # 5=Sat, 6=Sun
            candidate += datetime.timedelta(days=1)
        return candidate.timestamp()

    if repeat == "weekly":
        # Run on same day of week as creation
        if schedule.created_at:
            created_dt = datetime.datetime.fromtimestamp(schedule.created_at, tz=tz)
            target_weekday = created_dt.weekday()
        else:
            target_weekday = dt_now.weekday()

        while candidate.weekday() != target_weekday:
            candidate += datetime.timedelta(days=1)
        return candidate.timestamp()

    # Unknown repeat — default to daily
    return candidate.timestamp()


# ── Timer delay computation ─────────────────────────────────────────

def compute_next_wake_at(schedules: list[UserSchedule], now: float | None = None) -> float | None:
    """
    Find the earliest next_run_at across all enabled schedules.

    Returns None if no schedule needs to fire.
    """
    now = now or time.time()
    earliest: float | None = None

    for s in schedules:
        if not s.enabled:
            continue

        # Use cached next_run_at if available and in the future
        next_at = s.next_run_at
        if next_at is None or next_at <= now:
            # Recompute
            next_at = compute_next_run_at(s, now)

        if next_at is not None and next_at > now:
            if earliest is None or next_at < earliest:
                earliest = next_at

    return earliest


def compute_sleep_delay(
    schedules: list[UserSchedule],
    *,
    now: float | None = None,
    max_delay: float = MAX_TIMER_DELAY_S,
    min_gap: float = MIN_REFIRE_GAP_S,
) -> float:
    """
    Compute how long the timer loop should sleep before next wake.

    Returns a bounded delay in seconds:
      - At least min_gap (anti-hot-loop)
      - At most max_delay (drift protection)
    """
    now = now or time.time()
    next_at = compute_next_wake_at(schedules, now)

    if next_at is None:
        return max_delay

    raw_delay = next_at - now
    # Floor: prevent tight loop
    floored = max(raw_delay, min_gap)
    # Cap: prevent long drift
    return min(floored, max_delay)
