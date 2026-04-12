import pytest
from cortex.tools.universal_browser_tools import BrowserClickTool, BrowserFillTool
from cortex.tools.base import ExecutionContext

@pytest.mark.asyncio
async def test_click_tool_validation():
    tool = BrowserClickTool()
    ctx = ExecutionContext()
    
    # Missing 'selector'
    res = await tool.async_execute({}, ctx)
    assert getattr(res, "success", True) is False, "Expected tool to return an error result for missing selector"
    assert "selector is required" in res.output.lower()

@pytest.mark.asyncio
async def test_fill_tool_validation():
    tool = BrowserFillTool()
    ctx = ExecutionContext()
    
    # Missing 'text'
    res = await tool.async_execute({"selector": "e1"}, ctx)
    assert getattr(res, "success", True) is False, "Expected tool to return an error result for missing text"
    assert "text is required" in res.output.lower()
