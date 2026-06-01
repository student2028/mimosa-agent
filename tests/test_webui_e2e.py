import os
import sys
import asyncio
from playwright.async_api import async_playwright

async def run_e2e():
    print("🚀 Starting WebUI E2E automation test...")
    async with async_playwright() as p:
        # Launch browser in headless mode
        browser = await p.chromium.launch(headless=True)
        context = await browser.new_context()
        page = await context.new_page()

        # Navigate to WebUI
        url = "http://localhost:8000"
        print(f"🔗 Navigating to {url}...")
        await page.goto(url)

        # 1. Verify Page Title
        title = await page.title()
        print(f"📝 Title found: '{title}'")
        assert title == "Mimosa", f"Expected title 'Mimosa', got '{title}'"
        print("✅ Title verification passed!")

        # 2. Verify basic DOM elements are loaded
        # Check brand name
        brand_name_element = await page.query_selector(".brand-name")
        brand_text = await brand_name_element.inner_text() if brand_name_element else ""
        print(f"🏷️ Brand name text: '{brand_text}'")
        assert "Mimosa" in brand_text, "Brand name not found on page"
        print("✅ Brand element verification passed!")

        # Check prompt input area
        prompt_input = await page.query_selector("#prompt-input")
        assert prompt_input is not None, "Prompt textarea (#prompt-input) not found!"
        placeholder = await prompt_input.get_attribute("placeholder")
        print(f"💬 Prompt input found with placeholder: '{placeholder}'")
        assert "Ask anything" in placeholder, f"Unexpected placeholder '{placeholder}'"
        print("✅ Prompt input area verification passed!")

        # Check health indicator text
        health_text_element = await page.query_selector("#health-text")
        # Wait a bit for status to update
        await page.wait_for_timeout(2000)
        health_text = await health_text_element.inner_text() if health_text_element else ""
        print(f"❤️ Health status: '{health_text}'")
        assert health_text != "Connecting...", "WebUI remained in Connecting... state too long"
        print("✅ Health indicator status verification passed!")

        await browser.close()
        print("\n🎉 ALL E2E UI TESTS PASSED SUCCESSFULLY!")

if __name__ == "__main__":
    try:
        asyncio.run(run_e2e())
    except Exception as e:
        print(f"❌ Test failed with error: {e}", file=sys.stderr)
        sys.exit(1)
