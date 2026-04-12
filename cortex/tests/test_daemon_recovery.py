import asyncio
import os
import signal
import subprocess
import time
import pytest
from playwright.async_api import async_playwright

from cortex.browser_manager import BrowserManager

@pytest.mark.asyncio
async def test_daemon_recovery():
    """
    Test that the Chromium daemon outlives the Python process.
    We simulate this by verifying that `BrowserManager` can reconnect to an existing CDP port
    without launching a new Chromium process if one is already alive.
    """
    # 1. Start BrowserManager
    manager1 = await BrowserManager.get_instance()
    page1 = await manager1.get_active_page()
    await page1.goto("data:text/html,<h1>Alive</h1>")
    assert await page1.title() == "" # default data uri title
    
    # Simulate closing playwright connection but NOT the browser daemon
    # We do a 'soft close' that only disconnects
    await manager1.browser.close()
    await manager1.playwright.stop()
    BrowserManager._instance = None
    
    # Wait a bit
    await asyncio.sleep(1)
    
    # 2. Restart BrowserManager (simulate python crash & restart)
    manager2 = await BrowserManager.get_instance()
    
    # Ensure it connected to the existing browser by checking total contexts/pages
    # The original page1 should still exist in the context
    context = manager2.browser.contexts[0]
    pages = context.pages
    
    # We expect that the page we navigated to is still alive in the browser
    found = False
    for p in pages:
        try:
            content = await p.content()
            if "<h1>Alive</h1>" in content:
                found = True
                break
        except Exception:
            pass
            
    assert found, "The original page was not found in the reconnected session!"
    
    # Clean up (actually close the browser this time to reset test environment)
    # playwright's browser.close() just disconnects from CDP. 
    # To truly kill it we'd need to close all pages or kill the PID.
    for p in pages:
        await p.close()
    
