"""Memory activation, dedup, and profile-slot helpers for MemoryManager."""

from __future__ import annotations

import difflib
import fnmatch
import hashlib
import logging
import os
import re
from typing import Any

from cortex.memory.entry import Memory
from cortex.memory.types import MemorySource, MemoryTrigger

logger = logging.getLogger(__name__)


class MemoryActivationMixin:
    """Activation filtering, dedup, and profile memory classification."""

    _conn: Any
    _features: dict[str, Any]

    @staticmethod
    def _is_same_scope(
        memory: Memory,
        conversation_id: str | None,
    ) -> bool:
        return (memory.conversation_id or None) == (conversation_id or None)

    @staticmethod
    def _matches_active_files(
        memory: Memory,
        active_files: list[str] | None,
    ) -> bool:
        if memory.trigger != MemoryTrigger.GLOB:
            return True
        if not active_files or not memory.glob_pattern:
            return False
        for path in active_files:
            base = os.path.basename(path)
            if fnmatch.fnmatch(path, memory.glob_pattern) or fnmatch.fnmatch(base, memory.glob_pattern):
                return True
        return False

    @staticmethod
    def _matches_conversation(
        memory: Memory,
        conversation_id: str | None,
    ) -> bool:
        if not memory.conversation_id:
            return True
        return memory.conversation_id == conversation_id

    def _filter_memories_for_scope(
        self,
        memories: list[Memory],
        *,
        active_files: list[str] | None,
        conversation_id: str | None,
        include_manual: bool,
        auto_only: bool = False,
        limit: int | None = None,
    ) -> list[Memory]:
        filtered: list[Memory] = []
        for memory in memories:
            if not include_manual and memory.trigger == MemoryTrigger.MANUAL:
                continue
            if auto_only and not memory.trigger.auto_activates():
                continue
            if not auto_only and not memory.trigger.searchable():
                continue
            if not self._matches_conversation(memory, conversation_id):
                continue
            if not self._matches_active_files(memory, active_files):
                continue
            filtered.append(memory)
            if limit is not None and len(filtered) >= limit:
                break
        return filtered

    def _get_prompt_retrieved_memories(
        self,
        *,
        query: str | None,
        active_files: list[str] | None,
        conversation_id: str | None,
        limit: int,
        exclude_ids: set[str] | None = None,
    ) -> list[Memory]:
        if limit <= 0:
            return []
        normalized = (query or "").strip()
        if not normalized:
            return []

        exclude_ids = exclude_ids or set()
        results = self.search_memories(
            normalized,
            active_files=active_files,
            conversation_id=conversation_id,
            limit=limit * 2,
            include_manual=False,
        )
        filtered: list[Memory] = []
        seen_contents: set[str] = set()
        for memory in results:
            if memory.id in exclude_ids:
                continue
            if not self._matches_behavior_activation_query(memory, normalized):
                continue
            if memory.content in seen_contents:
                continue
            filtered.append(memory)
            seen_contents.add(memory.content)
            if len(filtered) >= limit:
                break
        return filtered

    def _matches_activation_query(self, memory: Memory, query: str) -> bool:
        context_key = self._profile_context_key(memory.content.lower())
        if not context_key:
            return True
        query_terms = {
            self._canonical_query_token(term)
            for term in self._build_query_terms(query)
            if self._canonical_query_token(term)
        }
        if not query_terms:
            return False
        context_terms = {
            self._canonical_query_token(term)
            for term in context_key.split("_")
            if self._canonical_query_token(term)
        }
        return bool(query_terms & context_terms)

    def _matches_behavior_activation_query(self, memory: Memory, query: str) -> bool:
        if not self._is_behavior_memory(memory.content, memory.tags):
            return True

        query_lower = query.lower()
        query_terms = {
            self._canonical_query_token(term)
            for term in self._build_query_terms(query)
            if self._canonical_query_token(term)
        }
        tag_set = {tag.lower() for tag in memory.tags}

        action_terms = {
            "fix", "bug", "patch", "change", "update", "edit", "modify", "implement",
            "refactor", "rewrite", "add", "remove", "create", "safe", "safely",
            "failing", "failure", "regression", "task",
        }
        verification_terms = {
            "verify", "verification", "test", "testing", "pytest", "check", "checks",
            "assert", "lint", "compile", "regression",
        }
        search_terms = {
            "find", "search", "locate", "where", "trace", "reference", "references",
            "usage", "grep", "inspect", "context",
        }
        action_markers = ("修", "改", "实现", "重构", "排查", "定位", "更新", "修改")
        verification_markers = ("测", "验证", "回归", "测试", "检查")
        search_markers = ("查", "找", "搜", "定位", "引用")

        has_action = bool(query_terms & action_terms) or any(marker in query_lower for marker in action_markers)
        has_verification = bool(query_terms & verification_terms) or any(marker in query_lower for marker in verification_markers)
        has_search = bool(query_terms & search_terms) or any(marker in query_lower for marker in search_markers)
        has_search = has_search or self._query_requests_search_guidance(query_lower)
        blocks_verification = self._query_blocks_behavior_verification(query_lower)
        blocks_modification = self._query_blocks_behavior_modification(query_lower)
        explanation_only = self._query_prefers_behavior_free_explanation(query_lower)

        if blocks_verification:
            has_verification = False
        if explanation_only and blocks_modification:
            has_action = False
        if blocks_modification and has_search:
            has_action = False

        if "code_search" in tag_set:
            return has_action or has_search
        if "inspection" in tag_set:
            return has_action or has_search
        if "verification" in tag_set:
            if blocks_verification:
                return False
            return has_action or has_verification
        if "terminal_verification" in tag_set:
            if blocks_verification:
                return False
            return has_action or has_verification
        if "multi_step" in tag_set:
            if blocks_verification and not (has_action or has_search):
                return False
            return has_action or has_verification or has_search
        return has_action or has_verification or has_search

    def _matches_auto_generated_activation_query(self, memory: Memory, query: str) -> bool:
        if memory.trigger != MemoryTrigger.ALWAYS_ON:
            return True
        if memory.source != MemorySource.CASCADE:
            return True
        if self._is_profile_memory(memory.content, memory.tags):
            return True
        if self._is_behavior_memory(memory.content, memory.tags):
            return True
        return self._query_match_score(memory, query) > 0

    @staticmethod
    def _query_blocks_behavior_verification(query_lower: str) -> bool:
        verification_patterns = (
            r"\b(?:do\s+not|don't|dont|without|skip|avoid)\s+(?:run\s+)?(?:tests?|testing|verify(?:ing)?|verification|checks?)\b",
            r"\b(?:no\s+tests?|no\s+testing)\b",
            r"\b(?:no\s+need\s+to|no\s+need\s+for)\s+(?:run\s+)?(?:tests?|testing|verify(?:ing)?|verification)\b",
        )
        verification_markers = (
            "不要测试",
            "不要运行测试",
            "不要跑测试",
            "别测试",
            "别跑测试",
            "先不要测试",
            "不用测试",
            "不需要测试",
            "无需测试",
            "不要验证",
            "不用验证",
            "不需要验证",
            "无需验证",
        )
        return any(re.search(pattern, query_lower) for pattern in verification_patterns) or any(
            marker in query_lower for marker in verification_markers
        )

    @staticmethod
    def _query_blocks_behavior_modification(query_lower: str) -> bool:
        modification_patterns = (
            r"\b(?:do\s+not|don't|dont|without|skip|avoid)\s+(?:change|edit|modify|update|rewrite|patch|touch)\b",
            r"\bdo\s+not\s+change\s+files?\b",
            r"\bdo\s+not\s+modify\s+(?:anything|files?)\b",
        )
        modification_markers = (
            "不要改",
            "别改",
            "不要修改",
            "不修改",
            "不要动",
            "别动",
            "不要改文件",
            "不要修改文件",
        )
        return any(re.search(pattern, query_lower) for pattern in modification_patterns) or any(
            marker in query_lower for marker in modification_markers
        )

    @staticmethod
    def _query_prefers_behavior_free_explanation(query_lower: str) -> bool:
        explanation_patterns = (
            r"\b(?:just|only)\s+(?:explain|describe|tell\s+me|walk\s+me\s+through)\b",
            r"\b(?:tell\s+me|explain)\s+(?:the\s+)?(?:reason|why|likely\s+fix)\b",
        )
        explanation_markers = (
            "只告诉我",
            "只解释",
            "只说明",
            "只讲",
            "失败原因",
            "原因是什么",
            "为什么",
        )
        return any(re.search(pattern, query_lower) for pattern in explanation_patterns) or any(
            marker in query_lower for marker in explanation_markers
        )

    @staticmethod
    def _query_requests_search_guidance(query_lower: str) -> bool:
        search_guidance_patterns = (
            r"\bwhere\s+(?:to\s+)?look\b",
            r"\blook\s+first\b",
            r"\bwhere\s+should\s+i\s+start\b",
            r"\bwhat\s+should\s+i\s+inspect\s+first\b",
        )
        search_guidance_markers = (
            "先看哪里",
            "先看哪",
            "从哪里看",
            "从哪看",
            "先从哪",
            "先查哪里",
        )
        return any(re.search(pattern, query_lower) for pattern in search_guidance_patterns) or any(
            marker in query_lower for marker in search_guidance_markers
        )

    def _rerank_search_results(
        self,
        memories: list[Memory],
        *,
        query: str,
        limit: int,
    ) -> list[Memory]:
        if not memories:
            return []
        if len(memories) == 1:
            return memories[:limit] if limit > 0 else memories
        memories = list(memories)
        memories.sort(
            key=lambda memory: (
                self._query_match_score(memory, query),
                memory.access_count,
                memory.updated_at,
            ),
            reverse=True,
        )
        if limit > 0:
            return memories[:limit]
        return memories

    @staticmethod
    def _query_match_score(memory: Memory, query: str) -> int:
        terms = MemoryActivationMixin._build_query_terms(query)
        if not terms:
            return 0

        query_roots = {
            MemoryActivationMixin._canonical_query_token(term)
            for term in terms
            if MemoryActivationMixin._canonical_query_token(term)
        }
        if not query_roots:
            return 0

        text_tokens = {
            MemoryActivationMixin._canonical_query_token(token)
            for token in re.findall(r"[a-z0-9_/-]{2,}", memory.content.lower())
            if MemoryActivationMixin._canonical_query_token(token)
        }
        tag_tokens = {
            MemoryActivationMixin._canonical_query_token(token)
            for token in memory.tags
            if MemoryActivationMixin._canonical_query_token(token)
        }

        score = 0
        score += 5 * len(query_roots & tag_tokens)
        score += 3 * len(query_roots & text_tokens)
        return score

    @staticmethod
    def _build_query_terms(query: str) -> list[str]:
        try:
            from cortex.memory.hybrid_search import build_query_terms
            return build_query_terms(query)
        except Exception:
            return [token.lower() for token in query.split() if len(token) >= 2]

    @staticmethod
    def _canonical_query_token(token: str) -> str:
        normalized = token.strip().lower()
        if len(normalized) <= 1:
            return normalized or ""
        if len(normalized) > 4 and normalized.endswith("ies"):
            return normalized[:-3] + "y"
        if len(normalized) > 3 and normalized.endswith("es"):
            return normalized[:-2]
        if len(normalized) > 3 and normalized.endswith("s"):
            return normalized[:-1]
        return normalized

    @staticmethod
    def _should_use_fuzzy_dedup(content: str, existing: str) -> bool:
        return min(len(content), len(existing)) >= 48

    def _find_duplicate(
        self,
        content: str,
        *,
        conversation_id: str | None = None,
        threshold: float = 0.96,
    ) -> Memory | None:
        """Fuzzy duplicate detection using hash + SequenceMatcher."""
        if not self._conn:
            return None
        content_hash = hashlib.sha256(content.encode()).hexdigest()[:16]
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE hash = ? AND source != 'import'",
            (content_hash,),
        ).fetchall()
        for row in rows:
            memory = self._row_to_memory(row)
            if self._is_same_scope(memory, conversation_id):
                return memory

        content_lower = content.lower()
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE source != 'import' "
            "ORDER BY updated_at DESC LIMIT 100"
        ).fetchall()
        for row in rows:
            memory = self._row_to_memory(row)
            if not self._is_same_scope(memory, conversation_id):
                continue
            existing_lower = row["text"].lower()
            if content_lower == existing_lower:
                return memory
            if content_lower in existing_lower or existing_lower in content_lower:
                return memory
            if not self._should_use_fuzzy_dedup(content_lower, existing_lower):
                continue
            if difflib.SequenceMatcher(None, content_lower, existing_lower).ratio() > threshold:
                return memory
        return None

    def _find_vector_duplicate(
        self,
        query_vec: list[float],
        *,
        conversation_id: str | None = None,
        threshold: float = 0.92,
    ) -> Memory | None:
        """Semantic duplicate detection via vector similarity."""
        if not self._conn or not self._features.get("vec_available"):
            return None
        try:
            from cortex.memory.vectorstore import search_knn, distance_to_score
            results = search_knn(self._conn, query_vec, k=5)
            if not results:
                return None
            for chunk_id, distance in results:
                score = distance_to_score(distance)
                if score < threshold:
                    continue
                row = self._conn.execute(
                    "SELECT * FROM chunks WHERE id = ? AND source != 'import'",
                    (chunk_id,),
                ).fetchone()
                if not row:
                    continue
                memory = self._row_to_memory(row)
                if not self._is_same_scope(memory, conversation_id):
                    continue
                logger.debug(
                    "Vec dedup: score=%.3f for '%s' ≈ '%s'",
                    score, row["text"][:40], chunk_id,
                )
                return memory
        except (OSError, ValueError) as e:
            logger.debug("Vec dedup check failed: %s", e)
        return None

    @staticmethod
    def _auto_memory_trigger(content: str, tags: list[str]) -> MemoryTrigger:
        if MemoryActivationMixin._is_profile_memory(content, tags):
            return MemoryTrigger.ALWAYS_ON
        return MemoryTrigger.MODEL_DECISION

    @classmethod
    def _auto_memory_conversation_scope(
        cls,
        *,
        content: str,
        tags: list[str],
        trigger: MemoryTrigger,
        conversation_text: str,
        conversation_id: str | None,
    ) -> str | None:
        if trigger != MemoryTrigger.ALWAYS_ON:
            return conversation_id
        if conversation_id and cls._should_scope_profile_memory_to_conversation(
            content,
            tags,
            conversation_text,
        ):
            return conversation_id
        return None

    @classmethod
    def _should_scope_profile_memory_to_conversation(
        cls,
        content: str,
        tags: list[str],
        conversation_text: str,
    ) -> bool:
        if not cls._is_profile_memory(content, tags):
            return False
        if cls._contains_session_scope_marker(content):
            return True

        normalized_conversation = conversation_text.lower()
        if not cls._contains_session_scope_marker(normalized_conversation):
            return False

        tokens = cls._profile_memory_match_tokens(content, tags)
        if not tokens:
            return False

        normalized_conversation = re.sub(r"\s+", " ", normalized_conversation)
        for marker in cls._session_scope_markers():
            start = 0
            while True:
                index = normalized_conversation.find(marker, start)
                if index < 0:
                    break
                window_start = max(0, index - 120)
                window_end = min(len(normalized_conversation), index + len(marker) + 200)
                window = normalized_conversation[window_start:window_end]
                if any(token in window for token in tokens):
                    return True
                start = index + len(marker)
        return False

    @staticmethod
    def _session_scope_markers() -> tuple[str, ...]:
        return (
            "this conversation",
            "this session",
            "for now",
            "temporar",
            "this migration",
            "only for this",
            "just for this",
            "do not keep",
            "don't keep",
            "not keep",
            "long-term",
            "permanent",
            "这次",
            "暂时",
            "今天先",
            "别记住",
            "不要记住",
            "不要长期",
        )

    @classmethod
    def _contains_session_scope_marker(cls, text: str) -> bool:
        lowered = text.lower()
        return any(marker in lowered for marker in cls._session_scope_markers())

    @classmethod
    def _profile_memory_match_tokens(cls, content: str, tags: list[str]) -> set[str]:
        content_lower = content.lower()
        tokens: set[str] = set()
        if "chinese" in content_lower or "中文" in content_lower:
            tokens.update({"chinese", "中文"})
        if "english" in content_lower or "英文" in content_lower:
            tokens.update({"english", "英文"})
        if "markdown" in content_lower:
            tokens.add("markdown")
        if "json" in content_lower:
            tokens.add("json")
        if "yaml" in content_lower:
            tokens.add("yaml")
        if "bullet" in content_lower:
            tokens.add("bullet")
        if any(token in content_lower for token in ("concise", "brief", "short", "简洁")):
            tokens.update({"concise", "brief", "short", "简洁"})
        if any(token in content_lower for token in ("detailed", "verbose", "详细")):
            tokens.update({"detailed", "verbose", "详细"})
        context_key = cls._profile_context_key(content_lower)
        if context_key:
            tokens.update(term for term in context_key.split("_") if term)
        return tokens

    @staticmethod
    def _is_behavior_memory(content: str, tags: list[str]) -> bool:
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if {"question_pattern", "user_goal"} & tag_set:
            return False
        if "behavior" in tag_set:
            return True
        return content_lower.startswith("user usually ") or content_lower.startswith("user often ")

    @staticmethod
    def _is_question_memory(content: str, tags: list[str]) -> bool:
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if {"question_pattern", "user_goal"} & tag_set:
            return True
        return (
            content_lower.startswith("user repeatedly asks ")
            or content_lower.startswith("user asks for ")
            or content_lower.startswith("user is focused on whether ")
            or content_lower.startswith("user wants memory to ")
        )

    @staticmethod
    def _is_profile_memory(content: str, tags: list[str]) -> bool:
        if MemoryActivationMixin._is_behavior_memory(content, tags):
            return False
        if MemoryActivationMixin._is_question_memory(content, tags):
            return False
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if {"preference", "language", "format", "workstyle"} & tag_set:
            return True
        if "user prefers" in content_lower or "prefers " in content_lower:
            return True
        if content_lower.startswith("the user prefers"):
            return True
        return False

    @classmethod
    def _profile_slot(cls, content: str, tags: list[str]) -> str | None:
        if not cls._is_profile_memory(content, tags):
            return None
        tag_set = {tag.lower() for tag in tags}
        content_lower = content.lower()
        if "language" in tag_set:
            return cls._qualified_profile_slot("response_language", content_lower)
        if "format" in tag_set:
            return cls._qualified_profile_slot("response_format", content_lower)
        if "workstyle" in tag_set:
            if any(token in content_lower for token in ("concise", "brief", "verbose", "detailed")):
                return cls._qualified_profile_slot("response_verbosity", content_lower)
            return cls._qualified_profile_slot("response_workstyle", content_lower)
        if "preference" in tag_set:
            if any(token in content_lower for token in ("markdown", "json", "yaml", "xml", "table", "bullet")):
                return cls._qualified_profile_slot("response_format", content_lower)
            if any(token in content_lower for token in ("concise", "brief", "verbose", "detailed")):
                return cls._qualified_profile_slot("response_verbosity", content_lower)
        return None

    @classmethod
    def _qualified_profile_slot(cls, base: str, content_lower: str) -> str:
        context = cls._profile_context_key(content_lower)
        if not context:
            return base
        return f"{base}::{context}"

    @staticmethod
    def _profile_context_key(content_lower: str) -> str | None:
        for marker in (" for ", " when ", " during "):
            if marker not in content_lower:
                continue
            tail = content_lower.split(marker, 1)[1]
            tail = re.split(r"[.!?;,]", tail, maxsplit=1)[0]
            tail = re.sub(r"\b(?:the|a|an|this|that|future|all|any)\b", " ", tail)
            tail = re.sub(r"[^a-z0-9]+", "_", tail).strip("_")
            tail = re.sub(
                r"^(?:discussing|handling|describing|explaining|summarizing|talking_about|working_on|using)_+",
                "",
                tail,
            )
            if tail:
                return tail[:48]
        return None

    def _find_profile_slot_memories(
        self,
        slot: str,
        *,
        conversation_id: str | None,
    ) -> list[Memory]:
        if not self._conn:
            return []
        rows = self._conn.execute(
            "SELECT * FROM chunks WHERE trigger = 'always_on' ORDER BY updated_at DESC"
        ).fetchall()
        matches: list[Memory] = []
        for row in rows:
            memory = self._row_to_memory(row)
            if not self._is_same_scope(memory, conversation_id):
                continue
            if self._profile_slot(memory.content, memory.tags) != slot:
                continue
            matches.append(memory)
        return matches

    @classmethod
    def _activated_memory_sort_key(cls, memory: Memory) -> tuple[int, int, float]:
        priority = 0
        if memory.trigger == MemoryTrigger.GLOB:
            priority += 40
        elif memory.trigger == MemoryTrigger.ALWAYS_ON:
            priority += 20
        if cls._is_profile_memory(memory.content, memory.tags):
            priority += 40
        elif cls._is_behavior_memory(memory.content, memory.tags):
            priority += 30
        elif cls._is_question_memory(memory.content, memory.tags):
            priority += 35
        return (priority, memory.access_count, memory.updated_at)
