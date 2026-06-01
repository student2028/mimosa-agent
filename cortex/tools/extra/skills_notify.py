"""Skill creation and user notification tools."""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any

import yaml

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 17. Create Skill
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
class CreateSkillTool(Tool):
    """Auto-create a reusable Agent Skill (SKILL.md with YAML frontmatter).

    Based on the open Agent Skills standard used by Claude Code, Copilot,
    Gemini CLI, etc.  Skills are stored in ~/.agents/skills/{name}/SKILL.md
    and auto-discovered by the engine on next prompt build.
    """

    def tool_name(self) -> str:
        return "create_skill"

    def tool_description(self) -> str:
        return (
            "Create a reusable Agent Skill from learned experience. "
            "Saves a SKILL.md file (YAML frontmatter + markdown instructions) to "
            "~/.agents/skills/{name}/. The skill will be auto-discovered and "
            "injected into the system prompt for future conversations. "
            "Use this after successfully completing a complex task to capture "
            "the approach as a repeatable skill."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Name": {
                    "type": "string",
                    "description": (
                        "Skill name (lowercase, hyphens ok, no spaces). "
                        "Used as the directory name. Example: 'deploy-railway'"
                    ),
                },
                "Description": {
                    "type": "string",
                    "description": (
                        "One-line description of what this skill does. "
                        "Written into YAML frontmatter. The agent uses this "
                        "to decide when to activate the skill."
                    ),
                },
                "Instructions": {
                    "type": "string",
                    "description": (
                        "Full markdown instructions for executing the skill. "
                        "Include step-by-step procedures, commands, gotchas, "
                        "and any context needed to replicate the task."
                    ),
                },
                "Scripts": {
                    "type": "object",
                    "description": (
                        "Optional helper scripts. Keys are filenames (e.g. 'run.sh'), "
                        "values are file contents. Saved to scripts/ subdirectory."
                    ),
                },
                "Overwrite": {
                    "type": "boolean",
                    "description": (
                        "If true, overwrite an existing skill with the same name. "
                        "Default: false (will error if skill already exists)."
                    ),
                },
            },
            "required": ["Name", "Description", "Instructions"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        from pathlib import Path

        name = arguments.get("Name", "").strip()
        description = arguments.get("Description", "").strip()
        instructions = arguments.get("Instructions", "").strip()
        scripts = arguments.get("Scripts") or {}

        # Validate name
        if not name:
            return StepResult.error_result("Name is required", StepType.CREATE_SKILL)
        # Sanitize: only allow alphanumeric, hyphens, underscores
        safe_name = re.sub(r"[^a-zA-Z0-9_-]", "-", name).strip("-").lower()
        if not safe_name:
            return StepResult.error_result(
                f"Invalid skill name: '{name}'", StepType.CREATE_SKILL
            )
        if ".." in safe_name or "/" in safe_name:
            return StepResult.error_result(
                "Name cannot contain path traversal characters",
                StepType.CREATE_SKILL,
            )

        if not description:
            return StepResult.error_result("Description is required", StepType.CREATE_SKILL)
        if not instructions:
            return StepResult.error_result("Instructions are required", StepType.CREATE_SKILL)

        # Build SKILL.md content with YAML frontmatter
        frontmatter = {
            "name": safe_name,
            "description": description,  # pyyaml handles escaping naturally
        }
        
        try:
            # Generate YAML block cleanly
            yaml_content = yaml.dump(frontmatter, allow_unicode=True, default_flow_style=False, sort_keys=False)
            skill_content = f"---\n{yaml_content}---\n\n{instructions}\n"
        except OSError as e:
            return StepResult.error_result(f"Failed to generate YAML frontmatter: {e}", StepType.CREATE_SKILL)

        # Write to ~/.agents/skills/{name}/
        from cortex.config.env import get_real_home
        skills_dir = get_real_home() / ".agents" / "skills" / safe_name
        skill_md = skills_dir / "SKILL.md"
        overwrite = arguments.get("Overwrite", False)

        if skill_md.exists() and not overwrite:
            return StepResult.error_result(
                f"Skill '{safe_name}' already exists at {skill_md}. "
                f"Set Overwrite=true to replace it.",
                StepType.CREATE_SKILL,
            )

        try:
            skills_dir.mkdir(parents=True, exist_ok=True)
            skill_md.write_text(skill_content, encoding="utf-8")

            # Write optional scripts
            scripts_written = []
            if scripts and isinstance(scripts, dict):
                scripts_dir = skills_dir / "scripts"
                scripts_dir.mkdir(exist_ok=True)
                for filename, content in scripts.items():
                    safe_filename = re.sub(r"[^a-zA-Z0-9._-]", "_", filename)
                    script_path = scripts_dir / safe_filename
                    script_path.write_text(str(content), encoding="utf-8")
                    # Make shell scripts executable
                    if safe_filename.endswith((".sh", ".bash")):
                        script_path.chmod(0o755)
                    scripts_written.append(safe_filename)

            parts = [
                f"✅ Skill '{safe_name}' created successfully!",
                f"   Path: {skill_md}",
                f"   Description: {description}",
            ]
            if scripts_written:
                parts.append(f"   Scripts: {', '.join(scripts_written)}")
            parts.append(
                "   The skill will be auto-discovered in the next conversation."
            )

            return StepResult(
                output="\n".join(parts),
                step_type=StepType.CREATE_SKILL,
                metadata={
                    "skill_name": safe_name,
                    "path": str(skill_md),
                    "scripts": scripts_written,
                },
            )
        except (OSError, json.JSONDecodeError, ValueError) as e:
            return StepResult.error_result(
                f"Failed to create skill: {e}", StepType.CREATE_SKILL
            )


# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
# 18. Notify User
# ━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
def _extract_notification_fields(arguments: dict[str, Any], step_type: StepType) -> tuple[str, str, str, list[str] | None] | StepResult:
    title = arguments.get("Title", "").strip()
    body = arguments.get("Body", "").strip()
    priority = arguments.get("Priority", "normal")
    channels = arguments.get("Channels")

    if not title:
        return StepResult.error_result("Title is required", step_type)
    if not body:
        return StepResult.error_result("Body is required", step_type)

    return title, body, priority, channels if channels else None


class NotifyUserTool(Tool):
    """Proactively notify the user across all configured channels."""

    def tool_name(self) -> str:
        return "notify_user"

    def tool_description(self) -> str:
        return (
            "Proactively send a notification to the user through all configured "
            "channels (desktop popup, webhook, Feishu). Use this when completing "
            "a long-running task, reporting an important result, or when the user "
            "should be alerted even if they're not watching the chat."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Title": {
                    "type": "string",
                    "description": "Notification title (short, attention-grabbing).",
                },
                "Body": {
                    "type": "string",
                    "description": "Notification body with details.",
                },
                "Priority": {
                    "type": "string",
                    "enum": ["low", "normal", "high"],
                    "description": "Priority level. Default: normal.",
                },
                "Channels": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": (
                        "Optional list of channels to use (e.g. ['desktop', 'feishu', 'wechat']). "
                        "If empty, sends to all enabled channels."
                    ),
                },
            },
            "required": ["Title", "Body"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        extracted = _extract_notification_fields(arguments, StepType.NOTIFY_USER)
        if isinstance(extracted, StepResult):
            return extracted
        title, body, priority, channels = extracted

        # Try to use the global notification manager from server context
        notify_mgr = context.metadata.get("notification_manager")
        if notify_mgr:
            notif = notify_mgr.notify(
                title=title,
                body=body,
                source="agent",
                priority=priority,
                channels=channels if channels else None,
            )
            return StepResult(
                output=f"✅ Notification sent: '{title}' (id={notif.id})",
                step_type=StepType.NOTIFY_USER,
                metadata={"notification_id": notif.id},
            )

        # Fallback: desktop-only notification via osascript
        try:
            from cortex.integrations.notify import _sanitize_applescript_string
            safe_title = _sanitize_applescript_string(title[:100])
            safe_body = _sanitize_applescript_string(body[:200])
            script = (
                f'display notification "{safe_body}" '
                f'with title "🤖 Cortex" subtitle "{safe_title}"'
            )
            subprocess.run(
                ["osascript", "-e", script],
                capture_output=True, timeout=5,
            )
            return StepResult(
                output=f"✅ Desktop notification sent: '{title}' (notification manager not available, fallback to osascript)",
                step_type=StepType.NOTIFY_USER,
            )
        except (OSError, json.JSONDecodeError, ValueError) as e:
            return StepResult.error_result(
                f"Notification failed: {e}", StepType.NOTIFY_USER
            )


class NotifyWeChatTool(Tool):
    """Explicitly send a proactive notification to the user's WeChat channel."""

    def tool_name(self) -> str:
        return "notify_wechat"

    def tool_description(self) -> str:
        return (
            "Explicitly send a proactive notification to the user's WeChat channel. "
            "Use this when the user should receive an important WeChat push even if "
            "they are not actively watching the current chat. This tool only targets WeChat."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Title": {
                    "type": "string",
                    "description": "Notification title shown in the WeChat push.",
                },
                "Body": {
                    "type": "string",
                    "description": "Notification body sent to WeChat.",
                },
                "Priority": {
                    "type": "string",
                    "enum": ["low", "normal", "high"],
                    "description": "Priority level. Default: normal.",
                },
            },
            "required": ["Title", "Body"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        extracted = _extract_notification_fields(arguments, StepType.NOTIFY_WECHAT)
        if isinstance(extracted, StepResult):
            return extracted
        title, body, priority, _ = extracted

        notify_mgr = context.metadata.get("notification_manager")
        if not notify_mgr:
            return StepResult.error_result(
                "Notification manager not available for WeChat delivery",
                StepType.NOTIFY_WECHAT,
            )

        notif = notify_mgr.notify(
            title=title,
            body=body,
            source="agent",
            priority=priority,
            channels=["wechat"],
        )
        return StepResult(
            output=f"✅ 微信通知已发送: '{title}' (id={notif.id})",
            step_type=StepType.NOTIFY_WECHAT,
            metadata={"notification_id": notif.id, "channels": ["wechat"]},
        )
