"""
Advanced tools — search_web, read_url_content, read_terminal,
view_code_item, compile, lint_diff, git_commit.

Implements the core component ToolConverter implementations.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool


import urllib.request
import urllib.error

import os
import datetime

# ─── Provider registry: env var name → (display name, search function) ───
# API keys are read from environment variables at runtime.
# To add a new provider key, simply set the env var and it will be auto-detected.
#
# Supported env vars:
#   TAVILY_API_KEY        → Tavily (Key 1)
#   TAVILY_API_KEY_2      → Tavily (Key 2)
#   TAVILY_API_KEY_3 ...  → Tavily (Key N)  — any TAVILY_API_KEY_* are detected
#   EXA_API_KEY           → Exa
#   EXA_API_KEY_2 ...     → Exa (Key N)     — any EXA_API_KEY_* are detected
#   LINKUP_API_KEY        → Linkup
#   LINKUP_API_KEY_2 ...  → Linkup (Key N)  — any LINKUP_API_KEY_* are detected


def _discover_providers() -> list[tuple[str, str, str, callable]]:
    """
    Scan environment variables to build the provider list dynamically.
    Returns list of (tracker_id, display_name, api_key, search_func).
    """
    providers = []

    # Collect all matching env vars, sorted for deterministic order
    env_keys = sorted(os.environ.keys())

    # Tavily keys: TAVILY_API_KEY, TAVILY_API_KEY_2, TAVILY_API_KEY_3, ...
    tavily_keys = []
    for k in env_keys:
        if k == "TAVILY_API_KEY" or (k.startswith("TAVILY_API_KEY_") and k[len("TAVILY_API_KEY_"):].isdigit()):
            val = os.environ[k].strip()
            if val:
                tavily_keys.append((k, val))
    for idx, (env_name, api_key) in enumerate(tavily_keys, 1):
        suffix = f" (Key {idx})" if len(tavily_keys) > 1 else ""
        tracker_id = f"tavily_{idx}"
        providers.append((tracker_id, f"Tavily{suffix}", api_key, _search_tavily))

    # Exa keys: EXA_API_KEY, EXA_API_KEY_2, ...
    exa_keys = []
    for k in env_keys:
        if k == "EXA_API_KEY" or (k.startswith("EXA_API_KEY_") and k[len("EXA_API_KEY_"):].isdigit()):
            val = os.environ[k].strip()
            if val:
                exa_keys.append((k, val))
    for idx, (env_name, api_key) in enumerate(exa_keys, 1):
        suffix = f" (Key {idx})" if len(exa_keys) > 1 else ""
        tracker_id = f"exa_{idx}"
        providers.append((tracker_id, f"Exa{suffix}", api_key, _search_exa))

    # Linkup keys: LINKUP_API_KEY, LINKUP_API_KEY_2, ...
    linkup_keys = []
    for k in env_keys:
        if k == "LINKUP_API_KEY" or (k.startswith("LINKUP_API_KEY_") and k[len("LINKUP_API_KEY_"):].isdigit()):
            val = os.environ[k].strip()
            if val:
                linkup_keys.append((k, val))
    for idx, (env_name, api_key) in enumerate(linkup_keys, 1):
        suffix = f" (Key {idx})" if len(linkup_keys) > 1 else ""
        tracker_id = f"linkup_{idx}"
        providers.append((tracker_id, f"Linkup{suffix}", api_key, _search_linkup))

    return providers


class APIUsageTracker:
    def __init__(self, filepath: str = None, limit: int = 1000):
        if not filepath:
            home_dir = os.path.expanduser("~")
            self.filepath = os.path.join(home_dir, ".cortex_search_usage.json")
        else:
            self.filepath = filepath

        self.limit = limit
        self._ensure_file()

    def _ensure_file(self):
        current_month = datetime.date.today().strftime("%Y-%m")
        if not os.path.exists(self.filepath):
            with open(self.filepath, "w") as f:
                json.dump({"month": current_month, "usage": {}}, f, indent=2)
        else:
            try:
                with open(self.filepath, "r") as f:
                    data = json.load(f)
                if data.get("month") != current_month:
                    with open(self.filepath, "w") as f:
                        json.dump({"month": current_month, "usage": {}}, f, indent=2)
            except (OSError, json.JSONDecodeError):
                with open(self.filepath, "w") as f:
                    json.dump({"month": current_month, "usage": {}}, f, indent=2)

    def get_available(self, provider_ids: list[str]) -> list[str]:
        """Return provider_ids that haven't exceeded the monthly limit."""
        self._ensure_file()
        with open(self.filepath, "r") as f:
            data = json.load(f)
        usage = data.get("usage", {})
        return [p for p in provider_ids if usage.get(p, 0) < self.limit]

    def increment(self, provider: str):
        self._ensure_file()
        with open(self.filepath, "r") as f:
            data = json.load(f)
        usage = data.setdefault("usage", {})
        usage[provider] = usage.get(provider, 0) + 1
        with open(self.filepath, "w") as f:
            json.dump(data, f, indent=2)


def _search_tavily(query: str, domain: str, api_key: str) -> list[str]:
    url = "https://api.tavily.com/search"
    search_query = f"site:{domain} {query}" if domain else query
    payload = json.dumps({
        "query": search_query,
        "search_depth": "advanced"
    }).encode('utf-8')
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    })
    with urllib.request.urlopen(req, timeout=15) as response:
        data = json.loads(response.read().decode('utf-8'))
        snippets = []
        for i, res in enumerate(data.get("results", [])[:8]):
            title = res.get("title", "")
            url = res.get("url", "")
            content = res.get("content", "")
            content = content.replace("\n", " ").strip()
            entry = f"  {i+1}. {title}\n     URL: {url}\n     {content[:400]}"
            snippets.append(entry)
        return snippets

def _search_exa(query: str, domain: str, api_key: str) -> list[str]:
    url = "https://api.exa.ai/search"
    search_query = f"site:{domain} {query}" if domain else query
    payload = json.dumps({
        "query": search_query,
        "type": "auto",
        "num_results": 10,
        "contents": {
            "highlights": {
                "max_characters": 4000
            }
        }
    }).encode('utf-8')
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json",
        "x-api-key": api_key,
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    })
    with urllib.request.urlopen(req, timeout=15) as response:
        data = json.loads(response.read().decode('utf-8'))
        snippets = []
        for i, res in enumerate(data.get("results", [])[:8]):
            title = res.get("title", "")
            url = res.get("url", "")
            highlights = res.get("highlights", [])
            content = highlights[0] if highlights else res.get("text", "")
            if isinstance(content, str):
                content = content.replace("\n", " ").strip()
            else:
                content = str(content)
            entry = f"  {i+1}. {title}\n     URL: {url}\n     {content[:400]}"
            snippets.append(entry)
        return snippets

def _search_linkup(query: str, domain: str, api_key: str) -> list[str]:
    url = "https://api.linkup.so/v1/search"
    search_query = f"site:{domain} {query}" if domain else query
    payload = json.dumps({
        "q": search_query,
        "depth": "standard",
        "outputType": "searchResults",
        "includeImages": False
    }).encode('utf-8')
    req = urllib.request.Request(url, data=payload, headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    })
    with urllib.request.urlopen(req, timeout=15) as response:
        data = json.loads(response.read().decode('utf-8'))
        snippets = []
        for i, res in enumerate(data.get("results", [])[:8]):
            name = res.get("name", "")
            url = res.get("url", "")
            snippet = res.get("snippet", "")
            snippet = snippet.replace("\n", " ").strip()
            entry = f"  {i+1}. {name}\n     URL: {url}\n     {snippet[:400]}"
            snippets.append(entry)
        return snippets


class SearchWebTool(Tool):
    """
    Search the web using a query.

    Uses multiple search APIs (Tavily, Exa, Linkup) with a fallback mechanism
    to handle rate limiting and token exhaustion. API keys are read from
    environment variables — add/remove keys to dynamically adjust providers.
    """

    def tool_name(self) -> str:
        return "search_web"

    def tool_description(self) -> str:
        return (
            "Search the web for information using a search query. "
            "Returns a list of web documents with title, URL, and snippet. "
            "Use this for current events, real-time data, documentation lookups, "
            "or any topic you need up-to-date information about. "
            "Automatically falls back across multiple providers (Tavily, Exa, Linkup) if limits are reached."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Query": {
                    "type": "string",
                    "description": "The search query string.",
                },
                "Domain": {
                    "type": "string",
                    "description": "Constrain search to this domain (e.g., 'stackoverflow.com').",
                },
            },
            "required": ["Query"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        query = arguments.get("Query") or arguments.get("query", "")
        domain = arguments.get("Domain") or arguments.get("domain", "")

        if not query:
            return StepResult.error_result("Query is required", StepType.SEARCH_WEB)

        # Dynamically discover providers from env vars
        all_providers = _discover_providers()
        if not all_providers:
            return StepResult.error_result(
                "No search API keys configured. Set environment variables: "
                "TAVILY_API_KEY, EXA_API_KEY, or LINKUP_API_KEY.",
                StepType.SEARCH_WEB,
            )

        tracker = APIUsageTracker()
        all_ids = [p[0] for p in all_providers]
        available_ids = tracker.get_available(all_ids)

        if not available_ids:
            return StepResult.error_result(
                f"All {len(all_providers)} search API provider(s) have reached the monthly limit ({tracker.limit}).",
                StepType.SEARCH_WEB,
            )

        # Build lookup by tracker_id
        provider_lookup = {p[0]: p for p in all_providers}

        errors = []
        for pid in available_ids:
            tracker_id, name_display, api_key, func = provider_lookup[pid]
            try:
                snippets = func(query, domain, api_key)
                if not snippets:
                    return StepResult(
                        output=f"Web search for '{query}' using {name_display}: No results found. "
                        "Try rephrasing the query, or use run_command with curl to "
                        "fetch content from a specific URL directly.",
                        step_type=StepType.SEARCH_WEB,
                    )

                urls_found = []
                for s in snippets:
                    if "URL: " in s:
                        url_part = s.split("URL: ")[1].split("\n")[0].strip()
                        urls_found.append(url_part)

                tracker.increment(tracker_id)

                return StepResult(
                    output=f"Web search results for '{query}' (via {name_display}):\n" + "\n".join(snippets),
                    step_type=StepType.SEARCH_WEB,
                    metadata={"query": query, "results": len(snippets), "urls": urls_found, "provider": name_display, "tracked_key": tracker_id},
                )
            except (OSError, subprocess.SubprocessError) as e:
                errors.append(f"{name_display} failed: {e}")
                continue

        return StepResult.error_result(
            f"Web search failed after trying all providers. Errors:\n" + "\n".join(errors),
            StepType.SEARCH_WEB,
        )

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        return await asyncio.to_thread(self.execute, arguments, context)


class ReadUrlContentTool(Tool):
    """
    Fetch and read content from a URL, converting HTML to markdown.

    Implements the core component.
    The binary converts pages into markdownChunk objects for structured output.
    """

    def tool_name(self) -> str:
        return "read_url_content"

    def tool_description(self) -> str:
        return (
            "Fetch and read the content of a URL. Returns the page content "
            "converted to clean markdown format. Useful for reading documentation, "
            "articles, API references, or any web page. The content is chunked "
            "if it exceeds the maximum size."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Url": {
                    "type": "string",
                    "description": "The URL to fetch and read content from.",
                },
            },
            "required": ["Url"],
        }

    @staticmethod
    def _html_to_markdown(html: str) -> str:
        """Convert HTML to clean markdown, preserving structure."""
        # Remove unwanted blocks
        text = re.sub(r'<script[^>]*>.*?</script>', '', html, flags=re.DOTALL)
        text = re.sub(r'<style[^>]*>.*?</style>', '', text, flags=re.DOTALL)
        text = re.sub(r'<nav[^>]*>.*?</nav>', '', text, flags=re.DOTALL)
        text = re.sub(r'<footer[^>]*>.*?</footer>', '', text, flags=re.DOTALL)
        text = re.sub(r'<!--.*?-->', '', text, flags=re.DOTALL)

        # Convert headings
        for i in range(1, 7):
            text = re.sub(rf'<h{i}[^>]*>(.*?)</h{i}>', rf'\n{"#" * i} \1\n', text, flags=re.DOTALL)

        # Convert links
        text = re.sub(r'<a[^>]*href="([^"]*?)"[^>]*>(.*?)</a>', r'[\2](\1)', text, flags=re.DOTALL)

        # Convert emphasis
        text = re.sub(r'<(strong|b)>(.*?)</\1>', r'**\2**', text, flags=re.DOTALL)
        text = re.sub(r'<(em|i)>(.*?)</\1>', r'*\2*', text, flags=re.DOTALL)

        # Convert code blocks
        text = re.sub(r'<pre[^>]*><code[^>]*>(.*?)</code></pre>', r'\n```\n\1\n```\n', text, flags=re.DOTALL)
        text = re.sub(r'<code>(.*?)</code>', r'`\1`', text, flags=re.DOTALL)

        # Convert lists
        text = re.sub(r'<li[^>]*>(.*?)</li>', r'\n- \1', text, flags=re.DOTALL)
        text = re.sub(r'<[uo]l[^>]*>', '', text)
        text = re.sub(r'</[uo]l>', '', text)

        # Convert paragraphs and line breaks
        text = re.sub(r'<br\s*/?>', '\n', text)
        text = re.sub(r'<p[^>]*>(.*?)</p>', r'\n\1\n', text, flags=re.DOTALL)
        text = re.sub(r'<div[^>]*>(.*?)</div>', r'\n\1\n', text, flags=re.DOTALL)

        # Strip remaining tags
        text = re.sub(r'<[^>]+>', '', text)

        # Decode HTML entities
        text = text.replace('&amp;', '&').replace('&lt;', '<').replace('&gt;', '>')
        text = text.replace('&quot;', '"').replace('&#39;', "'").replace('&nbsp;', ' ')

        # Clean up whitespace
        text = re.sub(r'\n{3,}', '\n\n', text)
        text = re.sub(r' {2,}', ' ', text)
        return text.strip()

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        url = arguments.get("Url") or arguments.get("url", "")
        if not url:
            return StepResult.error_result("Url is required", StepType.READ_URL_CONTENT)

        try:
            cmd = [
                "curl", "-sL", "-m", "15", "--compressed",
                "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "-H", "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8",
                url
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=20)
            # Detect charset from content-type or HTML meta, then decode
            raw = result.stdout
            content = raw.decode("utf-8", errors="replace")

            # Convert HTML to markdown (mirrors ReadUrlContentStringConverter markdownChunk)
            markdown = self._html_to_markdown(content)

            if not markdown:
                return StepResult(output=f"No content retrieved from {url}", step_type=StepType.READ_URL_CONTENT)

            # Chunk if too large (Cortex uses markdownChunk splitting)
            max_chunk = 6000
            if len(markdown) > max_chunk:
                chunks = []
                lines = markdown.split('\n')
                current_chunk = []
                current_len = 0
                for line in lines:
                    if current_len + len(line) > max_chunk and current_chunk:
                        chunks.append('\n'.join(current_chunk))
                        current_chunk = []
                        current_len = 0
                    current_chunk.append(line)
                    current_len += len(line) + 1
                if current_chunk:
                    chunks.append('\n'.join(current_chunk))

                # Return first chunk with note about remaining
                markdown = chunks[0]
                if len(chunks) > 1:
                    markdown += f"\n\n---\n*[Content chunked: showing chunk 1 of {len(chunks)}. {sum(len(c) for c in chunks[1:])} chars remaining]*"

            return StepResult(
                output=f"Content from {url}:\n\n{markdown}",
                step_type=StepType.READ_URL_CONTENT,
                metadata={"url": url, "length": len(markdown)},
            )
        except (OSError, ConnectionError, TimeoutError, ValueError) as e:
            return StepResult.error_result(f"Failed to fetch URL: {e}", StepType.READ_URL_CONTENT)

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        url = arguments.get("Url") or arguments.get("url", "")
        if not url:
            return StepResult.error_result("Url is required", StepType.READ_URL_CONTENT)

        try:
            proc = await asyncio.create_subprocess_exec(
                "curl",
                "-sL",
                "-m", "15",
                "--compressed",
                "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "-H", "Accept: text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "-H", "Accept-Language: zh-CN,zh;q=0.9,en;q=0.8",
                url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
            content = stdout.decode("utf-8", errors="replace")

            markdown = self._html_to_markdown(content)
            if not markdown:
                return StepResult(
                    output=f"No content retrieved from {url}",
                    step_type=StepType.READ_URL_CONTENT,
                )

            max_chunk = 6000
            if len(markdown) > max_chunk:
                chunks = []
                lines = markdown.split("\n")
                current_chunk = []
                current_len = 0
                for line in lines:
                    if current_len + len(line) > max_chunk and current_chunk:
                        chunks.append("\n".join(current_chunk))
                        current_chunk = []
                        current_len = 0
                    current_chunk.append(line)
                    current_len += len(line) + 1
                if current_chunk:
                    chunks.append("\n".join(current_chunk))

                markdown = chunks[0]
                if len(chunks) > 1:
                    markdown += (
                        f"\n\n---\n*[Content chunked: showing chunk 1 of {len(chunks)}. "
                        f"{sum(len(c) for c in chunks[1:])} chars remaining]*"
                    )

            return StepResult(
                output=f"Content from {url}:\n\n{markdown}",
                step_type=StepType.READ_URL_CONTENT,
                metadata={"url": url, "length": len(markdown)},
            )
        except (OSError, ConnectionError, TimeoutError, ValueError) as e:
            return StepResult.error_result(
                f"Failed to fetch URL: {e}", StepType.READ_URL_CONTENT
            )


class ReadTerminalTool(Tool):
    """
    Read output from a terminal / background command.

    Implements the core component.
    Uses _BackgroundCommand from command_tools for real output capture.
    """

    def tool_name(self) -> str:
        return "read_terminal"

    def tool_description(self) -> str:
        return (
            "Read the current output of a background terminal/command. "
            "Returns actual stdout/stderr content, status, and elapsed time."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "ProcessID": {
                    "type": "string",
                    "description": "Process ID or command ID of the terminal to read.",
                },
                "MaxChars": {
                    "type": "integer",
                    "description": "Max output characters (default 5000).",
                    "default": 5000,
                },
            },
            "required": ["ProcessID"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        pid = arguments.get("ProcessID", "")
        max_chars = arguments.get("MaxChars", 5000)

        if not pid:
            return StepResult.error_result("ProcessID is required", StepType.READ_TERMINAL)

        # ── Check StatefulTerminal (PTY) first ──
        terminal = getattr(context, "shared_terminal", None)
        if terminal and terminal.id == pid:
            exit_code, output, elapsed = terminal.check_status(max_chars=max_chars)
            status = "done" if exit_code is not None else "running"
            return StepResult(
                output=f"Terminal {pid}: status={status}, elapsed={elapsed:.1f}s\nOutput:\n{output}",
                step_type=StepType.READ_TERMINAL,
                metadata={"command_id": pid, "status": status},
            )

        # ── Fallback: legacy background commands ──
        from cortex.tools.command_tools import _background_commands
        bg_cmd = _background_commands.get(pid)
        if bg_cmd:
            status = "done" if bg_cmd.is_done else "running"
            output = bg_cmd.get_output(max_chars=max_chars)
            return StepResult(
                output=f"Terminal {pid}: status={status}, elapsed={bg_cmd.elapsed:.1f}s\nOutput:\n{output}",
                step_type=StepType.READ_TERMINAL,
                metadata={"command_id": pid, "status": status},
            )

        # Fallback to context metadata
        cmd_info = context.running_commands.get(pid)
        if cmd_info:
            elapsed = import_time() - cmd_info.get('start_time', 0)
            return StepResult(
                output=f"Terminal {pid}: status={cmd_info.get('status', 'unknown')}, elapsed={elapsed:.1f}s, command={cmd_info.get('command', '')}",
                step_type=StepType.READ_TERMINAL,
            )

        return StepResult.error_result(f"Terminal/process {pid} not found", StepType.READ_TERMINAL)

    async def async_execute(
        self, arguments: dict[str, Any], context: ExecutionContext
    ) -> StepResult:
        pid = arguments.get("ProcessID", "")
        max_chars = arguments.get("MaxChars", 5000)

        if not pid:
            return StepResult.error_result("ProcessID is required", StepType.READ_TERMINAL)

        terminal = getattr(context, "shared_terminal", None)
        if terminal and terminal.id == pid:
            exit_code, output, elapsed = await terminal.check_status_async(
                max_chars=max_chars
            )
            status = "done" if exit_code is not None else "running"
            return StepResult(
                output=f"Terminal {pid}: status={status}, elapsed={elapsed:.1f}s\nOutput:\n{output}",
                step_type=StepType.READ_TERMINAL,
                metadata={"command_id": pid, "status": status},
            )

        return await asyncio.to_thread(self.execute, arguments, context)


def import_time():
    import time
    return time.time()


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
                cmd = ["grep", "-rn", "--include=*.py", "--include=*.js",
                       "--include=*.ts", "--include=*.go", "--include=*.rs",
                       "--include=*.java", "--include=*.c", "--include=*.cpp",
                       "-m", "5", pattern, search_dir]
                result = subprocess.run(cmd, capture_output=True, text=True, timeout=10)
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


class CompileTool(Tool):
    """
    Run a linter or compiler check.

    Implements the core component.
    """

    def tool_name(self) -> str:
        return "compile"

    def tool_description(self) -> str:
        return (
            "Run a compile or lint check on a file. "
            "Supports Python (pylint/pyflakes), JavaScript/TypeScript (tsc), and more."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "FilePath": {
                    "type": "string",
                    "description": "Absolute path to the file to check.",
                },
                "Language": {
                    "type": "string",
                    "description": "Language (python, javascript, typescript, go, rust).",
                    "default": "python",
                },
            },
            "required": ["FilePath"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        filepath = arguments.get("FilePath", "")
        lang = arguments.get("Language", "python").lower()

        if not filepath or not os.path.exists(filepath):
            return StepResult.error_result(f"File not found: {filepath}")

        lint_commands = {
            "python": ["python3", "-m", "py_compile", filepath],
            "javascript": ["node", "--check", filepath],
            "typescript": ["npx", "tsc", "--noEmit", filepath],
            "go": ["go", "vet", filepath],
        }

        cmd = lint_commands.get(lang)
        if not cmd:
            return StepResult(output=f"No linter configured for {lang}", step_type=StepType.FIND_CODE_CONTEXT)

        try:
            result = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            if result.returncode == 0:
                return StepResult(
                    output=f"Compile check passed for {filepath}",
                    step_type=StepType.FIND_CODE_CONTEXT,
                )
            else:
                errors = result.stderr or result.stdout
                return StepResult(
                    output=f"Compile errors in {filepath}:\n{errors[:2000]}",
                    success=False,
                    step_type=StepType.FIND_CODE_CONTEXT,
                )
        except FileNotFoundError:
            return StepResult(output=f"Linter for {lang} not installed", step_type=StepType.FIND_CODE_CONTEXT)
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Compile check failed: {e}")


class GitCommitTool(Tool):
    """
    Create a git commit.

    Implements the core component.
    """

    def tool_name(self) -> str:
        return "git_commit"

    def tool_description(self) -> str:
        return (
            "Stage and commit changes to git. "
            "Optionally specify files to stage, or stage all changes."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Message": {
                    "type": "string",
                    "description": "Commit message.",
                },
                "Files": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional list of files to stage. If empty, stages all.",
                },
                "Cwd": {
                    "type": "string",
                    "description": "Repository working directory.",
                },
            },
            "required": ["Message", "Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        message = arguments.get("Message", "")
        files = arguments.get("Files", [])
        cwd = arguments.get("Cwd", "")

        if not message:
            return StepResult.error_result("Commit message is required")
        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid Cwd: {cwd}")

        try:
            # Stage files
            if files:
                for f in files:
                    subprocess.run(["git", "add", f], cwd=cwd, capture_output=True, check=True)
            else:
                subprocess.run(["git", "add", "-A"], cwd=cwd, capture_output=True, check=True)

            # Commit
            result = subprocess.run(
                ["git", "commit", "-m", message],
                cwd=cwd, capture_output=True, text=True
            )
            output = result.stdout + result.stderr
            return StepResult(
                output=f"Git commit result:\n{output}",
                success=result.returncode == 0,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Git commit failed: {e}")


class LintDiffTool(Tool):
    """
    Show lint diff — difference in lint warnings before/after changes.

    Implements the core component.
    """

    def tool_name(self) -> str:
        return "lint_diff"

    def tool_description(self) -> str:
        return "Show the git diff of recent changes, useful for reviewing what has been modified."

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Cwd": {
                    "type": "string",
                    "description": "Repository working directory.",
                },
                "FilePath": {
                    "type": "string",
                    "description": "Optional specific file to diff.",
                },
            },
            "required": ["Cwd"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        cwd = arguments.get("Cwd", "")
        filepath = arguments.get("FilePath", "")

        if not cwd or not os.path.isdir(cwd):
            return StepResult.error_result(f"Invalid Cwd: {cwd}")

        try:
            cmd = ["git", "diff", "--stat"]
            if filepath:
                cmd.append(filepath)
            result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=10)

            cmd_full = ["git", "diff"]
            if filepath:
                cmd_full.append(filepath)
            result_full = subprocess.run(cmd_full, cwd=cwd, capture_output=True, text=True, timeout=10)

            diff = result_full.stdout
            if len(diff) > 3000:
                diff = diff[:3000] + f"\n...[{len(diff)-3000} chars truncated]"

            return StepResult(
                output=f"Git diff:\n{result.stdout}\n{diff}" if diff else "No changes detected.",
            )
        except (OSError, subprocess.SubprocessError) as e:
            return StepResult.error_result(f"Diff failed: {e}")
