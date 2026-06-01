"""LLM-driven conversation summarization into durable memories."""

from __future__ import annotations

import json
import logging
from typing import Any

from cortex.llm.message import ChatMessage
from cortex.memory.entry import Memory
from cortex.memory.types import MemorySource

logger = logging.getLogger(__name__)

AUTO_SUMMARIZE_PROMPT = """You are a memory extraction system. Analyze the following conversation and decide if it contains any knowledge worth remembering for future conversations.

IMPORTANT RULES:
1. Only extract genuinely valuable knowledge: preferences, decisions, conventions, important user/project facts, durable bug notes.
2. If the conversation is trivial, return [].
3. Each memory must be a concise, self-contained statement.
4. Do NOT save raw dialogue. Distill it into reusable knowledge.
5. Return at most {max_items} memories.
6. Every memory MUST include 1-5 relevant tags.
7. Avoid duplicates or weak paraphrases of the same fact.

Examples of worth remembering:
- {{"content": "User prefers responses in Chinese", "tags": ["preference", "language"]}}
- {{"content": "Project uses Python 3.10 with type hints", "tags": ["python", "project-setup"]}}
- {{"content": "Avatar uploads above 5 MB crash the service", "tags": ["bug", "uploads", "avatar"]}}

Respond with a JSON array. Each element:
{{"content": "...", "tags": ["tag1", "tag2"]}}

If nothing is worth remembering, respond with: []

---
CONVERSATION:
{conversation}
---

Respond with ONLY the JSON array, no explanation:"""


def run_auto_summarize(
    manager: Any,
    conversation_text: str,
    llm_client: Any,
    model: str = "",
    conversation_id: str | None = None,
    *,
    min_length: int = 160,
    max_input_chars: int = 6000,
    max_items: int = 3,
) -> list[Memory]:
    """Extract and store memories from conversation text using LLM."""
    if len(conversation_text) < min_length:
        return []

    if len(conversation_text) > max_input_chars:
        truncated = conversation_text[-max_input_chars:]
        if "\n" in truncated:
            truncated = truncated.split("\n", 1)[-1]
        conversation_text = "...(earlier omitted)...\n\n" + truncated

    prompt = AUTO_SUMMARIZE_PROMPT.format(
        conversation=conversation_text,
        max_items=max_items,
    )

    try:
        result = llm_client.request_chat_completion(
            messages=[ChatMessage.system(prompt)],
            model=model,
            temperature=0.0,
        )
        if result and result.message:
            result = result.message
        if not result or not result.content:
            return []

        content = result.content.strip()
        if "```json" in content:
            content = content.split("```json", 1)[-1].rsplit("```", 1)[0].strip()
        elif content.startswith("```"):
            content = content.split("\n", 1)[-1].rsplit("```", 1)[0].strip()

        parsed = json.loads(content)
        if not isinstance(parsed, list) or not parsed:
            return []

        created: list[Memory] = []
        for item in parsed[:max_items]:
            if not isinstance(item, dict) or not item.get("content"):
                continue
            c = str(item["content"]).strip()
            if len(c) < 12 or len(c) > 280:
                continue
            t = manager._normalize_tags(item.get("tags", []))
            if not t:
                continue
            trigger = manager._auto_memory_trigger(c, t)
            scoped_conversation_id = manager._auto_memory_conversation_scope(
                content=c,
                tags=t,
                trigger=trigger,
                conversation_text=conversation_text,
                conversation_id=conversation_id,
            )
            memory = manager.create_memory(
                content=c,
                source=MemorySource.CASCADE,
                trigger=trigger,
                tags=t,
                conversation_id=scoped_conversation_id,
            )
            created.append(memory)
        return created
    except (json.JSONDecodeError, ValueError, KeyError) as e:
        logger.warning("Auto-summarize failed: %s", e)
        return []
