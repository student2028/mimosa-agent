"""
Agent scheduling tools.

Provides `schedule_cron` for creating timers and cron jobs, and `manage_schedule` for listing and killing them.
"""

import json
import time
import uuid
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.state.db import get_db
from cortex.schedules.schedule import UserSchedule, compute_next_run_at
from cortex.core.cron import validate_cron_expr


class ScheduleCronTool(Tool):
    """Tool for creating one-shot timers or recurring cron schedules."""

    def tool_name(self) -> str:
        return "schedule_cron"

    def tool_description(self) -> str:
        return (
            "Schedule a one-shot timer or a recurring cron job that sends notifications in the background.\n"
            "This tool returns immediately. The schedule runs in the background. "
            "When it triggers, you will receive a high-priority message with the Prompt."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "DurationSeconds": {
                    "type": "integer",
                    "description": "Number of seconds to wait (one-shot timer). Mutually exclusive with CronExpression."
                },
                "CronExpression": {
                    "type": "string",
                    "description": "Standard 5-field cron expression (supports *, */n, lists like '1,15', and ranges like '1-5'). Mutually exclusive with DurationSeconds."
                },
                "MaxIterations": {
                    "type": "integer",
                    "description": "Optional maximum number of times the cron schedule will fire."
                },
                "CancelOnWakeup": {
                    "type": "boolean",
                    "description": "If true, this timer will be silently cancelled if the agent receives any other notification/message before the timer fires (Watchdog mode)."
                },
                "Prompt": {
                    "type": "string",
                    "description": "The message content to send you when the schedule triggers."
                }
            },
            "required": ["Prompt"]
        }

    def validate_arguments(self, arguments: dict[str, Any]) -> str | None:
        has_duration = "DurationSeconds" in arguments
        has_cron = "CronExpression" in arguments
        
        if has_duration and has_cron:
            return "Specify exactly one of DurationSeconds or CronExpression."
        if not has_duration and not has_cron:
            return "Must specify either DurationSeconds or CronExpression."
        if not arguments.get("Prompt"):
            return "Prompt is required."
            
        if has_duration:
            duration = arguments.get("DurationSeconds")
            if duration is not None and float(duration) <= 0:
                return "DurationSeconds must be strictly greater than 0."
                
        if has_cron:
            cron = arguments.get("CronExpression")
            if cron:
                err = validate_cron_expr(str(cron))
                if err:
                    return err
                    
        max_iters = arguments.get("MaxIterations")
        if max_iters is not None and int(max_iters) <= 0:
            return "MaxIterations must be strictly greater than 0 if provided."
            
        return None

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        prompt = arguments["Prompt"]
        duration = arguments.get("DurationSeconds")
        cron_expr = arguments.get("CronExpression")
        max_iters = arguments.get("MaxIterations")
        cancel_on_wakeup = arguments.get("CancelOnWakeup", False)

        schedule_id = uuid.uuid4().hex[:12]
        now = time.time()
        
        # Calculate next run
        # Get cascade/agent IDs from context if available
        cascade_session = context.metadata.get("cascade_session")
        cascade_id = cascade_session.cascade_id if cascade_session else getattr(context.config, "session_id", "default")
        agent_id = cascade_session.agent_id if cascade_session else getattr(context.config, "agent_id", "default")
        
        schedule = UserSchedule(
            id=schedule_id,
            cascade_id=cascade_id,
            agent_id=agent_id,
            prompt=prompt,
            title=prompt[:80],
            cron_expr=cron_expr or "",
            schedule_kind="cron" if cron_expr else "timer",
            max_iterations=max_iters,
            created_at=now,
            cancel_on_wakeup=cancel_on_wakeup,
            enabled=True,
            interval_s=float(duration) if duration else 0.0,
            type="task"
        )
        
        if duration is not None:
            schedule.next_run = now + int(duration)
        else:
            schedule.next_run = compute_next_run_at(schedule, now) or (now + 60.0)

        db = get_db()
        db.add_schedule(schedule.to_db_row())

        msg = f"Scheduled task created. ID: {schedule_id}\n"
        if duration is not None:
            msg += f"Will trigger once in {duration} seconds."
        else:
            msg += f"Will trigger repeatedly with cron '{cron_expr}'."

        return StepResult(
            output=msg,
            step_type=StepType.SCHEDULE_CRON
        )


class ManageScheduleTool(Tool):
    """Tool for managing existing scheduled tasks."""

    def tool_name(self) -> str:
        return "manage_schedule"

    def tool_description(self) -> str:
        return "Manage background scheduled tasks (list or kill)."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Action": {
                    "type": "string",
                    "enum": ["list", "kill"],
                    "description": "Action to perform."
                },
                "TaskId": {
                    "type": "string",
                    "description": "ID of the scheduled task to kill (required for 'kill')."
                }
            },
            "required": ["Action"]
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        action = arguments["Action"]
        task_id = arguments.get("TaskId")
        db = get_db()

        if action == "list":
            schedules = db.list_schedules()
            if not schedules:
                return StepResult(output="No active scheduled tasks.", step_type=StepType.MANAGE_SCHEDULE)
            
            lines = ["Active Scheduled Tasks:"]
            for s in schedules:
                typ = "Cron" if s.get("cron_expr") else "Timer"
                expr = s.get("cron_expr") or "N/A"
                lines.append(f"- ID: {s['id']} | Type: {typ} | Expr: {expr} | Next Run: {s['next_run']}")
            return StepResult(output="\n".join(lines), step_type=StepType.MANAGE_SCHEDULE)
            
        elif action == "kill":
            if not task_id:
                return StepResult(output="Error: TaskId is required for kill action.", step_type=StepType.MANAGE_SCHEDULE, success=False)
            
            deleted = db.delete_schedule(task_id)
            if deleted:
                return StepResult(output=f"Task {task_id} successfully killed.", step_type=StepType.MANAGE_SCHEDULE)
            else:
                return StepResult(output=f"Task {task_id} not found.", step_type=StepType.MANAGE_SCHEDULE, success=False)
                
        return StepResult(output="Invalid action.", step_type=StepType.MANAGE_SCHEDULE, success=False)

TOOLS = [ScheduleCronTool(), ManageScheduleTool()]
