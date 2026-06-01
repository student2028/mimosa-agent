"""User schedule model and next-run computation for REST + WebUI."""

from __future__ import annotations

import datetime
import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from typing import Any

from cortex.core.cron import is_cron_match_at


@dataclass(frozen=True)
class ScheduleTickAction:
    """Result of evaluating one due schedule at time *now*."""
    should_trigger: bool
    delete_after: bool
    next_run: float | None = None
    iterations: int | None = None

@dataclass
class UserSchedule:
    id: str = ""
    type: str = "task"
    title: str = ""
    prompt: str = ""
    cascade_id: str = ""
    agent_id: str = ""
    time: str = "09:00"
    date: str = ""
    repeat: str = "daily"
    schedule_kind: str = "simple"
    cron_expr: str = ""
    timezone: str = ""
    interval_s: float = 0.0
    run_at: float = 0.0
    enabled: bool = True
    cancel_on_wakeup: bool = False
    max_iterations: int | None = None
    iterations: int = 0
    next_run: float = 0.0
    created_at: float = 0.0
    source: str = "manual"
    category: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["next_run_at"] = self.next_run
        return d

    def to_db_row(self) -> dict[str, Any]:
        meta = {
            "type": self.type,
            "schedule_kind": self.schedule_kind,
            "time": self.time,
            "date": self.date,
            "repeat": self.repeat,
            "timezone": self.timezone,
            "interval_s": self.interval_s,
            "run_at": self.run_at,
            "source": self.source,
            "category": self.category,
            **self.metadata,
        }
        return {
            "id": self.id,
            "cascade_id": self.cascade_id,
            "agent_id": self.agent_id,
            "prompt": self.prompt,
            "title": self.title,
            "cron_expr": self.cron_expr or None,
            "max_iterations": self.max_iterations,
            "iterations": self.iterations,
            "next_run": self.next_run,
            "created_at": self.created_at,
            "cancel_on_wakeup": self.cancel_on_wakeup,
            "enabled": self.enabled,
            "metadata_json": json.dumps(meta, ensure_ascii=False),
        }

    @classmethod
    def from_db_row(cls, row: dict[str, Any]) -> UserSchedule:
        meta = row.get("metadata_json") or "{}"
        if isinstance(meta, str):
            try:
                meta = json.loads(meta)
            except json.JSONDecodeError:
                meta = {}
        return cls(
            id=row.get("id", ""),
            type=meta.get("type", "task"),
            title=row.get("title") or meta.get("title", ""),
            prompt=row.get("prompt", ""),
            cascade_id=row.get("cascade_id", ""),
            agent_id=row.get("agent_id", ""),
            time=meta.get("time", "09:00"),
            date=meta.get("date", ""),
            repeat=meta.get("repeat", "daily"),
            schedule_kind=meta.get("schedule_kind", "simple"),
            cron_expr=row.get("cron_expr") or "",
            timezone=meta.get("timezone", ""),
            interval_s=float(meta.get("interval_s") or 0),
            run_at=float(meta.get("run_at") or 0),
            enabled=bool(row.get("enabled", 1)),
            cancel_on_wakeup=bool(row.get("cancel_on_wakeup", 0)),
            max_iterations=row.get("max_iterations"),
            iterations=int(row.get("iterations") or 0),
            next_run=float(row.get("next_run") or 0),
            created_at=float(row.get("created_at") or 0),
            source=meta.get("source", "manual"),
            category=meta.get("category", ""),
            metadata={
                k: v
                for k, v in meta.items()
                if k
                not in {
                    "schedule_kind",
                    "time",
                    "date",
                    "repeat",
                    "timezone",
                    "interval_s",
                    "run_at",
                    "source",
                    "category",
                    "type",
                    "title",
                }
            },
        )

    def evaluate_tick(self, now: float) -> ScheduleTickAction:
        """Decide whether to fire, delete, and/or reschedule a due schedule row."""
        if not self.enabled:
            return ScheduleTickAction(False, False, now + 60.0, None)

        if self.max_iterations is not None and self.iterations >= self.max_iterations:
            return ScheduleTickAction(False, True, None, None)

        if self.cron_expr:
            should_run = is_cron_match_at(now, self.cron_expr)
            new_iterations = self.iterations + (1 if should_run else 0)
            return ScheduleTickAction(
                should_run,
                False,
                (int(now) // 60 + 1) * 60 + 1,
                new_iterations,
            )

        if self.schedule_kind == "every" and self.interval_s > 0:
            return ScheduleTickAction(
                True,
                False,
                now + self.interval_s,
                self.iterations + 1,
            )

        if self.schedule_kind == "simple":
            if self.repeat == "once" or bool(self.date):
                return ScheduleTickAction(True, True, None, None)
            else:
                next_r = compute_next_run_at(self, now)
                return ScheduleTickAction(True, False, next_r, self.iterations + 1)

        # One-shot timer (agent DurationSeconds or UI "at" kind)
        return ScheduleTickAction(True, True, None, None)


def _resolve_tz(tz_str: str) -> datetime.tzinfo:
    if not tz_str:
        return datetime.datetime.now().astimezone().tzinfo  # type: ignore[return-value]
    try:
        import zoneinfo

        return zoneinfo.ZoneInfo(tz_str)
    except (KeyError, OSError):
        return datetime.datetime.now().astimezone().tzinfo  # type: ignore[return-value]


def compute_next_run_at(schedule: UserSchedule, now: float | None = None) -> float | None:
    """Return the next epoch timestamp when this schedule should be considered due."""
    now = now if now is not None else time.time()
    kind = schedule.schedule_kind or "simple"

    if not schedule.enabled:
        return None

    if kind == "cron" and schedule.cron_expr:
        # Align to next minute boundary; firing uses is_cron_match_at in the loop.
        return (int(now) // 60 + 1) * 60 + 1

    if kind == "at":
        return schedule.run_at if schedule.run_at > now else None

    if kind == "every" and schedule.interval_s > 0:
        anchor = schedule.created_at or now
        if now < anchor:
            return anchor
        elapsed = now - anchor
        steps = int(elapsed / schedule.interval_s) + 1
        return anchor + steps * schedule.interval_s

    if kind == "simple":
        return _next_simple(schedule, now)

    return None


def _next_simple(schedule: UserSchedule, now: float) -> float | None:
    time_str = schedule.time
    if not time_str or ":" not in time_str:
        return None
    try:
        hour, minute = int(time_str.split(":")[0]), int(time_str.split(":")[1])
    except (ValueError, IndexError):
        return None

    tz = _resolve_tz(schedule.timezone)
    dt_now = datetime.datetime.fromtimestamp(now, tz=tz)

    if schedule.date:
        try:
            parts = schedule.date.split("-")
            year, month, day = int(parts[0]), int(parts[1]), int(parts[2])
            target = datetime.datetime(year, month, day, hour, minute, 0, 0, tzinfo=tz)
            ts = target.timestamp()
            return ts if ts > now else None
        except (ValueError, IndexError):
            return None

    repeat = schedule.repeat or "daily"
    candidate = dt_now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate.timestamp() <= now:
        candidate += datetime.timedelta(days=1)

    if repeat == "once":
        return candidate.timestamp()

    if repeat == "daily":
        return candidate.timestamp()

    if repeat == "weekdays":
        while candidate.weekday() >= 5:
            candidate += datetime.timedelta(days=1)
        return candidate.timestamp()

    if repeat == "weekly":
        target_weekday = (
            datetime.datetime.fromtimestamp(schedule.created_at, tz=tz).weekday()
            if schedule.created_at
            else dt_now.weekday()
        )
        while candidate.weekday() != target_weekday:
            candidate += datetime.timedelta(days=1)
        return candidate.timestamp()

    return candidate.timestamp()


def schedule_from_request(body: dict[str, Any], *, schedule_id: str | None = None) -> UserSchedule:
    """Build a UserSchedule from a WebUI / REST JSON body."""
    now = time.time()
    kind = str(body.get("schedule_kind", body.get("scheduleKind", "simple")) or "simple")
    schedule = UserSchedule(
        id=schedule_id or uuid.uuid4().hex[:12],
        type=body.get("type", "task"),
        title=(body.get("title") or "").strip(),
        prompt=(body.get("prompt") or "").strip(),
        cascade_id=str(body.get("cascade_id", body.get("cascadeId", "")) or ""),
        agent_id=str(body.get("agent_id", body.get("agentId", "")) or ""),
        time=body.get("time", "09:00"),
        date=body.get("date", ""),
        repeat=body.get("repeat", "daily"),
        schedule_kind=kind,
        cron_expr=str(body.get("cron_expr", body.get("cronExpr", "")) or ""),
        timezone=body.get("timezone", ""),
        interval_s=float(body.get("interval_s", body.get("intervalS", 0)) or 0),
        run_at=float(body.get("run_at", body.get("runAt", 0)) or 0),
        enabled=bool(body.get("enabled", True)),
        created_at=float(body.get("created_at", body.get("createdAt", now)) or now),
        iterations=int(body.get("iterations", 0) or 0),
        next_run=float(body.get("next_run", body.get("nextRun", 0.0)) or 0.0),
        max_iterations=int(body["max_iterations"]) if body.get("max_iterations") is not None else None,
        cancel_on_wakeup=bool(body.get("cancel_on_wakeup", body.get("cancelOnWakeup", False))),
        source=str(body.get("source", "manual") or "manual"),
        category=str(body.get("category", "") or ""),
        metadata=body.get("metadata") if isinstance(body.get("metadata"), dict) else {},
    )
    if kind == "every" and schedule.interval_s > 0 and not schedule.cron_expr:
        pass
    elif kind == "cron" and schedule.cron_expr:
        from cortex.core.cron import validate_cron_expr
        err = validate_cron_expr(schedule.cron_expr)
        if err:
            raise ValueError(f"Invalid cron expression: {err}")
    
    next_r = compute_next_run_at(schedule, now)
    if next_r is None and schedule.enabled:
        raise ValueError("Invalid schedule parameters, cannot compute next run")
    schedule.next_run = next_r if next_r is not None else schedule.next_run
    return schedule
