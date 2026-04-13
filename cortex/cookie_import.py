"""
Chrome → Playwright cookie helpers (local profile + JSON file for server sync).

Use :func:`collect_cookies_from_chrome` on a machine where Chrome is logged in,
write JSON, copy to the server, set ``CORTEX_IMPORT_COOKIES_JSON`` there.
"""

from __future__ import annotations

import getpass
import glob
import json
import logging
import os
from typing import Any, Iterable, Sequence

logger = logging.getLogger(__name__)


def chrome_profile_cookie_db_paths() -> list[str]:
    """Typical Chrome `Cookies` SQLite paths (macOS + Linux)."""
    candidates: list[str] = []
    candidates.extend(
        glob.glob(os.path.expanduser("~/Library/Application Support/Google/Chrome/*/Cookies"))
    )
    user = getpass.getuser()
    candidates.extend(glob.glob(f"/Users/{user}/Library/Application Support/Google/Chrome/*/Cookies"))
    candidates.extend(glob.glob(os.path.expanduser("~/.config/google-chrome/*/Cookies")))
    candidates.extend(glob.glob(os.path.expanduser("~/.config/chromium/*/Cookies")))
    # Stable dedupe preserving order
    seen: set[str] = set()
    out: list[str] = []
    for p in candidates:
        if p not in seen and os.path.isfile(p):
            seen.add(p)
            out.append(p)
    return out


def _bc3_cookie_to_playwright(c: Any) -> dict[str, Any]:
    d: dict[str, Any] = {
        "name": c.name,
        "value": c.value,
        "domain": c.domain,
        "path": c.path or "/",
        "secure": bool(c.secure),
    }
    if c.expires:
        d["expires"] = float(c.expires)
    rest = getattr(c, "rest", None)
    if isinstance(rest, dict) and rest.get("HttpOnly"):
        d["httpOnly"] = True
    return d


def collect_cookies_from_chrome(
    domain_suffixes: Sequence[str],
    cookie_db_paths: Iterable[str] | None = None,
) -> list[dict[str, Any]]:
    """
    Read cookies from Chrome profile SQLite DBs via browser_cookie3.

    ``domain_suffixes`` are passed to browser_cookie3.chrome(domain_name=...),
    e.g. ``("xiaohongshu.com",)`` matches ``www.xiaohongshu.com`` and
    ``creator.xiaohongshu.com``.
    """
    import browser_cookie3

    paths = list(cookie_db_paths) if cookie_db_paths is not None else chrome_profile_cookie_db_paths()
    if not paths:
        logger.warning("No Chrome Cookies database found under known paths.")
        return []

    imported: list[dict[str, Any]] = []
    for path in paths:
        for suffix in domain_suffixes:
            try:
                cj = browser_cookie3.chrome(cookie_file=path, domain_name=suffix)
                for c in cj:
                    imported.append(_bc3_cookie_to_playwright(c))
            except Exception as e:
                logger.debug("Could not read cookies from %s (%s): %s", path, suffix, e)

    return dedupe_cookies(imported)


def dedupe_cookies(cookies: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Last write wins by (domain, name)."""
    unique: dict[str, dict[str, Any]] = {}
    for c in cookies:
        key = f"{c.get('domain', '')}_{c.get('name', '')}"
        unique[key] = c
    return list(unique.values())


def load_cookies_json_file(path: str) -> list[dict[str, Any]]:
    """Load Playwright-shaped cookie list from JSON (list of objects)."""
    path = os.path.expanduser(path)
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    if not isinstance(data, list):
        raise ValueError("Cookie JSON must be a JSON array of cookie objects")
    out: list[dict[str, Any]] = []
    for item in data:
        if isinstance(item, dict) and "name" in item and "value" in item:
            out.append(item)
    return out
