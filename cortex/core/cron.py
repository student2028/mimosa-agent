"""Minimal 5-field cron matching for the background scheduler loop."""

from __future__ import annotations

from datetime import datetime


def match_cron_part(value: int, part: str) -> bool:
    if part == "*":
        return True
    
    if "/" in part:
        try:
            base, step = part.split("/", 1)
            step_val = int(step)
            if step_val <= 0:
                return False
            
            if base == "*":
                return value % step_val == 0
            elif "-" in base:
                start, end = base.split("-", 1)
                if int(start) <= value <= int(end):
                    return (value - int(start)) % step_val == 0
            else:
                start = int(base)
                if value >= start:
                    return (value - start) % step_val == 0
        except ValueError:
            pass
        return False

    if part.isdigit():
        return int(part) == value

    if "-" in part:
        try:
            start, end = part.split("-", 1)
            return int(start) <= value <= int(end)
        except ValueError:
            pass

    return False


def match_cron_field(value: int, expr: str) -> bool:
    return any(match_cron_part(value, part) for part in expr.split(","))


def is_cron_match(dt: datetime, cron_expr: str) -> bool:
    parts = cron_expr.strip().split()
    if len(parts) != 5:
        return False
    # datetime.weekday(): Mon=0 … Sun=6; cron weekday: Sun=0 … Sat=6
    cron_wd = (dt.weekday() + 1) % 7
    return (
        match_cron_field(dt.minute, parts[0])
        and match_cron_field(dt.hour, parts[1])
        and match_cron_field(dt.day, parts[2])
        and match_cron_field(dt.month, parts[3])
        and match_cron_field(cron_wd, parts[4])
    )


def is_cron_match_at(ts: float, cron_expr: str) -> bool:
    return is_cron_match(datetime.fromtimestamp(ts), cron_expr)


def validate_cron_part(part: str, min_val: int, max_val: int, name: str) -> str | None:
    if part == "*":
        return None
        
    if "/" in part:
        try:
            base, step = part.split("/", 1)
            step_val = int(step)
            if step_val <= 0:
                return f"{name} step must be > 0"
        except ValueError:
            return f"Invalid step syntax in {name} field: '{part}'"
        
        if base == "*":
            return None
        elif "-" in base:
            try:
                start, end = base.split("-", 1)
                start_val, end_val = int(start), int(end)
                if not (min_val <= start_val <= max_val) or not (min_val <= end_val <= max_val):
                    return f"{name} range '{base}' is out of bounds ({min_val}-{max_val})."
                if start_val > end_val:
                    return f"{name} range start '{start_val}' is greater than end '{end_val}'."
            except ValueError:
                return f"Invalid integer syntax in {name} field: '{base}'"
        else:
            try:
                base_val = int(base)
                if not (min_val <= base_val <= max_val):
                    return f"{name} value '{base_val}' is out of bounds ({min_val}-{max_val})."
            except ValueError:
                return f"Invalid integer syntax in {name} field: '{base}'"
        return None

    if "-" in part:
        try:
            start, end = part.split("-", 1)
            start_val, end_val = int(start), int(end)
            if not (min_val <= start_val <= max_val) or not (min_val <= end_val <= max_val):
                return f"{name} range '{part}' is out of bounds ({min_val}-{max_val})."
            if start_val > end_val:
                return f"{name} range start '{start_val}' is greater than end '{end_val}'."
        except ValueError:
            return f"Invalid integer syntax in {name} field: '{part}'"
        return None

    if part.isdigit():
        val = int(part)
        if not (min_val <= val <= max_val):
            return f"{name} value '{val}' is out of bounds ({min_val}-{max_val})."
        return None

    return f"Invalid syntax in {name} field: '{part}'"


def validate_cron_expr(expr: str) -> str | None:
    parts = expr.strip().split()
    if len(parts) != 5:
        return "CronExpression must have exactly 5 fields separated by spaces."
    
    bounds = [
        ("Minute", 0, 59),
        ("Hour", 0, 23),
        ("Day of month", 1, 31),
        ("Month", 1, 12),
        ("Day of week", 0, 6)
    ]
    
    for i, field_expr in enumerate(parts):
        name, min_val, max_val = bounds[i]
        for part in field_expr.split(","):
            err = validate_cron_part(part, min_val, max_val, name)
            if err:
                return err
    return None
