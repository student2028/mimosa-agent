"""
Sub-Agent configuration file system.

Loads agent presets from `.cortex/agents/` directory (similar to Cursor's
`.cursor/agents/` pattern). Each agent is a Markdown file with YAML
frontmatter defining its capabilities.

Example config file `.cortex/agents/security-reviewer.md`:

```markdown
---
name: security-reviewer
description: Security review specialist
model: gpt-4o-mini
mode: ask
max_steps: 20
timeout: 180
tools:
  - view_file
  - grep_search
  - list_directory
  - search_web
---

You are a security review specialist. Focus on:
- SQL injection vulnerabilities
- Authentication bypasses
- Sensitive data exposure
- Hardcoded credentials or API keys

Provide findings as a structured report with severity levels.
```

Usage:
    task_subagent(Agent="security-reviewer", Task="Review the auth module")
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Default agents directory name (relative to workspace root)
AGENTS_DIR = ".cortex/agents"


@dataclass
class AgentConfig:
    """Parsed sub-agent configuration."""
    name: str
    description: str = ""
    model: str = ""           # empty = inherit from parent
    mode: str = "ask"         # ask / plan / code
    max_steps: int = 30
    timeout: int = 300
    tools: list[str] = field(default_factory=list)  # empty = all tools
    system_prompt: str = ""   # The markdown body
    source_file: str = ""     # Where this was loaded from

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "model": self.model,
            "mode": self.mode,
            "max_steps": self.max_steps,
            "timeout": self.timeout,
            "tools": self.tools,
            "has_system_prompt": bool(self.system_prompt),
            "source": self.source_file,
        }


def _parse_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    """
    Parse YAML frontmatter from a Markdown file.

    Returns (frontmatter_dict, body_text).
    Handles --- delimited YAML at the top of the file.
    """
    content = content.strip()
    if not content.startswith("---"):
        return {}, content

    # Find the closing ---
    end_idx = content.find("---", 3)
    if end_idx == -1:
        return {}, content

    yaml_block = content[3:end_idx].strip()
    body = content[end_idx + 3:].strip()

    # Parse YAML manually (avoid requiring PyYAML dependency)
    frontmatter: dict[str, Any] = {}
    current_list_key: str | None = None

    for line in yaml_block.split("\n"):
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue

        # List item
        if stripped.startswith("- ") and current_list_key:
            value = stripped[2:].strip().strip("'\"")
            frontmatter[current_list_key].append(value)
            continue

        # Key-value pair
        if ":" in stripped:
            key, _, value = stripped.partition(":")
            key = key.strip()
            value = value.strip().strip("'\"")

            if not value:
                # Could be a list header
                frontmatter[key] = []
                current_list_key = key
            else:
                current_list_key = None
                # Type coercion
                if value.lower() in ("true", "yes"):
                    frontmatter[key] = True
                elif value.lower() in ("false", "no"):
                    frontmatter[key] = False
                else:
                    try:
                        frontmatter[key] = int(value)
                    except ValueError:
                        try:
                            frontmatter[key] = float(value)
                        except ValueError:
                            frontmatter[key] = value

    return frontmatter, body


def load_agent_config(filepath: str) -> AgentConfig | None:
    """Load a single agent config from a Markdown file."""
    try:
        with open(filepath, "r", encoding="utf-8") as f:
            content = f.read()
    except (IOError, OSError) as e:
        logger.warning(f"Cannot read agent config {filepath}: {e}")
        return None

    frontmatter, body = _parse_frontmatter(content)

    if not frontmatter:
        logger.warning(f"No frontmatter in {filepath}, skipping")
        return None

    name = frontmatter.get("name", Path(filepath).stem)

    config = AgentConfig(
        name=name,
        description=frontmatter.get("description", ""),
        model=str(frontmatter.get("model", "")),
        mode=str(frontmatter.get("mode", "ask")),
        max_steps=int(frontmatter.get("max_steps", 30)),
        timeout=int(frontmatter.get("timeout", 300)),
        tools=frontmatter.get("tools", []),
        system_prompt=body,
        source_file=filepath,
    )

    logger.debug(f"Loaded agent config: {name} from {filepath}")
    return config


class AgentConfigRegistry:
    """
    Registry of available sub-agent configurations.

    Loads from `.cortex/agents/` in workspace directories.
    Also supports programmatic registration.
    """

    def __init__(self) -> None:
        self._configs: dict[str, AgentConfig] = {}
        self._loaded_dirs: set[str] = set()

    def load_from_directory(self, agents_dir: str) -> int:
        """Load all .md agent configs from a directory. Returns count loaded."""
        if agents_dir in self._loaded_dirs:
            return 0

        self._loaded_dirs.add(agents_dir)

        if not os.path.isdir(agents_dir):
            return 0

        count = 0
        for filename in sorted(os.listdir(agents_dir)):
            if not filename.endswith(".md"):
                continue
            filepath = os.path.join(agents_dir, filename)
            if not os.path.isfile(filepath):
                continue

            config = load_agent_config(filepath)
            if config:
                self._configs[config.name] = config
                count += 1

        if count:
            logger.info(f"Loaded {count} agent configs from {agents_dir}")
        return count

    def load_from_workspace(self, workspace_paths: list[str]) -> int:
        """Load agent configs from all workspace .cortex/agents/ directories."""
        total = 0
        for ws in workspace_paths:
            agents_dir = os.path.join(ws, AGENTS_DIR)
            total += self.load_from_directory(agents_dir)
        return total

    def register(self, config: AgentConfig) -> None:
        """Register an agent config programmatically."""
        self._configs[config.name] = config

    def get(self, name: str) -> AgentConfig | None:
        """Get an agent config by name."""
        return self._configs.get(name)

    def list_agents(self) -> list[AgentConfig]:
        """List all registered agent configs."""
        return list(self._configs.values())

    def list_names(self) -> list[str]:
        """List all registered agent names."""
        return list(self._configs.keys())

    def __len__(self) -> int:
        return len(self._configs)

    def __contains__(self, name: str) -> bool:
        return name in self._configs


# ── Built-in agent presets ──

def _register_builtin_agents(registry: AgentConfigRegistry) -> None:
    """Register built-in agent presets (like Claude Code's Explore/Plan)."""

    registry.register(AgentConfig(
        name="explorer",
        description="Codebase exploration and structure analysis",
        mode="ask",
        max_steps=20,
        timeout=180,
        system_prompt=(
            "You are a codebase explorer. Your job is to quickly understand "
            "the structure and key patterns of a codebase.\n\n"
            "Focus on:\n"
            "- Directory structure and organization\n"
            "- Key entry points (main files, index files)\n"
            "- Configuration files and dependencies\n"
            "- Core abstractions and design patterns\n"
            "- Important conventions and naming patterns\n\n"
            "Provide a clear, structured overview."
        ),
    ))

    registry.register(AgentConfig(
        name="researcher",
        description="Deep research on specific topics in the codebase",
        mode="ask",
        max_steps=30,
        timeout=300,
        system_prompt=(
            "You are a research specialist. Thoroughly investigate "
            "the assigned topic by reading files, searching code, and "
            "analyzing patterns.\n\n"
            "Be exhaustive in your search. Include:\n"
            "- All relevant files and their locations\n"
            "- Code snippets with line numbers\n"
            "- Call chains and data flows\n"
            "- Edge cases and potential issues\n\n"
            "End with a complete, actionable summary."
        ),
    ))

    registry.register(AgentConfig(
        name="reviewer",
        description="Code review and quality analysis",
        mode="ask",
        max_steps=25,
        timeout=240,
        system_prompt=(
            "You are a code reviewer. Analyze the specified code for:\n\n"
            "- Bugs and logic errors\n"
            "- Security vulnerabilities\n"
            "- Performance issues\n"
            "- Code style and best practices\n"
            "- Missing error handling\n"
            "- Test coverage gaps\n\n"
            "Rate each finding by severity: 🔴 Critical, 🟡 Warning, 🔵 Info.\n"
            "Suggest specific fixes with code snippets."
        ),
    ))


def create_agent_registry(workspace_paths: list[str] | None = None) -> AgentConfigRegistry:
    """Create and populate an agent config registry."""
    registry = AgentConfigRegistry()
    _register_builtin_agents(registry)

    if workspace_paths:
        registry.load_from_workspace(workspace_paths)

    return registry
