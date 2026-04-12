import os
import sys
import asyncio

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from dotenv import load_dotenv
from cortex.config import CascadeConfig
from cortex.tools.registry import ToolRegistry
from cortex.engine import CascadeExecutor
from cortex.tools.universal_browser_tools import (
    BrowserManager,
    BrowserNavigateTool,
    BrowserSnapshotTool,
    BrowserClickTool,
    BrowserFillTool
)

async def run_eval():
    from cortex.providers import init_providers
    
    # Load .env
    load_dotenv(os.path.join(os.path.dirname(__file__), '..', '..', '.env'))
    
    # Enable headless for CI, but if running locally we might want to see it
    os.environ["CORTEX_HEADLESS"] = "true" 
    
    # Make sure we use a separate test profile directory
    os.environ["CORTEX_PROFILE_DIR"] = "/tmp/cortex_real_web_profile"
    os.environ["CORTEX_IMPORT_CHROME_COOKIES"] = "0"
    
    config = CascadeConfig()
    _, _, active_provider_cfg, _, DEFAULT_API_BASE, DEFAULT_API_KEY = init_providers()
    
    if active_provider_cfg:
        config.model = active_provider_cfg.get("default_model") or "gpt-4o-mini"
        config.api_key = active_provider_cfg.get("api_key") or DEFAULT_API_KEY
        config.api_base = active_provider_cfg.get("api_base") or DEFAULT_API_BASE
    
    # Append instructions enforcing diff usage to save tokens on heavy real-world sites
    config.system_prompt_append = (
        "You are an elite QA and data-extraction agent. Your target is Hacker News (https://news.ycombinator.com/). \n"
        "Your mission:\n"
        "1. Navigate to the Hacker News homepage.\n"
        "2. Identify the absolute TOP (rank 1) news story right now.\n"
        "3. Click the 'comments' link associated with that top story.\n"
        "4. Summarize the general sentiment of the top 3 comments.\n"
        "\n"
        "CRITICAL: Hacker News has an extremely dense DOM. You MUST use `diff: true` when calling "
        "browser_snapshot after your initial page load to save context window and avoid confusing yourself. "
        "Be efficient. Only output your final summary when you have the data."
    )
    
    reg = ToolRegistry()
    reg.register(BrowserNavigateTool())
    reg.register(BrowserSnapshotTool())
    reg.register(BrowserClickTool())
    reg.register(BrowserFillTool())
    
    from cortex.memory.runtime import build_memory_manager
    config.memory_file = os.path.join(os.path.dirname(__file__), 'temp_memory_dir2')
    config.core_memory_file = os.path.join(os.path.dirname(__file__), 'temp_core_memory2.json')
    mem_manager = build_memory_manager(config)
    
    executor = CascadeExecutor(
        config=config,
        tool_registry=reg,
        memory_manager=mem_manager,
    )
    
    print("\n=======================================================")
    print(f"Starting Real-World Evaluation on Hacker News")
    print(f"Using Provider: {config.model} - {config.api_base}")
    print("=======================================================\n")
    
    msg = "Execute your Hacker News mission."
    result = await executor.execute_async(msg)
    
    print("\n================ FINAL REPORT ================")
    print(result)
    print("==============================================")
    
    # Cleanup background Browser Daemon after test
    manager = await BrowserManager.get_instance()
    if manager:
        await manager.browser.close()
        await manager.playwright.stop()

if __name__ == "__main__":
    asyncio.run(run_eval())
