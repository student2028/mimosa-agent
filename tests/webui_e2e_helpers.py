"""Shared Playwright helpers for WebUI E2E tests."""
from __future__ import annotations

import os
import re
import asyncio
from playwright.async_api import Page, expect

BASE_URL = os.environ.get("CORTEX_TEST_URL", "http://localhost:8000")
HEADED = os.environ.get("WEBUI_E2E_HEADED", "").lower() in ("1", "true", "yes")
TARGET_MODEL_UID = os.environ.get("WEBUI_E2E_MODEL", "volcengine_Kimi-K2.6")
REPLY_TIMEOUT_MS = int(os.environ.get("WEBUI_E2E_REPLY_TIMEOUT_MS", "180000"))
PROMPT_DELAY_MS = int(os.environ.get("WEBUI_E2E_PROMPT_DELAY_MS", "800"))

_INFRA_ERR = re.compile(
    r"unable to open database|Too many open files|请求失败",
    re.I,
)

# UI class may differ from registry name (legacy aliases)
TOOL_UI_ALIASES: dict[str, list[str]] = {
    "todo_write": ["todo_write", "todo_list"],
    "update_plan": ["update_plan", "todo_list"],
    "write_to_file": ["write_to_file", "file_edit"],
    "replace_file_content": ["replace_file_content", "file_edit"],
}


def step(msg: str) -> None:
    print(f"  → {msg}", flush=True)


async def wait_dropdown_hidden(page: Page, element_id: str, timeout: int = 5000) -> None:
    await page.wait_for_function(
        f"() => document.getElementById('{element_id}')?.classList.contains('hidden')",
        timeout=timeout,
    )


async def wait_dropdown_open(page: Page, element_id: str, timeout: int = 10000) -> None:
    await page.wait_for_function(
        f"() => !document.getElementById('{element_id}')?.classList.contains('hidden')",
        timeout=timeout,
    )


async def new_chat(page: Page) -> None:
    await page.locator("#new-chat-button").click()
    await page.wait_for_timeout(250)


async def select_model(page: Page, model_uid: str) -> None:
    await page.locator("#model-picker-trigger").click()
    await wait_dropdown_open(page, "model-dropdown")
    needle = model_uid.split("_", 1)[-1] if "_" in model_uid else model_uid
    await page.locator("#model-search-input").fill(needle)
    await page.wait_for_timeout(400)
    item = page.locator(
        f'#model-dropdown-list .model-dropdown-item[data-model-id="{model_uid}"]'
    )
    if await item.count() == 0:
        item = page.locator("#model-dropdown-list .model-dropdown-item").filter(
            has_text=re.compile(re.escape(needle), re.I)
        ).first
    await expect(item).to_be_visible(timeout=15_000)
    await item.click()
    await wait_dropdown_hidden(page, "model-dropdown")


async def select_base_agent(page: Page) -> None:
    """Base agent = all tools allowed (empty allowed_tools)."""
    trigger = page.locator("#agent-picker-trigger")
    if await trigger.is_disabled():
        await new_chat(page)
    await trigger.click()
    await wait_dropdown_open(page, "agent-dropdown")
    base = page.locator("#agent-dropdown-list .model-dropdown-item").filter(
        has_text=re.compile(r"Base", re.I)
    ).first
    await expect(base).to_be_visible(timeout=10_000)
    await base.click()
    label = (await page.locator("#agent-picker-label").inner_text()).strip()
    assert "base" in label.lower(), f"expected Base agent, got {label!r}"


async def wait_stream_idle(page: Page, timeout_ms: int = REPLY_TIMEOUT_MS) -> None:
    await page.wait_for_function(
        """() => {
          const b = document.querySelector('#streaming-badge');
          return b && b.textContent.trim() === 'Idle';
        }""",
        timeout=timeout_ms,
    )


async def wait_tool_step(
    page: Page,
    tool: str,
    timeout_ms: int = REPLY_TIMEOUT_MS,
) -> None:
    aliases = TOOL_UI_ALIASES.get(tool, [tool])
    js_aliases = ",".join(repr(a) for a in aliases)
    await page.wait_for_function(
        f"""() => {{
          const want = [{js_aliases}];
          return [...document.querySelectorAll('#chat-messages .step-item.tool')]
            .some(el => want.some(t => el.classList.contains(t)));
        }}""",
        timeout=timeout_ms,
    )


async def submit_prompt(page: Page, prompt: str, user_contains: str) -> None:
    await page.locator("#prompt-input").fill(prompt)
    await page.locator("#send-button").click()
    await expect(page.locator("#chat-messages .message.user").last).to_contain_text(
        user_contains, timeout=15_000
    )


async def answer_ask_user_if_present(page: Page) -> None:
    btn = page.locator(".question-option-btn").first
    try:
        await btn.wait_for(state="visible", timeout=5000)
        await btn.click()
        await page.wait_for_timeout(500)
    except Exception:
        pass


async def run_tool_turn(
    page: Page,
    tool: str,
    prompt: str,
    user_contains: str,
    *,
    timeout_ms: int | None = None,
    click_ask: bool = False,
) -> None:
    timeout = timeout_ms or REPLY_TIMEOUT_MS
    await submit_prompt(page, prompt, user_contains)
    if click_ask:
        await answer_ask_user_if_present(page)
    await wait_tool_step(page, tool, timeout_ms=timeout)
    await wait_stream_idle(page, timeout_ms=timeout)
    reply = (await page.locator("#chat-messages .message-bubble").last.inner_text()).strip()
    if _INFRA_ERR.search(reply):
        raise RuntimeError(f"server infra error: {reply[:120]!r}")


async def open_webui(page: Page) -> None:
    await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
    await expect(page.locator("#health-text")).not_to_have_text("Connecting...", timeout=30_000)
