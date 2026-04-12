import os
import pytest
import pytest_asyncio
from cortex.tools.universal_browser_tools import BrowserManager, BrowserSnapshotTool, BrowserNavigateTool
from cortex.tools.base import ExecutionContext

FIXTURE_PATH = f"file://{os.path.abspath(os.path.join(os.path.dirname(__file__), 'fixtures', 'buggy-app.html'))}"

@pytest_asyncio.fixture(autouse=True)
async def load_fixture():
    # Force headless and isolated profile
    os.environ["CORTEX_HEADLESS"] = "true"
    os.environ["CORTEX_PROFILE_DIR"] = "/tmp/cortex_pytest_profile"
    
    ctx = ExecutionContext()
    nav_tool = BrowserNavigateTool()
    await nav_tool.async_execute({"url": FIXTURE_PATH}, ctx)
    yield
    manager = await BrowserManager.get_instance()
    await manager.close()

@pytest.mark.asyncio
async def test_snapshot_extracts_iframes():
    ctx = ExecutionContext()
    snap_tool = BrowserSnapshotTool()
    
    # Take a full snapshot
    res = await snap_tool.async_execute({"interactive_only": False}, ctx)
    tree = res.output

    # Should contain main frame elements
    assert "macOS" in tree
    
    # Should contain the iframe's content with proper ref prefixing or structural notice
    assert "IFrame" in tree
    assert "IFrame Button" in tree

@pytest.mark.asyncio
async def test_snapshot_detects_cursor_interactive():
    ctx = ExecutionContext()
    snap_tool = BrowserSnapshotTool()
    
    # Turn on cursor detection (vital for Chinese web tests)
    res = await snap_tool.async_execute({"interactive_only": True, "cursor": True}, ctx)
    tree = res.output
    
    # "立即下载" is inside a div with onclick and cursor:pointer
    assert "立即下载" in tree
    assert "Cursor-interactive elements:" in tree or "clickable" in tree.lower()

@pytest.mark.asyncio
async def test_snapshot_skips_invisible_elements():
    ctx = ExecutionContext()
    snap_tool = BrowserSnapshotTool()
    
    res = await snap_tool.async_execute({"interactive_only": True}, ctx)
    tree = res.output
    
    # Check that display:none bounds are excluded
    assert "You cannot click me" not in tree
