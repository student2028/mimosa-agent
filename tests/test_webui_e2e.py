"""
WebUI E2E — volcengine Kimi-K2.6, heavy UI clicks + large prompt matrix.

  uv run python tests/test_webui_e2e.py

Env:
  WEBUI_E2E_MODEL=volcengine_Kimi-K2.6
  WEBUI_E2E_HEADED=1
  WEBUI_E2E_PROMPT_LIMIT=10   # only first N prompts (quick smoke)
  WEBUI_E2E_SKIP_UI_SMOKE=1   # skip panel/click smoke
  WEBUI_E2E_REPLY_TIMEOUT_MS=120000
"""
import os
import re
import sys
import asyncio
from playwright.async_api import async_playwright, expect

BASE_URL = os.environ.get("CORTEX_TEST_URL", "http://localhost:8000")
HEADED = os.environ.get("WEBUI_E2E_HEADED", "").lower() in ("1", "true", "yes")
TARGET_MODEL_UID = os.environ.get("WEBUI_E2E_MODEL", "volcengine_Kimi-K2.6")
REPLY_TIMEOUT_MS = int(os.environ.get("WEBUI_E2E_REPLY_TIMEOUT_MS", "120000"))
PROMPT_LIMIT = int(os.environ.get("WEBUI_E2E_PROMPT_LIMIT", "0") or "0")
SKIP_UI_SMOKE = os.environ.get("WEBUI_E2E_SKIP_UI_SMOKE", "").lower() in ("1", "true", "yes")
NEW_CHAT_EVERY = int(os.environ.get("WEBUI_E2E_NEW_CHAT_EVERY", "12"))
PROMPT_DELAY_MS = int(os.environ.get("WEBUI_E2E_PROMPT_DELAY_MS", "600"))

_INFRA_ERR = re.compile(
    r"unable to open database|Too many open files|请求失败",
    re.I,
)

# name, prompt, user_contains, optional reply_regex (best-effort)
PROMPT_CASES = [
    # ── 基础 / 格式 ──
    {"name": "exact-token", "prompt": "E2E Kimi-K2.6：只回复 exactly OK。", "user_contains": "exactly OK", "reply_regex": r"(?i)(^ok\.?$|exactly\s*ok)"},
    {"name": "arithmetic", "prompt": "计算 17 × 23，只输出数字。", "user_contains": "17", "reply_regex": r"391"},
    {"name": "capital", "prompt": "中国首都？只答城市名。", "user_contains": "首都", "reply_regex": r"北京"},
    {"name": "json-shape", "prompt": '输出一行 JSON：{"e2e":"kimi26","ok":true}', "user_contains": "kimi26", "reply_regex": r"kimi26"},
    {"name": "python-snippet", "prompt": "一行 Python 打印 hello mimosa，只要代码。", "user_contains": "hello mimosa"},
    {"name": "chinese-summary", "prompt": "用不超过15字解释递归。", "user_contains": "递归"},
    {"name": "translation-en-zh", "prompt": '译成中文，只输出译文："Good morning"', "user_contains": "Good morning"},
    {"name": "translation-zh-en", "prompt": "把「谢谢」翻译成英文单词，只输出一个词。", "user_contains": "谢谢", "reply_regex": r"(?i)thank"},
    {"name": "emoji-only", "prompt": "只回复一个 emoji：🎯，不要文字。", "user_contains": "🎯", "reply_regex": r"🎯"},
    {"name": "english-only", "prompt": "Reply with the single word: pineapple. English only.", "user_contains": "pineapple", "reply_regex": r"(?i)pineapple"},
    {"name": "boolean-and", "prompt": "true AND false 的结果是？只答 true 或 false。", "user_contains": "AND", "reply_regex": r"(?i)false"},
    {"name": "markdown-bold", "prompt": "只输出 markdown：**bold**（就这两个星号包裹的 bold）。", "user_contains": "bold"},
    {"name": "yaml-line", "prompt": "只输出一行 yaml：version: 1", "user_contains": "version"},
    {"name": "sql-select", "prompt": "写最短 SQL 查询常量 42，只要一行。", "user_contains": "SQL", "reply_regex": r"42"},
    # ── 数学 / 逻辑 ──
    {"name": "fraction-decimal", "prompt": "3/8 化成小数，只写数字。", "user_contains": "3/8", "reply_regex": r"0\.375"},
    {"name": "percent", "prompt": "200 的 15% 是多少？只写整数。", "user_contains": "15%", "reply_regex": r"30"},
    {"name": "sequence-next", "prompt": "数列 2,4,8,16 下一项？只写数字。", "user_contains": "16", "reply_regex": r"32"},
    {"name": "prime-check", "prompt": "97 是质数吗？只答 是 或 否。", "user_contains": "97", "reply_regex": r"是"},
    {"name": "compare-fractions", "prompt": "比较 3/4 与 5/8 的大小，只输出一个符号：> 或 < 或 =。", "user_contains": "5/8", "reply_regex": r"[><=]"},
    {"name": "word-problem", "prompt": "3 个苹果 6 元，1 个多少钱？只写数字。", "user_contains": "苹果", "reply_regex": r"2"},
    {"name": "hex-to-dec", "prompt": "十六进制 FF 转十进制，只写数字。", "user_contains": "FF", "reply_regex": r"255"},
    {"name": "binary-to-dec", "prompt": "二进制 1010 转十进制，只写数字。", "user_contains": "1010", "reply_regex": r"10"},
    {"name": "roman-numeral", "prompt": "罗马数字 IV 等于？只写阿拉伯数字。", "user_contains": "IV", "reply_regex": r"4"},
    # ── 知识 / 常识 ──
    {"name": "chemistry", "prompt": "H2O 中文俗称？两个字。", "user_contains": "H2O", "reply_regex": r"水"},
    {"name": "literature", "prompt": "《红楼梦》作者姓氏？只答姓。", "user_contains": "红楼梦", "reply_regex": r"曹"},
    {"name": "http-404", "prompt": "HTTP 404 表示什么？不超过8个字。", "user_contains": "404"},
    {"name": "cpu-acronym", "prompt": "CPU 英文全称的三个词？用空格分隔，全大写。", "user_contains": "CPU", "reply_regex": r"CENTRAL"},
    {"name": "git-init", "prompt": "git init 做什么？不超过10个字。", "user_contains": "git init"},
    {"name": "opposite-north", "prompt": "北的反方向单字？", "user_contains": "北", "reply_regex": r"南"},
    {"name": "antonym-hot", "prompt": "hot 的反义词，一个英文单词。", "user_contains": "hot", "reply_regex": r"(?i)cold"},
    # ── 语言 / 文体 ──
    {"name": "french-hello", "prompt": "法语「你好」怎么说？只写一个法语单词。", "user_contains": "法语", "reply_regex": r"(?i)bonjour"},
    {"name": "spanish-yes", "prompt": "西班牙语「是」？一个单词。", "user_contains": "西班牙", "reply_regex": r"(?i)s[ií]"},
    {"name": "german-thanks", "prompt": "德语「谢谢」？一个常见单词。", "user_contains": "德语", "reply_regex": r"(?i)danke"},
    {"name": "haiku", "prompt": "写一句关于雨的日文风格俳句感汉诗，不超过20字。", "user_contains": "雨"},
    {"name": "palindrome-check", "prompt": "noon 是回文吗？只答 是 或 否。", "user_contains": "noon", "reply_regex": r"是"},
    {"name": "count-letter", "prompt": "单词 strawberry 里字母 r 有几个？只写数字。", "user_contains": "strawberry", "reply_regex": r"3"},
    {"name": "sort-words", "prompt": "按字母序排列 cherry banana apple，逗号分隔无空格。", "user_contains": "cherry", "reply_regex": r"apple.*banana.*cherry"},
    # ── 推理 / 约束 ──
    {"name": "syllogism", "prompt": "所有人都会死，苏格拉底是人，结论？不超过10字。", "user_contains": "苏格拉底"},
    {"name": "negation-trick", "prompt": "不要写 hello，只写 goodbye。", "user_contains": "goodbye", "reply_regex": r"(?i)goodbye"},
    {"name": "letter-count-cn", "prompt": "「人工智能」几个字？只写数字。", "user_contains": "人工智能", "reply_regex": r"4"},
    {"name": "timezone-utc", "prompt": "UTC 比北京时间慢几小时？只写数字。", "user_contains": "UTC", "reply_regex": r"8"},
    {"name": "speed-light", "prompt": "光速近似多少万千米/秒？只写整数部分。", "user_contains": "光速", "reply_regex": r"30"},
    {"name": "pi-approx", "prompt": "圆周率 π 保留两位小数。", "user_contains": "π", "reply_regex": r"3\.14"},
    {"name": "triangle-sum", "prompt": "三角形内角和多少度？只写数字。", "user_contains": "三角形", "reply_regex": r"180"},
    {"name": "days-week", "prompt": "一周几天？只写数字。", "user_contains": "一周", "reply_regex": r"7"},
    # ── 代码 / 技术 ──
    {"name": "regex-digit", "prompt": "匹配纯数字的正则，只要模式本身。", "user_contains": "正则", "reply_regex": r"\\d"},
    {"name": "js-typeof", "prompt": "JavaScript typeof null 的结果？只输出结果字符串。", "user_contains": "typeof", "reply_regex": r"object"},
    {"name": "http-method-get", "prompt": "REST 查询常用 HTTP 方法？一个大写动词。", "user_contains": "HTTP", "reply_regex": r"GET"},
    {"name": "big-o-sort", "prompt": "快速排序平均时间复杂度？O() 形式。", "user_contains": "排序", "reply_regex": r"O\s*\(\s*n"},
    {"name": "ipv4-loopback", "prompt": "本机 IPv4 回环地址？只写 IP。", "user_contains": "IPv4", "reply_regex": r"127\.0\.0\.1"},
    {"name": "port-https", "prompt": "HTTPS 默认端口？只写数字。", "user_contains": "HTTPS", "reply_regex": r"443"},
    # ── 趣味 / 多样 ──
    {"name": "limerick-short", "prompt": "用英文写一句押韵，包含 cat 和 hat。", "user_contains": "cat", "reply_regex": r"(?i)cat"},
    {"name": "timezone-city", "prompt": "日本东京用哪个时区缩写？如 JST。", "user_contains": "东京", "reply_regex": r"JST"},
    {"name": "element-symbol", "prompt": "金元素化学符号？", "user_contains": "金", "reply_regex": r"Au"},
    {"name": "musical-notes", "prompt": "C 大调有几个升号？只写数字。", "user_contains": "C 大调", "reply_regex": r"0"},
    {"name": "ascii-a", "prompt": "字母 A 的 ASCII 码？只写数字。", "user_contains": "ASCII", "reply_regex": r"65"},
    # ── 追加：更多风格 / 场景 ──
    {"name": "list-three", "prompt": "列出三种水果，每行一个，不要编号。", "user_contains": "水果"},
    {"name": "uppercase", "prompt": "把单词 hello 全部大写，只输出结果。", "user_contains": "hello", "reply_regex": r"HELLO"},
    {"name": "lowercase", "prompt": "把 WORLD 全小写，只输出。", "user_contains": "WORLD", "reply_regex": r"world"},
    {"name": "reverse-string", "prompt": "倒序输出 abc，只写结果。", "user_contains": "abc", "reply_regex": r"cba"},
    {"name": "even-odd", "prompt": "11 是奇数还是偶数？只答奇数或偶数。", "user_contains": "11", "reply_regex": r"奇"},
    {"name": "factorial-5", "prompt": "5 的阶乘是多少？只写数字。", "user_contains": "阶乘", "reply_regex": r"120"},
    {"name": "celsius-boil", "prompt": "水在标准大气压的沸点（摄氏度）？只写数字。", "user_contains": "沸点", "reply_regex": r"100"},
    {"name": "year-prc", "prompt": "中华人民共和国成立于哪一年？只写四位数字。", "user_contains": "成立", "reply_regex": r"1949"},
    {"name": "planet-red", "prompt": "太阳系被称为红色行星的行星？只写中文名。", "user_contains": "红色", "reply_regex": r"火星"},
    {"name": "html-tag", "prompt": "HTML 段落标签名？只写标签不含尖括号。", "user_contains": "HTML", "reply_regex": r"p"},
    {"name": "css-color", "prompt": "CSS 中红色的十六进制 #ff0000 简写？只写 #f00 形式。", "user_contains": "红色", "reply_regex": r"f00"},
    {"name": "linux-kernel", "prompt": "Linux 内核谁创造的？只答姓。", "user_contains": "Linux", "reply_regex": r"托瓦兹|Torvalds"},
    {"name": "json-array", "prompt": "输出 JSON 数组 [1,2,3]，不要其它文字。", "user_contains": "[1,2,3]", "reply_regex": r"\[1,\s*2,\s*3\]"},
    {"name": "base64-word", "prompt": "hi 的 Base64 是？只输出编码。", "user_contains": "Base64", "reply_regex": r"aGk="},
    {"name": "uuid-format", "prompt": "UUID 有多少个连字符？只写数字。", "user_contains": "UUID", "reply_regex": r"4"},
    {"name": "mime-json", "prompt": "application/json 属于哪类？只答 data 或 text 之一。", "user_contains": "json"},
    {"name": "unicode-heart", "prompt": "只输出爱心 emoji ❤️，不要别的。", "user_contains": "❤", "reply_regex": r"❤"},
    {"name": "tone-polite", "prompt": "用敬语说「请坐」四个字。", "user_contains": "请坐"},
    {"name": "idiom", "prompt": "解释成语「画蛇添足」不超过25字。", "user_contains": "画蛇添足"},
    {"name": "pun", "prompt": "造一个关于程序员的简短谐音梗，不超过30字。", "user_contains": "程序员"},
]


def _step(msg: str) -> None:
    print(f"  → {msg}")


def _cases_to_run():
    cases = PROMPT_CASES
    if PROMPT_LIMIT > 0:
        cases = cases[:PROMPT_LIMIT]
    return cases


async def _wait_dropdown_hidden(page, element_id: str, timeout: int = 5000) -> None:
    await page.wait_for_function(
        f"() => document.getElementById('{element_id}')?.classList.contains('hidden')",
        timeout=timeout,
    )


async def _wait_dropdown_open(page, element_id: str, timeout: int = 10000) -> None:
    await page.wait_for_function(
        f"() => !document.getElementById('{element_id}')?.classList.contains('hidden')",
        timeout=timeout,
    )


async def new_chat(page) -> None:
    await page.locator("#new-chat-button").click()
    await page.wait_for_timeout(200)


async def ensure_model(page, model_uid: str) -> None:
    label = (await page.locator("#model-picker-label").inner_text()).strip()
    needle = model_uid.split("_", 1)[-1]
    if needle.lower() not in label.lower():
        await select_model(page, model_uid)


async def select_model(page, model_uid: str) -> None:
    await page.locator("#model-picker-trigger").click()
    await _wait_dropdown_open(page, "model-dropdown")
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
    await _wait_dropdown_hidden(page, "model-dropdown")
    label = (await page.locator("#model-picker-label").inner_text()).strip()
    assert needle.lower() in label.lower() or model_uid in label


async def wait_stream_idle(page, timeout_ms: int = REPLY_TIMEOUT_MS) -> None:
    await page.wait_for_function(
        """() => {
          const b = document.querySelector('#streaming-badge');
          return b && b.textContent.trim() === 'Idle';
        }""",
        timeout=timeout_ms,
    )


async def _read_assistant_reply(page) -> str:
    assistant = page.locator("#chat-messages .message.assistant").last
    await expect(assistant).to_be_visible(timeout=10_000)
    bubble = assistant.locator(".message-bubble")
    if await bubble.count():
        text = (await bubble.inner_text()).strip()
        if text:
            return text
    return (await assistant.inner_text()).strip()


async def send_prompt(
    page,
    prompt: str,
    user_contains: str,
    reply_regex: str | None = None,
    retries: int = 2,
) -> str:
    last_err: Exception | None = None
    for attempt in range(retries):
        await page.locator("#prompt-input").fill(prompt)
        await page.locator("#send-button").click()
        user_msg = page.locator("#chat-messages .message.user").last
        await expect(user_msg).to_contain_text(user_contains, timeout=15_000)
        await wait_stream_idle(page)
        await page.wait_for_timeout(500)
        reply = await _read_assistant_reply(page)
        if len(reply) >= 1:
            if reply_regex and not re.search(reply_regex, reply, re.DOTALL):
                last_err = AssertionError(
                    f"reply did not match /{reply_regex}/\n  reply={reply[:200]!r}"
                )
                if attempt + 1 < retries:
                    _step(f"retry ({attempt + 2}/{retries}) after regex miss")
                    await new_chat(page)
                    await ensure_model(page, TARGET_MODEL_UID)
                    continue
                raise last_err
            if _INFRA_ERR.search(reply):
                raise RuntimeError(
                    f"server infra error — restart ./start.sh then re-run\n  reply={reply[:120]!r}"
                )
            return reply
        last_err = AssertionError("assistant reply empty")
        if attempt + 1 < retries:
            _step(f"retry ({attempt + 2}/{retries}) after empty reply")
            await new_chat(page)
            await ensure_model(page, TARGET_MODEL_UID)
    raise last_err or AssertionError("send_prompt failed")


async def run_ui_smoke(page) -> None:
    await new_chat(page)
    _step("new chat")

    await expect(page.locator(".suggestion-chip[data-prompt]").first).to_be_visible(
        timeout=10_000
    )
    await page.locator(".suggestion-chip.add-card-btn").click()
    await expect(page.locator("#card-modal-overlay")).to_be_visible(timeout=5_000)
    await page.locator(".card-modal-close").click()
    _step("prompt cards visible + add-card modal")

    await page.locator("#sidebar-toggle").click()
    await page.wait_for_timeout(400)
    expand = page.locator("#sidebar-expand")
    if await expand.is_visible():
        await expand.click()
        await page.wait_for_timeout(300)
    _step("sidebar toggle")

    await page.locator("#model-picker-trigger").click()
    await _wait_dropdown_open(page, "model-dropdown")
    await page.locator("#refresh-models-button").click()
    await page.wait_for_timeout(800)
    await page.locator("#model-search-input").fill("Kimi")
    await page.wait_for_timeout(300)
    await page.locator("#chat-messages").click(position={"x": 20, "y": 20})
    await _wait_dropdown_hidden(page, "model-dropdown")
    _step("model search + refresh")

    settings = page.locator("#settings-panel")
    await page.locator("#settings-toggle-button").click()
    await expect(settings).to_have_class(re.compile(r"\bopen\b"))
    await page.locator('.settings-tab[data-tab="general"]').click()
    await expect(page.locator("#settings-tab-general")).to_have_class(re.compile(r"\bactive\b"))
    await page.locator('.settings-tab[data-tab="env"]').click()
    await page.locator("#close-settings-button").click()
    _step("settings tabs")

    await page.locator("#agent-picker-trigger").click()
    await _wait_dropdown_open(page, "agent-dropdown")
    agents = page.locator("#agent-dropdown-list .model-dropdown-item")
    if await agents.count() > 1:
        await agents.nth(1).click()
    else:
        await agents.first.click()
    _step("agent picker (2nd item)")

    await page.locator("#workdir-button").click()
    await _wait_dropdown_open(page, "workdir-dropdown")
    await page.locator("#workdir-refresh-btn").click()
    await page.wait_for_timeout(500)
    await page.locator("#workdir-open-browse-btn").click()
    await page.locator("#workdir-cancel-btn").click()
    await page.locator("#chat-messages").click(position={"x": 10, "y": 10})
    await _wait_dropdown_hidden(page, "workdir-dropdown")
    _step("workdir refresh + browse")

    await page.locator("#nav-scheduled").click()
    await expect(page.locator("#schedule-panel")).to_have_class(re.compile(r"\bopen\b"))
    await page.locator("#close-schedule-panel").click()

    await page.locator("#nav-memory").click()
    await expect(page.locator("#memory-panel")).to_have_class(re.compile(r"\bopen\b"))
    await page.locator("#memory-search-input").fill("e2e-test-query")
    await page.locator("#close-memory-panel").click()
    _step("schedule + memory panels")


async def run_multi_turn(page) -> None:
    print("\n── Multi-turn (same chat) ──")
    await new_chat(page)
    await ensure_model(page, TARGET_MODEL_UID)
    await send_prompt(page, "记住：我的代号是 MimosaE2E。只回复：已记住。", "MimosaE2E", retries=1)
    reply = await send_prompt(
        page, "我的代号是什么？只答代号。", "代号", reply_regex=r"MimosaE2E", retries=1
    )
    _step(f"multi-turn recall OK — {reply[:60]!r}")


async def run_follow_up_math(page) -> None:
    print("\n── Follow-up math (same chat) ──")
    await new_chat(page)
    await ensure_model(page, TARGET_MODEL_UID)
    await send_prompt(page, "x=12，只回复：好。", "x=12", retries=1)
    reply = await send_prompt(
        page, "x 乘以 3 等于？只写数字。", "乘以", reply_regex=r"36", retries=1
    )
    _step(f"follow-up OK — {reply!r}")


async def run_e2e():
    cases = _cases_to_run()
    print("🚀 WebUI E2E — expanded Kimi-K2.6 matrix")
    print(f"   model={TARGET_MODEL_UID}  prompts={len(cases)}/{len(PROMPT_CASES)}")
    async with async_playwright() as p:
        browser = await p.chromium.launch(
            headless=not HEADED,
            slow_mo=60 if HEADED else 0,
        )
        page = await browser.new_page(viewport={"width": 1400, "height": 900})
        await page.goto(BASE_URL, wait_until="domcontentloaded", timeout=60_000)
        await expect(page.locator("#health-text")).not_to_have_text(
            "Connecting...", timeout=30_000
        )
        _step("health OK")

        await select_model(page, TARGET_MODEL_UID)
        _step(f"model: {TARGET_MODEL_UID}")

        if not SKIP_UI_SMOKE:
            await run_ui_smoke(page)

        print(f"\n── Prompt matrix (new chat every {NEW_CHAT_EVERY}) ──")
        failed_regex = []
        await new_chat(page)
        await ensure_model(page, TARGET_MODEL_UID)
        for i, case in enumerate(cases, 1):
            name = case["name"]
            print(f"\n  [{i}/{len(cases)}] {name}")
            if i > 1 and (i - 1) % NEW_CHAT_EVERY == 0:
                await new_chat(page)
                await ensure_model(page, TARGET_MODEL_UID)
            try:
                reply = await send_prompt(
                    page,
                    case["prompt"],
                    case["user_contains"],
                    case.get("reply_regex"),
                )
            except AssertionError as e:
                if case.get("reply_regex"):
                    failed_regex.append(name)
                    print(f"  ⚠️  {name}: regex soft-fail — {e}")
                    await page.wait_for_timeout(PROMPT_DELAY_MS)
                    continue
                raise
            preview = reply.replace("\n", " ")[:80]
            _step(f"OK — {preview!r}")
            await page.wait_for_timeout(PROMPT_DELAY_MS)

        await run_multi_turn(page)
        await run_follow_up_math(page)

        await browser.close()
        print(f"\n🎉 Done: {len(cases)} prompts + multi-turn + follow-up on {TARGET_MODEL_UID}")
        if failed_regex:
            print(f"   ⚠️  regex soft-fails ({len(failed_regex)}): {', '.join(failed_regex)}")


if __name__ == "__main__":
    try:
        asyncio.run(run_e2e())
    except Exception as e:
        import traceback
        print(f"❌ E2E failed: {e}", file=sys.stderr)
        traceback.print_exc()
        sys.exit(1)
