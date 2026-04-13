import asyncio
import logging
import os
import re
import subprocess
import time
import urllib.request
from typing import Optional
from playwright.async_api import async_playwright, Playwright, Browser, BrowserContext, Page, Locator
from playwright_stealth import Stealth

from cortex.cookie_import import collect_cookies_from_chrome, load_cookies_json_file

logger = logging.getLogger(__name__)


def _resolve_chrome_executable(playwright: Playwright) -> str:
    """
    Pick a Chrome/Chromium binary for the detached CDP subprocess.

    On Linux servers, ``chromium`` is often not on PATH while Playwright's
    ``playwright install chromium`` browser exists under ~/.cache/ms-playwright/.
    """
    raw = os.environ.get("CHROME_PATH", "").strip()
    if raw:
        if os.path.isfile(raw):
            return raw
        logger.warning("CHROME_PATH is set but not a file (%s); using auto-detect", raw)

    default_mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    if os.path.isfile(default_mac):
        return default_mac

    pw_exe = getattr(playwright.chromium, "executable_path", None)
    if pw_exe and os.path.isfile(pw_exe):
        return pw_exe

    for candidate in (
        "/usr/bin/google-chrome-stable",
        "/usr/bin/google-chrome",
        "/snap/bin/chromium",
        "/usr/bin/chromium",
        "/usr/bin/chromium-browser",
    ):
        if os.path.isfile(candidate):
            return candidate

    return "chromium"


def _chrome_extra_args() -> list[str]:
    """Flags often required on Linux cloud VMs (Docker/root/missing user namespaces)."""
    extra: list[str] = []
    env = os.environ.get("PLAYWRIGHT_NO_SANDBOX", "").strip().lower()
    want = env in ("1", "true", "yes", "on")
    try:
        if os.geteuid() == 0:
            want = True
    except AttributeError:
        pass
    if want:
        extra.extend(["--no-sandbox", "--disable-setuid-sandbox"])
    return extra


class BrowserManager:
    """
    Singleton manager for a persistent Headless Chromium browser.

    Maintains a persistent browser context with optional local cookie import,
    plus a stateful active page for sequential multi-step browser interactions.

    The active_page pattern enables the universal browser toolset:
      1. Agent calls browser_navigate → sets active_page
      2. Agent calls browser_snapshot → reads active_page, returns ARIA tree + refs
      3. Agent calls browser_click(ref=e3) → resolves ref via ref_map → clicks
    """
    _instance: Optional["BrowserManager"] = None
    _lock: Optional[asyncio.Lock] = None
    
    def __init__(self):
        self.playwright: Optional[Playwright] = None
        self.browser: Optional[Browser] = None
        self.context: Optional[BrowserContext] = None

        # ── Active page state for universal browser tools ──
        self._pages: list[Page] = []
        self._downloads: list[str] = []
        self._active_page: Optional[Page] = None
        self._ref_map: dict = {}          # {ref_id: RefInfo} from last snapshot
        self._last_snapshot: str = ""     # Last snapshot text (for diff)
    @classmethod
    async def get_instance(cls) -> "BrowserManager":
        if cls._lock is None:
            cls._lock = asyncio.Lock()
        async with cls._lock:
            # Check connection health to auto-recover if browser was killed
            if cls._instance is not None:
                healthy = False
                try:
                    if cls._instance.browser and cls._instance.browser.is_connected():
                        healthy = True
                except Exception:
                    pass
                
                if not healthy:
                    logger.warning("BrowserManager lost CDP connection. Recreating instance...")
                    try:
                        if cls._instance.playwright:
                            await cls._instance.playwright.stop()
                    except Exception:
                        pass
                    cls._instance = None

            if cls._instance is None:
                cls._instance = cls()
                await cls._instance.start()
            return cls._instance

    async def start(self):
        """Starts the playwright engine, launches browser and context via CDP."""
        headless_env = os.environ.get("PLAYWRIGHT_HEADLESS", "true").strip().lower()
        is_headless = headless_env in ("1", "true", "yes", "on")

        try:
            self.playwright = await async_playwright().start()
            
            # Keep browser state in a persistent profile directory.
            profile_dir = os.environ.get("CORTEX_PROFILE_DIR", os.path.expanduser("~/.cortex/playwright_profile"))
            os.makedirs(profile_dir, exist_ok=True)
            
            cdp_port = 9222
            cdp_url = f"http://localhost:{cdp_port}"
            
            # Reuse an existing CDP endpoint when available.
            cdp_alive = False
            try:
                urllib.request.urlopen(f"{cdp_url}/json/version", timeout=1)
                cdp_alive = True
            except Exception:
                pass
                
            if not cdp_alive:
                chrome_exec = _resolve_chrome_executable(self.playwright)
                logger.info(
                    "No active Chrome CDP session found. Spawning detached Chromium: %s",
                    chrome_exec,
                )
                cmd = [
                    chrome_exec,
                    f"--remote-debugging-port={cdp_port}",
                    f"--user-data-dir={profile_dir}",
                    "--disable-blink-features=AutomationControlled",
                    "--disable-dev-shm-usage",
                    "--test-type",
                    "--no-first-run",
                    "--no-default-browser-check",
                    *_chrome_extra_args(),
                ]
                if is_headless:
                    cmd.extend(["--headless=new", "--window-size=1280,800"])
                else:
                    cmd.extend(["--window-position=0,0", "--window-size=1280,800"])

                subprocess.Popen(
                    cmd,
                    start_new_session=True,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                )
                
                # Wait for CDP to boot
                for _ in range(20):
                    try:
                        urllib.request.urlopen(f"{cdp_url}/json/version", timeout=1)
                        cdp_alive = True
                        break
                    except Exception:
                        time.sleep(0.5)
                        
                if not cdp_alive:
                    raise RuntimeError(
                        "Failed to start detached Chromium process via CDP. "
                        "Try: `playwright install chromium`, or set CHROME_PATH to your Chrome/Chromium binary. "
                        "On Linux cloud VMs also try PLAYWRIGHT_NO_SANDBOX=1."
                    )
            else:
                logger.info(f"Reattached to existing Chromium process on port {cdp_port}")

            # Connect via CDP
            self.browser = await self.playwright.chromium.connect_over_cdp(cdp_url)
            self.context = self.browser.contexts[0] if self.browser.contexts else await self.browser.new_context()
            
            # Grant common browser permissions up front to reduce automation prompts.
            permissions = [
                'geolocation', 'microphone', 'camera', 'notifications', 
                'midi', 'midi-sysex', 'background-sync', 
                'clipboard-read', 'clipboard-write', 'payment-handler'
            ]
            await self.context.grant_permissions(permissions)
            
            logger.info(f"Persistent Playwright CDP connection started (headless={is_headless}).")
            
            # Set up tab and download tracking.
            self.context.on("page", self._on_new_page)
            for page in self.context.pages:
                self._on_new_page(page)
            
            # Optionally import cookies: macOS/Linux Chrome DB, and/or JSON (for server sync).
            if os.environ.get("CORTEX_IMPORT_CHROME_COOKIES") == "1":
                await self._inject_local_cookies()
            json_path = os.environ.get("CORTEX_IMPORT_COOKIES_JSON", "").strip()
            if json_path:
                await self._inject_cookies_from_json(json_path)

        except Exception as e:
            logger.error(f"Failed to start Playwright: {e}")
            raise

    async def _inject_local_cookies(self):
        """Load selected cookies from local Chrome profiles into the browser context."""
        targets = ["google.com", "xiaohongshu.com"]
        imported = collect_cookies_from_chrome(targets)
        if not imported:
            logger.warning(
                "CORTEX_IMPORT_CHROME_COOKIES=1 but no cookies were read from Chrome profiles "
                "(quit Chrome and retry, or use scripts/export_cortex_cookies.py + CORTEX_IMPORT_COOKIES_JSON)."
            )
            return
        try:
            await self.context.add_cookies(imported)
            logger.info(
                "Imported %s cookies from local Chrome profiles for targets: %s",
                len(imported),
                targets,
            )
        except Exception as e:
            logger.warning("Failed to inject local cookies: %s", e)

    async def _inject_cookies_from_json(self, path: str):
        """Load Playwright cookie JSON exported on another machine (e.g. Mac → Linux server)."""
        expanded = os.path.expanduser(path)
        if not os.path.isfile(expanded):
            logger.warning("CORTEX_IMPORT_COOKIES_JSON is set but file not found: %s", expanded)
            return
        try:
            cookies = load_cookies_json_file(expanded)
        except Exception as e:
            logger.warning("Failed to parse cookie JSON %s: %s", expanded, e)
            return
        if not cookies:
            logger.warning("Cookie JSON contained no valid entries: %s", expanded)
            return
        try:
            await self.context.add_cookies(cookies)
            logger.info("Imported %s cookies from JSON file %s", len(cookies), expanded)
        except Exception as e:
            logger.warning("Failed to inject cookies from JSON: %s", e)

    def _on_new_page(self, page: Page):
        if page not in self._pages:
            self._pages.append(page)
            
            # Handle downloads automatically
            page.on("download", self._on_download)
            page.on("close", lambda p: self._on_page_close(p))
            
            # Automatically switch active page to newly spawned tabs/popups
            self._active_page = page
            # Check URL safely as it might be 'about:blank' at first
            logger.info(f"New page tracked. Active page switched.")

    def _on_page_close(self, page: Page):
        if page in self._pages:
            self._pages.remove(page)
            if self._active_page == page:
                if self._pages:
                    self._active_page = self._pages[-1]
                else:
                    self._active_page = None
        logger.info(f"Page closed. Remaining pages: {len(self._pages)}")

    async def _on_download(self, download):
        try:
            dl_dir = os.path.expanduser("~/.cortex/downloads")
            os.makedirs(dl_dir, exist_ok=True)
            filename = download.suggested_filename
            path = os.path.join(dl_dir, filename)
            await download.save_as(path)
            self._downloads.append(path)
            logger.info(f"📥 File downloaded to: {path}")
        except Exception as e:
            logger.error(f"Download failed: {e}")

    @property
    def recent_downloads(self) -> list[str]:
        return self._downloads

    @property
    def pages(self) -> list[Page]:
        return self._pages

    # ── Active Page Management ─────────────────────────────────────────

    async def get_active_page(self) -> Page:
        """
        Get or create the persistent active page for universal browser tools.

        Unlike new_page() which creates ephemeral pages, the active page persists
        across tool calls, enabling sequential workflows:
          navigate → snapshot → click → fill → submit

        Returns:
            The active Page instance (creates one if needed)
        """
        if self._active_page is not None and not self._active_page.is_closed():
            return self._active_page

        if self._pages and not self._pages[-1].is_closed():
            self._active_page = self._pages[-1]
            return self._active_page

        # Create a new active page
        new_page_instance = await self.new_page()
        # _on_new_page is called via context.on('page'), which sets self._active_page
        # But for direct new_page() calls, ensure we return the right one
        return self._active_page or new_page_instance

    async def set_active_page(self, page: Page):
        """Set the active page (e.g., when switching tabs)."""
        self._active_page = page

    # ── Snapshot & Ref System ──────────────────────────────────────────

    async def get_snapshot(self, **kwargs) -> "SnapshotResult":
        """
        Take an enhanced snapshot of the active page.

        Caches the ref_map and snapshot text for subsequent tool calls.

        Args:
            **kwargs: Passed to get_enhanced_snapshot()
                - interactive_only: bool
                - cursor: bool (detect cursor:pointer elements)
                - max_depth: int
                - compact: bool
                - selector: str

        Returns:
            SnapshotResult with .tree, .refs, .stats
        """
        from cortex.browser_snapshot import get_enhanced_snapshot

        page = await self.get_active_page()
        result = await get_enhanced_snapshot(page, **kwargs)

        # Cache for subsequent tool calls
        self._ref_map = result.refs
        self._last_snapshot = result.tree

        return result

    async def get_text(self, selector: str | None = None) -> str:
        """
        Fast-path extraction of purely readable text without building the ARIA snapshot tree.
        Strips invisible elements perfectly. Very token efficient.
        """
        page = await self.get_active_page()
        try:
            if selector:
                return await page.locator(selector).inner_text()
            else:
                return await page.evaluate("document.body.innerText")
        except Exception as e:
            logger.warning(f"Fast text extraction failed: {e}")
            return ""

    @property
    def last_snapshot(self) -> str:
        """Last snapshot text (for diff operations)."""
        return self._last_snapshot

    @property
    def ref_map(self) -> dict:
        """Current ref map from last snapshot."""
        return self._ref_map

    # ── Locator Resolution ─────────────────────────────────────────────

    def get_locator(self, ref_or_selector: str, page: Page = None) -> Locator:
        """
        Unified locator resolution: ref → locator OR CSS selector → locator.

        This is the core of the ref system. The Agent can pass either:
          - A ref like "e3" or "@e3" → resolved via cached ref_map
          - A CSS selector like "#login-btn" → used directly

        Args:
            ref_or_selector: Either a ref ID (e1, @e1, ref=e1) or CSS selector
            page: Page to create locator on (defaults to active page sync getter)

        Returns:
            Playwright Locator

        Raises:
            ValueError if ref not found in ref_map
        """
        if page is None:
            # We need the page but can't await here — caller must provide it
            # or use get_locator_async
            raise ValueError("Page must be provided for sync get_locator. Use get_locator_async instead.")

        # Parse ref
        ref = self._parse_ref(ref_or_selector)
        if ref:
            return self._resolve_ref_to_locator(ref, page)

        # Treat as CSS selector
        return page.locator(ref_or_selector)

    async def get_locator_async(self, ref_or_selector: str) -> Locator:
        """
        Async version of get_locator that automatically uses the active page.

        Args:
            ref_or_selector: Either a ref ID (e1, @e1, ref=e1) or CSS selector

        Returns:
            Playwright Locator
        """
        page = await self.get_active_page()
        ref = self._parse_ref(ref_or_selector)
        if ref:
            return self._resolve_ref_to_locator(ref, page)
        return page.locator(ref_or_selector)

    def _parse_ref(self, raw: str) -> str | None:
        """Parse a ref from various formats: 'e1', '@e1', 'ref=e1'."""
        raw = raw.strip()
        if raw.startswith("@"):
            raw = raw[1:]
        elif raw.startswith("ref="):
            raw = raw[4:]
        return raw if re.match(r'^e\d+$', raw) else None

    def _resolve_ref_to_locator(self, ref: str, page: Page) -> Locator:
        """
        Resolve a ref ID to a Playwright Locator using the cached ref_map.

        For ARIA-based refs: uses page.getByRole() with exact matching + nth disambiguation.
        For cursor-interactive refs: uses the stored CSS selector directly.
        """
        from cortex.browser_snapshot import RefInfo

        ref_data = self._ref_map.get(ref)
        if ref_data is None:
            raise ValueError(
                f'Ref "{ref}" not found. The page may have changed since the last snapshot. '
                f'Run browser_snapshot to get fresh refs.'
            )

        # Handle frame targeting
        frame_idx = ref_data.frame_idx if isinstance(ref_data, RefInfo) else ref_data.get("frame_idx", 0)
        target = page.frames[frame_idx] if hasattr(ref_data, "frame_idx") and frame_idx < len(page.frames) else page.main_frame

        # Cursor-interactive elements use CSS selector directly
        if isinstance(ref_data, RefInfo) and ref_data.is_cursor_interactive:
            if ref_data.selector:
                return target.locator(ref_data.selector)
            raise ValueError(f'Ref "{ref}" is a cursor-interactive element but has no CSS selector.')

        # Standard ARIA-based resolution
        role = ref_data.role if isinstance(ref_data, RefInfo) else ref_data.get("role", "")
        name = ref_data.name if isinstance(ref_data, RefInfo) else ref_data.get("name", "")
        nth = ref_data.nth if isinstance(ref_data, RefInfo) else ref_data.get("nth")

        if name:
            locator = target.get_by_role(role, name=name, exact=True)
        else:
            # Playwright's get_by_role(name="") matches everything, not just empty names!
            # To strictly match an element with no accessible name, we use internal:role
            locator = target.locator(f'internal:role={role}[name=""]')

        if nth is not None:
            locator = locator.nth(nth)

        return locator

    def is_ref(self, value: str) -> bool:
        """Check if a string looks like a ref."""
        return self._parse_ref(value) is not None

    # ── Legacy API (ephemeral pages) ───────────────────────────────────

    async def new_page(self) -> Page:
        """Returns a new stealth page from the persistent context."""
        if not self.context:
            raise RuntimeError("Browser context is not initialized. Did start() fail?")
            
        page = await self.context.new_page()
        # Apply stealth to evade basic bot detection
        await Stealth().apply_stealth_async(page)
        return page
        
    async def close(self):
        """Gracefully shutdown all browser resources."""
        self._active_page = None
        self._ref_map = {}
        self._last_snapshot = ""
        if self.context:
            await self.context.close()
        if self.browser:
            await self.browser.close()
        if self.playwright:
            await self.playwright.stop()
        BrowserManager._instance = None
        logger.info("Playwright shutdown complete.")
