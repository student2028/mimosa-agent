"""Web and search tools."""

from __future__ import annotations

import asyncio
import datetime
import json
import os
import subprocess
import urllib.error
import urllib.request
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool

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

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        url = arguments.get("Url") or arguments.get("url", "")
        if not url:
            return StepResult.error_result("Url is required", StepType.READ_URL_CONTENT)

        try:
            jina_url = f"https://r.jina.ai/{url}"
            cmd = [
                "curl", "-sL", "-m", "15", "--compressed",
                "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "-H", "X-Return-Format: markdown",
                jina_url
            ]
            result = subprocess.run(cmd, capture_output=True, timeout=20)
            raw = result.stdout
            markdown = raw.decode("utf-8", errors="replace")

            if not markdown or result.returncode != 0:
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
            jina_url = f"https://r.jina.ai/{url}"
            proc = await asyncio.create_subprocess_exec(
                "curl",
                "-sL",
                "-m", "15",
                "--compressed",
                "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                "-H", "X-Return-Format: markdown",
                jina_url,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            stdout, _stderr = await asyncio.wait_for(proc.communicate(), timeout=20)
            markdown = stdout.decode("utf-8", errors="replace")

            if not markdown or proc.returncode != 0:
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


TOOLS = [
    SearchWebTool(),
    ReadUrlContentTool(),
]
