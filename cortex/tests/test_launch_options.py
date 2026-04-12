import os
import pytest
import pytest_asyncio
from cortex.tools.universal_browser_tools import BrowserManager

@pytest_asyncio.fixture(autouse=True)
async def cleanup_browser():
    yield
    manager = await BrowserManager.get_instance()
    await manager.close()
    BrowserManager._instance = None

@pytest.mark.asyncio
async def test_launch_headless_by_default():
    # Make sure env var isn't forcing visual
    os.environ.pop("CORTEX_HEADLESS", None)
    
    manager = await BrowserManager.get_instance()
    page = await manager.get_active_page()
    
    assert manager.context is not None
    await page.goto("about:blank")
    
    # In Playwright, if headless without extra args, navigator.webdriver is usually true.
    # Stealth mode should hide it! Let's assert stealth mode is working.
    webdriver = await page.evaluate("() => navigator.webdriver")
    # Stealth mode plugin in stealth_sync sets webdriver to false or undefined
    assert webdriver in (False, None), "Webdriver flag was not masked by stealth plugin!"

@pytest.mark.asyncio
async def test_launch_with_custom_user_agent():
    # Force fresh instance
    BrowserManager._instance = None
    manager = await BrowserManager.get_instance()
    page = await manager.get_active_page()
    
    ua = await page.evaluate("() => navigator.userAgent")
    assert "Chrome" in ua or "Macintosh" in ua, "User Agent should look like a standard desktop browser"
