"""
Search tools — grep_search.

Implements GrepSearchV2ToolConverter / GrepSearchStringConverter in the core engine.
Uses ripgrep (rg) if available, falls back to Python grep.
"""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import subprocess
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.utils.grep_helpers import run_grep


class GrepSearchTool(Tool):
    """
    Search for patterns in files using ripgrep or Python fallback.

    Implements the core component.
    The Go version calls ripgrep (rg) directly.
    """

    def tool_name(self) -> str:
        return "grep_search"

    def tool_description(self) -> str:
        return (
            "Search for exact pattern matches within files or directories. "
            "Results include filename, line number, and matching line content. "
            "Results are capped at 50 matches."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Query": {
                    "type": "string",
                    "description": "The search term or pattern to look for.",
                },
                "SearchPath": {
                    "type": "string",
                    "description": "Absolute path to search (file or directory).",
                },
                "CaseInsensitive": {
                    "type": "boolean",
                    "description": "If true, performs case-insensitive search.",
                    "default": False,
                },
                "IsRegex": {
                    "type": "boolean",
                    "description": "If true, treats Query as a regex pattern.",
                    "default": False,
                },
                "Includes": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Glob patterns to filter files (e.g., '*.py').",
                },
                "MatchPerLine": {
                    "type": "boolean",
                    "description": "If true, return each matching line with line numbers.",
                    "default": True,
                },
            },
            "required": ["Query", "SearchPath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        query = arguments.get("Query", "")
        search_path = arguments.get("SearchPath", "")
        case_insensitive = arguments.get("CaseInsensitive", False)
        is_regex = arguments.get("IsRegex", False)
        includes = arguments.get("Includes", [])
        match_per_line = arguments.get("MatchPerLine", True)

        if not query:
            return StepResult.error_result("Query is required", StepType.GREP_SEARCH)
        if not search_path:
            return StepResult.error_result("SearchPath is required", StepType.GREP_SEARCH)
        if not os.path.exists(search_path):
            return StepResult.error_result(f"Path not found: {search_path}", StepType.GREP_SEARCH)

        # Try ripgrep first (matching the core engine)
        rg_path = shutil.which("rg")
        if rg_path:
            return self._search_with_rg(
                rg_path, query, search_path, case_insensitive, is_regex, includes, match_per_line
            )
        else:
            return self._search_with_python(
                query, search_path, case_insensitive, is_regex, includes, match_per_line
            )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        query = arguments.get("Query", "")
        search_path = arguments.get("SearchPath", "")
        case_insensitive = arguments.get("CaseInsensitive", False)
        is_regex = arguments.get("IsRegex", False)
        includes = arguments.get("Includes", [])
        match_per_line = arguments.get("MatchPerLine", True)

        if not query:
            return StepResult.error_result("Query is required", StepType.GREP_SEARCH)
        if not search_path:
            return StepResult.error_result("SearchPath is required", StepType.GREP_SEARCH)
        if not os.path.exists(search_path):
            return StepResult.error_result(
                f"Path not found: {search_path}", StepType.GREP_SEARCH
            )

        rg_path = shutil.which("rg")
        if not rg_path:
            return await asyncio.to_thread(
                self._search_with_python,
                query,
                search_path,
                case_insensitive,
                is_regex,
                includes,
                match_per_line,
            )

        cmd = [rg_path, "--json" if match_per_line else "-l"]
        if case_insensitive:
            cmd.append("-i")
        if not is_regex:
            cmd.append("-F")
        for inc in includes:
            cmd.extend(["-g", inc])
        cmd.extend([query, search_path])

        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=30)
            stdout_text = stdout.decode("utf-8", errors="replace")
        except asyncio.TimeoutError:
            return StepResult.error_result(
                "Search timed out after 30s", StepType.GREP_SEARCH
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"rg failed: {e}", StepType.GREP_SEARCH)

        if match_per_line:
            return self._parse_rg_json(stdout_text, query)

        files = [f for f in stdout_text.strip().split("\n") if f]
        output = f"Found matches in {len(files)} files:\n"
        output += "\n".join(f"  {f}" for f in files[:50])
        return StepResult(output=output, step_type=StepType.GREP_SEARCH)

    def _search_with_rg(
        self, rg_path: str, query: str, search_path: str,
        case_insensitive: bool, is_regex: bool, includes: list[str],
        match_per_line: bool,
    ) -> StepResult:
        """Use ripgrep for searching."""
        cmd = [rg_path, "--json" if match_per_line else "-l"]

        if case_insensitive:
            cmd.append("-i")
        if not is_regex:
            cmd.append("-F")  # fixed string mode

        for inc in includes:
            cmd.extend(["-g", inc])

        cmd.extend([query, search_path])

        try:
            result = subprocess.run(
                cmd, capture_output=True, text=True, timeout=30
            )
        except subprocess.TimeoutExpired:
            return StepResult.error_result("Search timed out after 30s", StepType.GREP_SEARCH)
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"rg failed: {e}", StepType.GREP_SEARCH)

        if match_per_line:
            return self._parse_rg_json(result.stdout, query)
        else:
            files = [f for f in result.stdout.strip().split("\n") if f]
            output = f"Found matches in {len(files)} files:\n"
            output += "\n".join(f"  {f}" for f in files[:50])
            return StepResult(output=output, step_type=StepType.GREP_SEARCH)

    def _parse_rg_json(self, stdout: str, query: str) -> StepResult:
        """Parse ripgrep JSON output."""
        import json
        matches = []
        for line in stdout.strip().split("\n"):
            if not line:
                continue
            try:
                data = json.loads(line)
                if data.get("type") == "match":
                    match_data = data["data"]
                    path = match_data["path"]["text"]
                    line_num = match_data["line_number"]
                    text = match_data["lines"]["text"].rstrip()
                    matches.append(f"  {path}:{line_num}: {text}")
            except (json.JSONDecodeError, KeyError):
                continue

        if not matches:
            return StepResult(
                output=f"No matches found for '{query}'",
                step_type=StepType.GREP_SEARCH,
            )

        header = f"Found {len(matches)} matches for '{query}':\n"
        return StepResult(
            output=header + "\n".join(matches[:50]),
            step_type=StepType.GREP_SEARCH,
            metadata={"count": len(matches)},
        )

    def _search_with_python(
        self, query: str, search_path: str,
        case_insensitive: bool, is_regex: bool, includes: list[str],
        match_per_line: bool,
    ) -> StepResult:
        """Fallback Python-based search."""
        import fnmatch

        flags = re.IGNORECASE if case_insensitive else 0
        if is_regex:
            try:
                pattern = re.compile(query, flags)
            except re.error as e:
                return StepResult.error_result(f"Invalid regex: {e}", StepType.GREP_SEARCH)
        else:
            pattern = re.compile(re.escape(query), flags)

        matches = []
        max_matches = 50

        if os.path.isfile(search_path):
            files_to_search = [search_path]
        else:
            files_to_search = []
            for root, dirs, files in os.walk(search_path):
                # Skip hidden dirs
                dirs[:] = [d for d in dirs if not d.startswith(".")]
                for f in files:
                    if includes:
                        if not any(fnmatch.fnmatch(f, inc) for inc in includes):
                            continue
                    files_to_search.append(os.path.join(root, f))

        for filepath in files_to_search:
            if len(matches) >= max_matches:
                break
            try:
                with open(filepath, "r", encoding="utf-8", errors="ignore") as f:
                    for i, line in enumerate(f, 1):
                        if pattern.search(line):
                            text = line.rstrip()
                            if match_per_line:
                                matches.append(f"  {filepath}:{i}: {text}")
                            else:
                                matches.append(filepath)
                                break
                            if len(matches) >= max_matches:
                                break
            except (OSError, UnicodeDecodeError):
                continue

        if not matches:
            return StepResult(
                output=f"No matches found for '{query}'",
                step_type=StepType.GREP_SEARCH,
            )

        header = f"Found {len(matches)} matches for '{query}'"
        if len(matches) >= max_matches:
            header += f" (capped at {max_matches})"
        header += ":\n"

        return StepResult(
            output=header + "\n".join(matches),
            step_type=StepType.GREP_SEARCH,
            metadata={"count": len(matches)},
        )


class ViewCodeItemTool(Tool):
    """
    View a specific code item (function, class, symbol).

    Implements the core component.
    Uses grep + contextual extraction as fallback for AST.
    """

    def tool_name(self) -> str:
        return "view_code_item"

    def tool_description(self) -> str:
        return (
            "View the source code of a specific code item such as a function, class, "
            "or method by its name. Searches the workspace for the definition."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Name": {
                    "type": "string",
                    "description": "Name of the code item (function, class, etc.)",
                },
                "FilePath": {
                    "type": "string",
                    "description": "Optional file path to narrow the search.",
                },
            },
            "required": ["Name"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        name = arguments.get("Name", "")
        filepath = arguments.get("FilePath", "")

        if not name:
            return StepResult.error_result("Name is required", StepType.FIND_CODE_CONTEXT)

        search_dir = filepath or (context.workspace_paths[0] if context.workspace_paths else os.getcwd())

        # Search for definition using grep patterns
        patterns = [
            f"def {name}",     # Python function
            f"class {name}",   # Python/JS class
            f"func {name}",    # Go function
            f"fn {name}",      # Rust function
            f"function {name}", # JS function
            f"const {name}",   # JS const
        ]

        for pattern in patterns:
            try:
                result = run_grep(pattern, search_dir, max_matches=5, timeout=10)
                if result.stdout.strip():
                    matches = result.stdout.strip().split("\n")
                    # For first match, show surrounding context
                    first = matches[0]
                    parts = first.split(":", 2)
                    if len(parts) >= 2:
                        fpath = parts[0]
                        line_num = int(parts[1])
                        # Show context around the definition
                        try:
                            with open(fpath, "r") as f:
                                lines = f.readlines()
                            start = max(0, line_num - 2)
                            end = min(len(lines), line_num + 30)
                            snippet = "".join(
                                f"{i+1:>6} | {lines[i]}" for i in range(start, end)
                            )
                            return StepResult(
                                output=f"Code item '{name}' in {fpath}:\n\n{snippet}",
                                step_type=StepType.FIND_CODE_CONTEXT,
                                metadata={"file": fpath, "line": line_num},
                            )
                        except (OSError, subprocess.SubprocessError):
                            pass

                    return StepResult(
                        output=f"Code item '{name}' found:\n{result.stdout[:2000]}",
                        step_type=StepType.FIND_CODE_CONTEXT,
                    )
            except (OSError, ValueError):
                continue

        return StepResult(
            output=f"Code item '{name}' not found in workspace.",
            step_type=StepType.FIND_CODE_CONTEXT,
        )


TOOLS = [
    GrepSearchTool(),
    ViewCodeItemTool(),
]
