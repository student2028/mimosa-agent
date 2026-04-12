"""
Passive Core Memory extraction — end-of-session distillation.

Uses a small utility LLM pass over the conversation log to append durable
project or user facts to Core Memory when something reusable was learned.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from cortex.llm.message import ChatMessage, Role
from cortex.memory.manager import MemoryManager
from cortex.memory.types import MemorySource, MemoryTrigger
from cortex.tools.base import StepType

logger = logging.getLogger(__name__)

# Cap transcript size for the extractor call (characters)
_MAX_LOG_CHARS = 80_000
_MIN_LOG_CHARS = 40

_EXTRACTOR_SYSTEM = """You are reviewing a system log of an AI-assisted programming session.
The transcript may include user messages, assistant replies, tool calls, and tool results.

Task: As a neutral observer, decide whether this session produced NEW durable knowledge about either:
- the user (preferred language, response format, communication style, workflow preferences), or
- the project/workspace (team rules, repo conventions, tooling defaults, pitfalls to avoid next time).

Output rules:
- If there is nothing broadly reusable (one-off chit-chat, pure trivia, or no durable lesson), reply with exactly: NONE
- Otherwise reply with ONE or TWO extremely terse factual sentences in English or the same language as the log. No preamble, no bullets, no quotes.
- Do not repeat information that is only about a single transient error with no lesson."""

_CORE_BLOCK_LABEL = "project"
_HUMAN_BLOCK_LABEL = "human"

_USER_SUBJECT_MARKERS = (
    "user prefers",
    "user likes",
    "user wants",
    "the user prefers",
    "the user likes",
    "the user wants",
    "用户偏好",
    "用户喜欢",
    "用户希望",
    "该用户偏好",
)

_USER_IMPERATIVE_PATTERNS = (
    r"^(?:please\s+)?(?:use|return|respond|answer|write|keep|be)\b",
    r"\balways\s+(?:answer|respond|write)\b",
    r"\b(?:answer|respond|write)\s+(?:with|in)\b",
    r"\b(?:be|keep)\s+(?:it\s+)?(?:concise|brief|short)\b",
    r"\buse\s+(?:chinese|english)\b",
    r"请(?:用|始终|一直)",
    r"^(?:先)?用(?:中文|英文)(?:回复|回答|说明)?(?:[。.!?]|$)",
    r"^(?:这次|今天先|暂时)(?:请|先)?用(?:中文|英文)(?:回复|回答|说明)?(?:[。.!?]|$)",
)

_USER_DECLARATIVE_PATTERNS = (
    r"\bpreferred\s+(?:language|reply language|response(?:\s+format)?|tone|style|verbosity)\b",
    r"\b(?:preferred\s+)?(?:language|reply language)\s+is\b",
    r"^format\s+is\b",
    r"^the\s+format\s+is\b",
    r"^style\s+is\s+(?:concise|brief|short|detailed|formal|casual|friendly)\b",
    r"^verbosity\s+is\b",
    r"\bresponse(?:\s+format)?\s+is\b",
    r"\bresponse\s+style\s+is\b",
    r"\bpreferred\s+format\s+is\b",
    r"\bpreferred\s+(?:tone|style|verbosity)\s+is\b",
)

_PROJECT_CONTEXT_PATTERNS = (
    r"^(?:the\s+)?(?:project|repo(?:sitory)?|workspace|codebase|team)\b",
    r"\bthis\s+(?:repo(?:sitory)?|project|workspace|codebase)\b",
    r"\b(?:in|for)\s+this\s+(?:repo(?:sitory)?|project|workspace|codebase)\b",
    r"\b(?:project|repo(?:sitory)?|workspace|codebase|team)\s+"
    r"(?:tooling|workflow|setup|rules?|conventions?|tasks?|files?|scripts?|dependencies)\b",
    r"\b(?:for|in)\s+(?:project|repo(?:sitory)?|workspace|codebase|team)\s+"
    r"(?:tooling|workflow|setup|rules?|conventions?|tasks?|files?|scripts?|dependencies)\b",
    r"^(?:the\s+)?output\s+format\s+is\b",
    r"\bcode\s+style\b",
    r"^(?:团队|项目|仓库)\b",
    r"\b(?:这个|当前)(?:项目|仓库|工作区)\b",
)

_SHORT_LOG_PREFERENCE_MARKERS = (
    "prefer",
    "preference",
    "always answer",
    "always respond",
    "answer in",
    "respond in",
    "please use",
    "please be",
    "keep it",
    "concise",
    "brief",
    "请用",
    "先用中文",
    "先用英文",
    "暂时用中文",
    "暂时用英文",
    "这次先用中文",
    "这次先用英文",
    "今天先用中文",
    "今天先用英文",
    "中文",
    "英文",
)

_QUESTION_OBSERVATION_RULES: tuple[dict[str, Any], ...] = (
    {
        "content": (
            "User repeatedly asks whether memory is actually recalled at the right moment, "
            "not just stored."
        ),
        "tags": ["question_pattern", "memory", "recall"],
        "markers": (
            "关键不是总结",
            "能不能调用起来",
            "必要的时候",
            "不是每次都放进去",
            "自动调用",
            "召回",
            "想起来",
            "not just stored",
            "actually recalled",
            "recalled at the right moment",
            "not just summarized",
            "surface relevant memories",
            "runtime recall",
        ),
        "patterns": (
            r"\b(?:memory|retrieval|recall)\b.*\b(?:store|stored|summary|summarized)\b",
            r"\b(?:call|bring|surface)\b.*\b(?:memory|memories)\b",
        ),
    },
    {
        "content": (
            "User asks for real-world validation instead of relying on synthetic "
            "test-only confidence."
        ),
        "tags": ["user_goal", "testing", "validation", "real"],
        "markers": (
            "真实测试",
            "实际测试",
            "不要停留在 pytest",
            "pytest没用",
            "写那些pytest没用",
            "不是只看 pytest",
            "real-world validation",
            "real world validation",
            "actual testing",
            "not just pytest",
            "test-only confidence",
        ),
        "patterns": (
            r"\b(?:real(?:-world)?|actual)\b.*\b(?:test|testing|validation)\b",
            r"\bpytest\b.*\b(?:not enough|isn't enough|is not enough|useless)\b",
        ),
    },
    {
        "content": (
            "User is focused on whether long-term memory makes the product feel better "
            "with continued use."
        ),
        "tags": ["user_goal", "memory", "experience", "usability"],
        "markers": (
            "用户体验",
            "长期记忆",
            "越用越好用",
            "用户感知",
            "好用",
            "长期使用",
            "user experience",
            "end-user experience",
            "better with continued use",
            "feel better with continued use",
            "long-term memory",
        ),
        "patterns": (
            r"\b(?:user|end-user)\s+experience\b",
            r"\blong-term\s+memory\b",
            r"\bbetter\s+with\s+continued\s+use\b",
        ),
    },
    {
        "content": (
            "User often asks for reasons and root-cause explanations before settling on a fix."
        ),
        "tags": ["question_pattern", "reason", "cause", "diagnosis"],
        "markers": (
            "为什么",
            "原因",
            "失败原因",
            "先告诉我原因",
            "why",
            "root cause",
            "reason first",
        ),
        "patterns": (
            r"\b(?:why|reason|root cause)\b",
            r"\b(?:explain|tell me)\b.*\b(?:why|reason|root cause)\b",
        ),
    },
    {
        "content": (
            "User wants memory to retain repeated question themes and the intent behind them."
        ),
        "tags": ["user_goal", "memory", "questions", "intent"],
        "markers": (
            "问了哪些问题",
            "为什么要问这些问题",
            "问题背后的意图",
            "记录我问了哪些问题",
            "intent behind",
            "why ask these questions",
            "what questions i asked",
        ),
        "patterns": (
            r"\bintent\s+behind\b",
            r"\bwhat\s+questions\s+i\s+asked\b",
        ),
    },
)


def _matches_any_pattern(text: str, patterns: tuple[str, ...]) -> bool:
    return any(re.search(pattern, text, flags=re.MULTILINE) for pattern in patterns)


def _strip_log_role_markers(text: str) -> str:
    return re.sub(r"\[[a-z_]+\]\s*", "", text, flags=re.IGNORECASE)


def _normalize_classifier_text(text: str, *, strip_role_markers: bool = False) -> str:
    normalized = text.strip().lower()
    if strip_role_markers and normalized:
        normalized = _strip_log_role_markers(normalized)
    return normalized


def _contains_any_marker(text: str, markers: tuple[str, ...]) -> bool:
    return any(marker in text for marker in markers)


def _looks_like_user_subject_text(text: str) -> bool:
    return _contains_any_marker(text, _USER_SUBJECT_MARKERS)


def _looks_like_user_declarative_text(text: str) -> bool:
    return _matches_any_pattern(text, _USER_DECLARATIVE_PATTERNS)


def _looks_like_user_imperative_text(text: str) -> bool:
    return _matches_any_pattern(text, _USER_IMPERATIVE_PATTERNS)


def _flatten_message_text(msg: ChatMessage) -> str:
    c = msg.content
    if c is None:
        return ""
    if isinstance(c, str):
        return c
    if isinstance(c, list):
        parts: list[str] = []
        for p in c:
            if isinstance(p, dict) and p.get("type") == "text":
                parts.append(p.get("text") or "")
            elif isinstance(p, str):
                parts.append(p)
        return " ".join(parts)
    return str(c)


def format_messages_for_extraction(
    messages: list[ChatMessage],
    *,
    max_chars: int = _MAX_LOG_CHARS,
    tool_result_cap: int = 4000,
) -> str:
    """Turn chat messages into a plain-text log for the extractor model."""
    lines: list[str] = []
    for msg in messages:
        role = msg.role.value.upper()
        if msg.role == Role.ASSISTANT and msg.tool_calls:
            names = ", ".join(tc.function.name for tc in msg.tool_calls)
            lines.append(f"[{role}] (tools: {names})")
        text = _flatten_message_text(msg)
        if text:
            if len(text) > tool_result_cap:
                text = text[:tool_result_cap] + "…[truncated]"
            lines.append(f"[{role}] {text}")

    out = "\n".join(lines)
    if len(out) > max_chars:
        out = "…[earlier log truncated]…\n\n" + out[-max_chars:]
    return out


def _strip_fences(text: str) -> str:
    t = text.strip()
    if "```" in t:
        if "```json" in t:
            t = t.split("```json", 1)[-1].rsplit("```", 1)[0].strip()
        else:
            t = t.split("```", 1)[-1].rsplit("```", 1)[0].strip()
    return t.strip()


def _is_none_response(text: str) -> bool:
    first = text.strip().splitlines()[0].strip() if text.strip() else ""
    if not first:
        return True
    if re.match(r"^NONE\.?$", first, re.IGNORECASE):
        return True
    if re.match(r"^N/?A\.?$", first, re.IGNORECASE):
        return True
    return False


def _looks_like_user_preference_text(text: str) -> bool:
    normalized = _normalize_classifier_text(text)
    if not normalized:
        return False
    if _looks_like_user_subject_text(normalized):
        return True
    if _looks_like_project_preference_text(normalized):
        return False
    if _looks_like_user_declarative_text(normalized):
        return True
    return _looks_like_user_imperative_text(normalized)


def _looks_like_project_preference_text(text: str) -> bool:
    normalized = _normalize_classifier_text(text)
    if not normalized:
        return False
    return _matches_any_pattern(normalized, _PROJECT_CONTEXT_PATTERNS)


def _preference_signal_in_log(text: str) -> bool:
    normalized = _normalize_classifier_text(text, strip_role_markers=True)
    if not normalized:
        return False
    if _contains_any_marker(normalized, _SHORT_LOG_PREFERENCE_MARKERS):
        return True
    if _looks_like_user_subject_text(normalized):
        return True
    if _looks_like_user_declarative_text(normalized):
        return True
    if _looks_like_project_preference_text(normalized):
        return True
    return _looks_like_user_imperative_text(normalized)


def _target_core_block(fact: str) -> str:
    if _looks_like_user_preference_text(fact):
        return _HUMAN_BLOCK_LABEL
    if _looks_like_project_preference_text(fact):
        return _CORE_BLOCK_LABEL
    return _CORE_BLOCK_LABEL


def _latest_user_message_text(messages: list[ChatMessage]) -> str:
    for msg in reversed(messages):
        if msg.role != Role.USER:
            continue
        text = _flatten_message_text(msg).strip()
        if text:
            return text
    return ""


_SESSION_SCOPED_MARKERS = (
    "this conversation",
    "this session",
    "for now",
    "temporar",
    "this migration",
    "only for this",
    "just for this",
    "这次",
    "暂时",
    "今天先",
)

_FUTURE_PREFERENCE_MARKERS = (
    "以后",
    "之后",
    "今后",
    "后面",
)

_BEHAVIOR_INSPECTION_STEP_TYPES = {
    StepType.VIEW_FILE,
    StepType.VIEW_FILE_OUTLINE,
    StepType.VIEW_CONTENT_CHUNK,
    StepType.LIST_DIRECTORY,
    StepType.FIND,
    StepType.GREP_SEARCH,
    StepType.FIND_CODE_CONTEXT,
    StepType.FIND_ALL_REFERENCES,
    StepType.RELATED_FILES,
}

_BEHAVIOR_SEARCH_STEP_TYPES = {
    StepType.GREP_SEARCH,
    StepType.FIND_CODE_CONTEXT,
    StepType.FIND_ALL_REFERENCES,
    StepType.RELATED_FILES,
    StepType.FIND,
}

_BEHAVIOR_EDIT_STEP_TYPES = {
    StepType.WRITE_TO_FILE,
    StepType.CODE_ACTION,
    StepType.EDIT_NOTEBOOK,
}

_BEHAVIOR_VERIFICATION_STEP_TYPES = {
    StepType.DO_TESTING,
    StepType.COMPILE,
    StepType.LINT_DIFF,
}

_VERIFICATION_COMMAND_MARKERS = (
    "pytest",
    "unittest",
    "nose",
    "tox",
    "mypy",
    "ruff",
    "cargo test",
    "go test",
    "npm test",
    "pnpm test",
    "yarn test",
    "bun test",
    "vitest",
    "jest",
    "mocha",
    "gradle test",
    "mvn test",
)


def _is_session_scoped_preference(text: str) -> bool:
    normalized = _normalize_classifier_text(text)
    return any(marker in normalized for marker in _SESSION_SCOPED_MARKERS)


def _is_future_preference(text: str) -> bool:
    normalized = _normalize_classifier_text(text)
    return any(marker in normalized for marker in _FUTURE_PREFERENCE_MARKERS)


def _strip_leading_session_scope_clause(text: str) -> str:
    stripped = text.strip()
    if not stripped:
        return stripped
    patterns = (
        r"^\s*for\s+this\s+(?:conversation|session|migration)\s+only\s*,?\s*",
        r"^\s*just\s+for\s+this\s+(?:conversation|session|migration)\s*,?\s*",
        r"^\s*only\s+for\s+this\s+(?:conversation|session|migration)\s*,?\s*",
        r"^\s*temporarily\s*,?\s*",
        r"^\s*这次(?:先|请)?\s*",
        r"^\s*暂时\s*",
        r"^\s*今天先\s*",
    )
    for pattern in patterns:
        updated = re.sub(pattern, "", stripped, flags=re.IGNORECASE)
        if updated != stripped:
            return updated.strip()
    return stripped


def _extract_preference_context(text: str) -> str | None:
    cleaned_text = _strip_leading_session_scope_clause(text)
    primary_clause = re.split(
        r"[.!?\n]+",
        cleaned_text,
        maxsplit=1,
    )[0]
    normalized = _normalize_classifier_text(primary_clause)
    if not normalized:
        return None
    match = re.match(
        r"^(?:for|when|during)\s+(.+?)(?:,|\s+(?:please\s+)?(?:use|return|respond|answer|write|keep|be)\b)",
        normalized,
    )
    if not match:
        match = re.search(
            r"\b(?:use|return|respond|answer|write|keep|be)\b.*?\bfor\s+(.+)$",
            normalized,
        )
    if not match:
        match = re.match(
            r"^(?:以后|之后|今后|后面)\s+(.+?)\s+(?:都|请|就|也|再)?(?:用|返回|输出|写成)\s+",
            normalized,
        )
    if not match:
        return None
    context = match.group(1)
    context = re.sub(r"\b(?:the|a|an|this|that|future|all|any|just|only)\b", " ", context)
    context = re.sub(r"^(?:都|请|就|也|再)\s+", "", context)
    context = re.sub(r"\s+", " ", context).strip(" .,!?:;")
    if not context or context.startswith("this "):
        return None
    if _is_session_scoped_preference(context):
        return None
    return context


def _build_preference_sentence(base: str, context: str | None) -> str:
    if not context:
        return base
    return f"{base} for {context}"


def _immediate_preference_facts(text: str) -> list[tuple[str, list[str]]]:
    stripped_text = _strip_leading_session_scope_clause(text)
    normalized = _normalize_classifier_text(stripped_text)
    if not normalized:
        return []

    context = _extract_preference_context(stripped_text)
    signals_present = any(
        token in normalized
        for token in (
            "chinese", "english", "中文", "英文", "markdown", "json", "yaml",
            "bullet", "concise", "brief", "short", "简洁", "detailed", "verbose", "详细",
        )
    )
    if not signals_present:
        return []
    if not (_looks_like_user_preference_text(normalized) or context or _is_future_preference(normalized)):
        return []

    facts: list[tuple[str, list[str]]] = []
    seen: set[str] = set()

    def _add(content: str, tags: list[str]) -> None:
        if content in seen:
            return
        seen.add(content)
        facts.append((content, tags))

    if "chinese" in normalized or "中文" in normalized:
        _add(_build_preference_sentence("User prefers Chinese responses", context), ["preference", "language"])
    if "english" in normalized or "英文" in normalized:
        _add(_build_preference_sentence("User prefers English responses", context), ["preference", "language"])
    if "markdown" in normalized:
        _add(_build_preference_sentence("User prefers Markdown-formatted answers", context), ["preference", "format"])
    if "json" in normalized:
        _add(_build_preference_sentence("User prefers JSON output", context), ["preference", "format"])
    if "yaml" in normalized:
        _add(_build_preference_sentence("User prefers YAML output", context), ["preference", "format"])
    if "bullet" in normalized:
        _add(_build_preference_sentence("User prefers bullet-point answers", context), ["preference", "format"])
    if any(token in normalized for token in ("concise", "brief", "short", "简洁")):
        _add(_build_preference_sentence("User prefers concise responses", context), ["preference", "workstyle"])
    if any(token in normalized for token in ("detailed", "verbose", "详细")):
        _add(_build_preference_sentence("User prefers detailed responses", context), ["preference", "workstyle"])

    return facts


def store_immediate_user_preference(
    messages: list[ChatMessage],
    memory_manager: MemoryManager,
    *,
    conversation_id: str | None = None,
) -> bool:
    """Persist obvious short user preferences synchronously for immediate reuse."""
    if not messages:
        return False

    latest_user = _latest_user_message_text(messages)
    facts = _immediate_preference_facts(latest_user)
    if not facts:
        return False
    scoped_conversation_id = conversation_id if _is_session_scoped_preference(latest_user) else None

    if memory_manager.conn:
        for content, tags in facts:
            memory_manager.create_memory(
                content=content,
                source=MemorySource.CASCADE,
                trigger=MemoryTrigger.ALWAYS_ON,
                tags=tags,
                conversation_id=scoped_conversation_id,
            )
        return True

    if scoped_conversation_id:
        return False

    core = memory_manager.core_memory
    if core is None:
        return False
    human_block = core.get_block(_HUMAN_BLOCK_LABEL) or ""
    for content, _ in facts:
        if content in human_block:
            continue
        core.append(_HUMAN_BLOCK_LABEL, content)
        human_block = core.get_block(_HUMAN_BLOCK_LABEL) or ""
    return True


def _step_tool_name(step: Any) -> str:
    if step.tool_call:
        return step.tool_call.function.name
    return step.step_type.value


def _step_arguments(step: Any) -> dict[str, Any]:
    if step.arguments:
        return step.arguments
    if step.tool_call:
        try:
            return step.tool_call.function.parsed_arguments()
        except (TypeError, ValueError):
            return {}
    return {}


def _is_inspection_step(step: Any) -> bool:
    return step.step_type in _BEHAVIOR_INSPECTION_STEP_TYPES


def _is_search_step(step: Any) -> bool:
    return step.step_type in _BEHAVIOR_SEARCH_STEP_TYPES


def _is_edit_step(step: Any) -> bool:
    return step.step_type in _BEHAVIOR_EDIT_STEP_TYPES


def _is_verification_step(step: Any) -> bool:
    if step.step_type in _BEHAVIOR_VERIFICATION_STEP_TYPES:
        return True
    if step.step_type != StepType.RUN_COMMAND:
        return False
    command = str(_step_arguments(step).get("CommandLine", "")).lower()
    return any(marker in command for marker in _VERIFICATION_COMMAND_MARKERS)


def _is_terminal_verification_step(step: Any) -> bool:
    if step.step_type != StepType.RUN_COMMAND:
        return False
    command = str(_step_arguments(step).get("CommandLine", "")).lower()
    return any(marker in command for marker in _VERIFICATION_COMMAND_MARKERS)


def _trajectory_user_inputs(trajectory: Any) -> list[str]:
    if not trajectory or not getattr(trajectory, "steps", None):
        return []
    user_inputs: list[str] = []
    for step in trajectory.steps:
        if step.step_type != StepType.USER_INPUT:
            continue
        text = str(getattr(step, "output", "") or "").strip()
        if text:
            user_inputs.append(text)
    return user_inputs


def _matches_question_observation_rule(combined_text: str, rule: dict[str, Any]) -> bool:
    markers = tuple(marker.lower() for marker in rule.get("markers", ()))
    if markers and any(marker in combined_text for marker in markers):
        return True
    patterns = tuple(rule.get("patterns", ()))
    if patterns and _matches_any_pattern(combined_text, patterns):
        return True
    return False


def _derive_question_observations_from_inputs(user_inputs: list[str]) -> list[tuple[str, list[str]]]:
    if not user_inputs:
        return []

    combined = "\n".join(user_inputs).lower()
    observations: list[tuple[str, list[str]]] = []
    seen: set[str] = set()

    for rule in _QUESTION_OBSERVATION_RULES:
        if not _matches_question_observation_rule(combined, rule):
            continue
        content = str(rule["content"])
        if content in seen:
            continue
        seen.add(content)
        observations.append((content, list(rule["tags"])))

    return observations


def derive_question_observations(trajectory: Any) -> list[tuple[str, list[str]]]:
    """
    Distill repeated question themes and motivations from user messages without
    storing raw prompts.
    """
    return _derive_question_observations_from_inputs(_trajectory_user_inputs(trajectory))


def derive_behavior_observations(trajectory: Any) -> list[tuple[str, list[str]]]:
    """
    Distill stable workflow habits from a trajectory without storing task specifics.
    """
    if not trajectory or not getattr(trajectory, "steps", None):
        return []

    tool_steps = [step for step in trajectory.steps if step.tool_call]
    if not tool_steps:
        return []

    observations: list[tuple[str, list[str]]] = []
    seen: set[str] = set()

    def _add(content: str, tags: list[str]) -> None:
        if content in seen:
            return
        seen.add(content)
        observations.append((content, tags))

    edit_indices = [idx for idx, step in enumerate(tool_steps) if _is_edit_step(step)]
    if edit_indices:
        first_edit = edit_indices[0]
        if any(_is_search_step(step) for step in tool_steps[:first_edit]):
            _add(
                "User often searches the codebase before making changes.",
                ["behavior", "workflow", "code_search"],
            )
        if any(_is_inspection_step(step) for step in tool_steps[:first_edit]):
            _add(
                "User usually inspects context before making changes.",
                ["behavior", "workflow", "inspection"],
            )

        last_edit = edit_indices[-1]
        if any(_is_verification_step(step) for step in tool_steps[last_edit + 1:]):
            _add(
                "User usually verifies work before finishing.",
                ["behavior", "workflow", "verification"],
            )
        if any(_is_terminal_verification_step(step) for step in tool_steps[last_edit + 1:]):
            _add(
                "User often verifies changes with terminal-based test commands.",
                ["behavior", "workflow", "terminal_verification"],
            )

    meaningful_steps = [
        step for step in tool_steps
        if _step_tool_name(step) != "finish"
    ]
    unique_tools = {_step_tool_name(step) for step in meaningful_steps}
    if len(meaningful_steps) >= 3 and len(unique_tools) >= 2:
        _add(
            "User often works through multi-step tool-assisted workflows.",
            ["behavior", "workflow", "multi_step"],
        )

    return observations


def store_behavior_observations(
    trajectory: Any,
    memory_manager: MemoryManager,
    *,
    promote_after: int = 2,
) -> list[Any]:
    """Persist repeated workflow habits as memory entries."""
    if memory_manager is None:
        return []

    stored: list[Any] = []
    for content, tags in derive_behavior_observations(trajectory):
        stored.append(
            memory_manager.record_behavior_observation(
                content,
                tags=tags,
                promote_after=promote_after,
            )
        )
    return stored


def store_question_observations(
    trajectory: Any,
    memory_manager: MemoryManager,
    *,
    promote_after: int = 2,
) -> list[Any]:
    """Persist repeated question themes and user motivations as memory entries."""
    if memory_manager is None:
        return []

    stored: list[Any] = []
    user_inputs = _trajectory_user_inputs(trajectory)
    latest_turn = user_inputs[-1:] if user_inputs else []
    for content, tags in _derive_question_observations_from_inputs(latest_turn):
        stored.append(
            memory_manager.record_question_observation(
                content,
                tags=tags,
                promote_after=promote_after,
            )
        )
    return stored


async def extract_session_memories(
    messages: list[ChatMessage],
    memory_manager: MemoryManager,
    *,
    llm_client: Any,
    model: str,
) -> None:
    """
    Ask the utility model whether the session log contains reusable facts; if so,
    append them to the appropriate Core Memory block.

    If the model answers NONE (or empty), does nothing.
    """
    core = memory_manager.core_memory
    if core is None:
        return
    if not messages:
        return

    log_text = format_messages_for_extraction(messages)
    if len(log_text.strip()) < _MIN_LOG_CHARS and not _preference_signal_in_log(log_text):
        return

    user_block = f"--- Session log ---\n{log_text}"

    try:
        result = await llm_client.request_chat_completion_async(
            messages=[
                ChatMessage.system(_EXTRACTOR_SYSTEM),
                ChatMessage.user(user_block),
            ],
            model=model,
            temperature=0.0,
            max_tokens=256,
            stream=False,
        )
    except Exception as e:
        logger.warning("Session memory extraction LLM call failed (non-fatal): %s", e)
        return

    raw = (result.message.content or "").strip()
    if not raw:
        return

    cleaned = _strip_fences(raw)
    if _is_none_response(cleaned):
        return

    fact = cleaned.splitlines()[0].strip()
    if len(fact) < 8:
        return
    if len(fact) > 600:
        fact = fact[:597] + "..."

    if MemoryManager._should_scope_profile_memory_to_conversation(
        fact,
        [],
        log_text,
    ):
        return

    try:
        memory_manager.core_memory.append(_target_core_block(fact), fact)
    except ValueError as e:
        logger.warning("Core memory append skipped: %s", e)
