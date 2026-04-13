import os
import sys
import asyncio

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from unittest.mock import Mock
from cortex.config import CascadeConfig
from cortex.tools.registry import ToolRegistry
from cortex.engine import CascadeExecutor
from cortex.tools.universal_browser_tools import (
    BrowserManager,
    BrowserNavigateTool,
    BrowserSnapshotTool,
    BrowserClickTool,
    BrowserFillTool,
)

from dotenv import load_dotenv

FIXTURE_PATH = f"file://{os.path.abspath(os.path.join(os.path.dirname(__file__), 'fixtures', 'buggy-app.html'))}"

async def run_eval():
    from cortex.providers import init_providers
    
    # Load local environment overrides when present.
    load_dotenv(os.path.join(os.path.dirname(__file__), '..', '..', '.env'))
    os.environ["CORTEX_HEADLESS"] = "false"  # Use a visible browser for manual evaluation.
    os.environ["CORTEX_IMPORT_CHROME_COOKIES"] = "0"  # Avoid local profile imports in CI-like environments.
    os.environ["CORTEX_PROFILE_DIR"] = "/tmp/cortex_eval_profile"  # Keep this run isolated from normal browser state.
    
    config = CascadeConfig()
    
    _, _, active_provider_cfg, _, DEFAULT_API_BASE, DEFAULT_API_KEY = init_providers()
    
    if active_provider_cfg:
        config.model = active_provider_cfg.get("default_model") or "gpt-4o-mini"
        config.api_key = active_provider_cfg.get("api_key") or DEFAULT_API_KEY
        config.api_base = active_provider_cfg.get("api_base") or DEFAULT_API_BASE
    else:
        print("Warning: ACTIVE_PROVIDER not configured correctly. Using defaults.")
        config.model = "gpt-4o-mini"
        config.api_key = os.environ.get("OPENAI_API_KEY", "mock-openai-key")
        config.api_base = os.environ.get("OPENAI_API_BASE", "https://api.openai.com/v1")
        
    print(f"Evaluation using model: {config.model} via API: {config.api_base}")
    
    config.system_prompt_append = (
        "You are a QA testing agent. I will give you a local web page. "
        "Navigate to it, investigate the DOM with snapshots, and find 3 bugs. "
        "Report the bugs directly. DO NOT be conversational. JUST output."
    )
    
    reg = ToolRegistry()
    reg.register(BrowserNavigateTool())
    reg.register(BrowserSnapshotTool())
    reg.register(BrowserClickTool())
    reg.register(BrowserFillTool())
    
    # Use the standard memory manager for an end-to-end evaluation run.
    from cortex.memory.runtime import build_memory_manager
    config.memory_file = os.path.join(os.path.dirname(__file__), 'temp_memory_dir')
    config.core_memory_file = os.path.join(os.path.dirname(__file__), 'temp_core_memory.json')
    mem_manager = build_memory_manager(config)
    
    executor = CascadeExecutor(
        config=config,
        tool_registry=reg,
        memory_manager=mem_manager,
    )
    
    print(f"Starting evaluation on {FIXTURE_PATH}")
    print("WARNING: This test will consume LLM tokens if OPENAI_API_KEY is valid.")
    
    msg = f"Please test the app at {FIXTURE_PATH}"
    
    if config.api_key == "mock-openai-key":
        print("Mock API Key detected. Skipping real run. Outputting mock summary instead.")
        print("To run for real, set OPENAI_API_KEY in your env.")
        return

    # execute_async runs the full agent loop for this evaluation.
    result = await executor.execute_async(msg)
    print("\n--- FINAL EVALUATION OUTPUT ---")
    print(result)

if __name__ == "__main__":
    asyncio.run(run_eval())
