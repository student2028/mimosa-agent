#!/usr/bin/env python3
"""
Export Chrome cookies to JSON for CORTEX_IMPORT_COOKIES_JSON (e.g. Mac → Linux server).

1. On your Mac, log in to xiaohongshu.com in Chrome (and creator.xiaohongshu.com if needed).
2. Quit Chrome (recommended so the Cookies SQLite DB is not locked).
3. Run from repo root::

     python scripts/export_cortex_cookies.py -o ~/.cortex/xhs_cookies.json

4. Copy to the server (scp) and chmod 600 the file.
5. On the server .env::

     CORTEX_IMPORT_COOKIES_JSON=/home/your-user/.cortex/xhs_cookies.json

Cookies expire; re-export when login sessions break.
"""

from __future__ import annotations

import argparse
import json
import os
import sys

# Repo root on sys.path
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from cortex.cookie_import import chrome_profile_cookie_db_paths, collect_cookies_from_chrome


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "-o",
        "--output",
        default="cortex_exported_cookies.json",
        help="Output JSON path (default: ./cortex_exported_cookies.json)",
    )
    p.add_argument(
        "--domains",
        nargs="+",
        default=["xiaohongshu.com"],
        help="Cookie domain filters for browser_cookie3 (default: xiaohongshu.com only)",
    )
    p.add_argument(
        "--list-profiles",
        action="store_true",
        help="Print Chrome Cookie DB paths and exit",
    )
    args = p.parse_args()

    paths = chrome_profile_cookie_db_paths()
    if args.list_profiles:
        for x in paths:
            print(x)
        return 0
    if not paths:
        print("No Chrome Cookies database found. Install Chrome and log in first.", file=sys.stderr)
        return 1

    cookies = collect_cookies_from_chrome(args.domains)
    if not cookies:
        print(
            "No cookies matched. Check --domains, ensure you're logged in in Chrome, "
            "and try quitting Chrome before export.",
            file=sys.stderr,
        )
        return 1

    out = os.path.expanduser(args.output)
    os.makedirs(os.path.dirname(out) or ".", exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(cookies, f, indent=2)
    try:
        os.chmod(out, 0o600)
    except OSError:
        pass
    print(f"Wrote {len(cookies)} cookies to {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
