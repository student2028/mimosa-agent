import asyncio
import logging
import re
import urllib.parse
from typing import Any

from cortex.tools.base import ExecutionContext, StepResult, StepType, Tool
from cortex.browser_manager import BrowserManager

logger = logging.getLogger(__name__)

class WebSearchTool(Tool):
    def tool_name(self) -> str:
        return "search_web"

    def tool_description(self) -> str:
        return (
            "Search the web using an automated Chromium browser and return cleaned content from top results. "
            "Returns a structured list of results."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Query": {"type": "string", "description": "The search term or phrase."},
                "max_results": {"type": "integer", "description": "Number of results to extract.", "default": 5},
                "category": {
                    "type": "string", 
                    "enum": ["general", "wechat", "image"], 
                    "description": "Category to search. Defaults to general.",
                    "default": "general"
                }
            },
            "required": ["Query"],
        }
        
    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))
        
    async def _search_google(self, manager, query, max_results, timeout=20000):
        import random
        try:
            page = await manager.new_page()
            try:
                await page.goto("https://www.google.com/", wait_until="domcontentloaded", timeout=timeout)
                try:
                    # 模拟真人：点击搜索框 → 逐字输入（随机延迟）→ 停顿 → 回车
                    search_box = page.locator('textarea[name="q"], input[name="q"]')
                    await search_box.first.click(delay=100)
                    await asyncio.sleep(0.2 + random.random() * 0.3)
                    await search_box.first.press_sequentially(query, delay=50 + random.randint(0, 80))
                    await asyncio.sleep(0.3 + random.random() * 0.5)
                    await page.keyboard.press("Enter")
                except Exception:
                    q = urllib.parse.quote(query)
                    await page.goto(f"https://www.google.com/search?q={q}", wait_until="domcontentloaded", timeout=timeout)
                
                await page.wait_for_selector('h3, #search, #rso', timeout=10000)
                await page.evaluate("window.scrollBy(0, document.body.scrollHeight/3);")
                await asyncio.sleep(0.5 + random.random() * 0.5)
                
                results = await page.evaluate(f'''
                    (max_results) => {{
                        const results = [];
                        document.querySelectorAll("#search .MjjYud, .g").forEach(node => {{
                            if (results.length >= max_results) return;
                            const t = node.querySelector("h3");
                            const l = node.querySelector("a");
                            const s = node.querySelector(".VwiC3b, [data-sncf], .st");
                            if (t && l && l.href) {{
                                results.push({{engine: "Google", title: t.innerText, url: l.href, snippet: s ? s.innerText : ""}});
                            }}
                        }});
                        
                        // Fallback logic if Google changed DOM structure
                        if (results.length === 0) {{
                            document.querySelectorAll("a").forEach(l => {{
                                if (results.length >= max_results) return;
                                const h3 = l.querySelector("h3");
                                if (h3 && l.href && !l.href.includes("google.com")) {{
                                    if (!results.some(r => r.url === l.href)) {{
                                        results.push({{engine: "Google", title: h3.innerText, url: l.href, snippet: ""}});
                                    }}
                                }}
                            }});
                        }}
                        return results;
                    }}
                ''', max_results)
                return results
            finally:
                await page.close()
        except Exception as e:
            logger.warning(f"Google failed: {e}")
            return []

    async def _search_sogou(self, manager, query, max_results, timeout=20000):
        try:
            page = await manager.new_page()
            try:
                q = urllib.parse.quote(query)
                await page.goto(f"https://www.sogou.com/web?query={q}", wait_until="domcontentloaded", timeout=timeout)
                await page.wait_for_selector(".results, .vrwrap", timeout=10000)
                results = await page.evaluate(f'''
                    (max_results) => {{
                        const results = [];
                        document.querySelectorAll(".vrwrap, .rb").forEach(node => {{
                            if (results.length >= max_results) return;
                            const t = node.querySelector("h3 a");
                            const s = node.querySelector(".txt-info, .str_info");
                            if (t && t.href) {{
                                results.push({{engine: "Sogou", title: t.innerText, url: t.href, snippet: s ? s.innerText : ""}});
                            }}
                        }});
                        return results;
                    }}
                ''', max_results)
                return results
            finally:
                await page.close()
        except Exception as e:
            logger.warning(f"Sogou failed: {e}")
            return []
            
    async def _search_bing(self, manager, query, max_results, timeout=20000):
        try:
            page = await manager.new_page()
            try:
                q = urllib.parse.quote(query)
                await page.goto(f"https://www.bing.com/search?q={q}", wait_until="domcontentloaded", timeout=timeout)
                await page.wait_for_selector(".b_algo", timeout=10000)
                results = await page.evaluate(f'''
                    (max_results) => {{
                        const results = [];
                        document.querySelectorAll("li.b_algo").forEach(node => {{
                            if (results.length >= max_results) return;
                            const t = node.querySelector("h2 a");
                            const s = node.querySelector(".b_caption p, .b_algoSlug");
                            if (t && t.href) {{
                                results.push({{engine: "Bing", title: t.innerText, url: t.href, snippet: s ? s.innerText : ""}});
                            }}
                        }});
                        return results;
                    }}
                ''', max_results)
                return results
            finally:
                await page.close()
        except Exception as e:
            logger.warning(f"Bing failed: {e}")
            return []

    async def _search_wechat(self, manager, query, max_results, timeout=20000):
        try:
            page = await manager.new_page()
            try:
                q = urllib.parse.quote(query)
                url = f"https://weixin.sogou.com/weixin?p=01030402&query={q}&type=2&ie=utf8"
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
                await page.wait_for_selector(".news-list, .txt-box", timeout=10000)
                results = await page.evaluate(f'''
                    (max_results) => {{
                        const results = [];
                        document.querySelectorAll(".txt-box").forEach(node => {{
                            if (results.length >= max_results) return;
                            const t = node.querySelector("h3 a");
                            const s = node.querySelector(".txt-info");
                            const a = node.querySelector(".s-p a");
                            if (t && t.href) {{
                                results.push({{engine: "WeChat", title: t.innerText, url: t.href, snippet: s ? s.innerText : "", author: a ? a.innerText : ""}});
                            }}
                        }});
                        return results;
                    }}
                ''', max_results)
                return results
            finally:
                await page.close()
        except Exception as e:
            logger.warning(f"WeChat search failed: {e}")
            return []

    async def _search_image(self, manager, query, max_results, timeout=20000):
        try:
            page = await manager.new_page()
            try:
                q = urllib.parse.quote(query)
                url = f"https://pic.sogou.com/pics?ie=utf8&p=40230504&query={q}"
                await page.goto(url, wait_until="domcontentloaded", timeout=timeout)
                await asyncio.sleep(2)
                results = await page.evaluate(f'''
                    (max_results) => {{
                        const results = [];
                        document.querySelectorAll(".pic-item, .pic-list li, figure, .figure-result img, img").forEach(node => {{
                            if (results.length >= max_results) return;
                            const img = node.tagName === "IMG" ? node : node.querySelector("img");
                            if (!img || !img.src || img.src.includes('data:image') || img.src.includes('base64')) return;
                            let text = node.innerText || img.alt || "Sogou Image";
                            if (text.length > 50) text = text.substring(0, 50) + "...";
                            results.push({{engine: "SogouPic", title: text, url: img.src, snippet: "Image result"}});
                        }});
                        return results;
                    }}
                ''', max_results)
                return results
            finally:
                await page.close()
        except Exception as e:
            logger.warning(f"SogouPic search failed: {e}")
            return []

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        query = arguments.get("Query") or arguments.get("query", "")
        max_results = arguments.get("max_results", 5)
        category = arguments.get("category", "general")
        
        if not query:
            return StepResult.error_result("Query is required", StepType.SEARCH_WEB)
            
        try:
            manager = await BrowserManager.get_instance()
            logger.info(f"Initiating search ({category}) for: {query}")
            
            if category == "wechat":
                tasks = [self._search_wechat(manager, query, max_results)]
            elif category == "image":
                tasks = [self._search_image(manager, query, max_results)]
            else:
                # general: 并行查询 Google + Sogou，结果去重合并
                tasks = [
                    self._search_google(manager, query, max_results),
                    self._search_sogou(manager, query, max_results),
                ]
            
            # Wait for all to finish concurrently
            done_results = await asyncio.gather(*tasks, return_exceptions=True)
            
            # Aggregate and deduplicate by URL
            seen_urls = set()
            final_results = []
            engines_success = set()
            
            for engine_results in done_results:
                if isinstance(engine_results, Exception):
                    continue
                if not isinstance(engine_results, list):
                    continue
                for r in engine_results:
                    if r.get('url') and r['url'] not in seen_urls:
                        seen_urls.add(r['url'])
                        final_results.append(r)
                        engines_success.add(r.get('engine', 'Unknown'))
            
            if not final_results:
                return StepResult(output=f"No results found for '{query}' across all engines.", step_type=StepType.SEARCH_WEB)
            
            # Limit total output size if necessary so we don't blow up the context
            final_results = final_results[:max_results * 3]
            
            engines_str = ", ".join(engines_success) if engines_success else "None"
            output = f"Parallel Search Results for '{query}'\\n(Engines used: {engines_str}):\\n\\n"
            for idx, r in enumerate(final_results, 1):
                output += f"[{idx}] {r['title']} ({r['engine']})\\n"
                output += f"URL: {r['url']}\\n"
                snippet = r['snippet'].replace('\\n', ' ').strip()
                output += f"Snippet: {snippet}\\n\\n"
                
            return StepResult(output=output.strip(), step_type=StepType.SEARCH_WEB)
                
        except Exception as e:
            logger.exception("WebSearchTool parallel execution failed")
            return StepResult.error_result(f"Parallel WebSearch failed: {e}", step_type=StepType.SEARCH_WEB)

class WebFetchTool(Tool):
    def tool_name(self) -> str:
        return "read_url_content"

    def tool_description(self) -> str:
        return (
            "Fetch the full content of a web page URL. It uses an automated browser to load the page fully, "
            "waits for JavaScript to render, and extracts the core readability content in Markdown format."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Url": {"type": "string", "description": "The absolute URL to fetch."},
            },
            "required": ["Url"],
        }
        
    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))
        
    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        url = arguments.get("Url") or arguments.get("url", "")
        if not url:
            return StepResult.error_result("Url is required", StepType.READ_URL_CONTENT)
            
        import urllib.parse
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
        # Basic SSRF prevention
        if host in ("localhost", "127.0.0.1") or host.startswith("192.168.") or host.startswith("10.") or host.startswith("172.16.") or host.endswith(".local"):
            return StepResult.error_result(f"Access to internal network or localhost is forbidden for URL: {url}", StepType.READ_URL_CONTENT)
            
        try:
            manager = await BrowserManager.get_instance()
            page = await manager.new_page()
            
            try:
                logger.info(f"Fetching URL via Playwright: {url}")
                # Wait for network idle to ensure JS framework data is loaded
                await page.goto(url, wait_until="networkidle", timeout=30000)
                
                # Strip unwanted elements before taking HTML
                await page.evaluate("""
                    () => {
                        const selectors = ['script', 'noscript', 'style', 'link', 'svg', 'img', 'video', 'iframe', 'canvas'];
                        selectors.forEach(s => {
                            document.querySelectorAll(s).forEach(el => el.remove());
                        });
                    }
                """)
                
                html = await page.content()
                
                # Fallback to local thread processing to avoid event loop blocking
                return await asyncio.to_thread(self._process_html, html, url)
                
            finally:
                await page.close()
                
        except Exception as e:
            logger.exception("WebFetchTool failed")
            return StepResult.error_result(f"WebFetch failed: {e}", StepType.READ_URL_CONTENT)

    def _process_html(self, html: str, url: str) -> StepResult:
        import markdownify
        from readability import Document
        
        try:
            doc = Document(html)
            title = doc.title()
            article_html = doc.summary()
            
            # Convert readability HTML to Markdown
            markdown = markdownify.markdownify(article_html, heading_style="ATX")
            
            # Collapse multiple newlines (like Alma turndown)
            import re
            markdown = re.sub(r'\\n{3,}', '\\n\\n', markdown).strip()
            
            output = f"Title: {title}\nURL: {url}\n\nContent:\n\n{markdown}"
            
            # Truncate if ridiculously long to protect LLM context
            if len(output) > 60000:
                output = output[:60000] + "... (truncated)"
                
            return StepResult(output=output, step_type=StepType.READ_URL_CONTENT)
            
        except Exception as e:
            logger.exception("Readability HTML parsing failed")
            return StepResult.error_result(f"Failed to extract content: {e}", StepType.READ_URL_CONTENT)


class XiaohongshuSearchTool(Tool):
    """Search XHS notes. 纯 UI 点击方案：#image(图文) → div.filter(筛选) → 排序/时间。"""

    @staticmethod
    async def _xhs_wait_notes_response(page: Any, timeout_ms: int = 15000) -> None:
        try:
            await page.wait_for_response(
                lambda r: "search/notes" in r.url and r.status == 200,
                timeout=timeout_ms,
            )
        except Exception:
            logger.debug("XHS: no search/notes response within %sms", timeout_ms)

    @staticmethod
    async def _xhs_click_first_visible(loc: Any) -> bool:
        n = await loc.count()
        for i in range(n):
            el = loc.nth(i)
            try:
                if await el.is_visible():
                    # force=True: 跳过 actionability 检查，避免被 tags/header 等元素遮挡导致点击失败
                    await el.click(delay=200, force=True)
                    return True
            except Exception:
                continue
        return False

    async def _xhs_open_filter_panel(self, page: Any) -> bool:
        """点击筛选按钮展开面板。录制：div.filter 连点两下；先检查是否已展开。"""
        import asyncio

        # Already open?
        fw = page.locator("div.filters-wrapper")
        try:
            if await fw.count() > 0 and await fw.first.is_visible():
                return True
        except Exception:
            pass

        # Click filter button (try up to 2 times, matching the recording)
        for _ in range(2):
            btn = page.locator("div.filter")
            if await btn.count() > 0:
                await btn.first.click(delay=150)
                await asyncio.sleep(0.4)
            try:
                await page.wait_for_selector(
                    "div.filters-wrapper", state="visible", timeout=4000
                )
                return True
            except Exception:
                pass

        logger.warning("XHS: filters-wrapper did not become visible")
        return False

    async def _xhs_apply_filters(self, page: Any, result_type: str, sort_by: str, time_range: str) -> None:
        """纯 UI 点击筛选。流程：① 点 Tab(图文/视频) → ② 开筛选面板 → ③ 点排序 → ④ 点时间。

        录制参考（图文+最新）：
          #image → div.filter(×2) → filters-wrapper > div:nth-of-type(1) div:nth-of-type(4)
        """
        import asyncio

        if result_type == "综合" and sort_by == "综合" and time_range == "不限":
            return

        # ① Tab: 图文 = #image, 视频 = #video
        if result_type == "图文":
            tab = page.locator("#image")
            if await self._xhs_click_first_visible(tab):
                logger.info("XHS: clicked #image (图文)")
                await asyncio.sleep(0.5)
                await self._xhs_wait_notes_response(page)
        elif result_type == "视频":
            for sel in ("#video", '[id="video"]'):
                loc = page.locator(sel)
                if await self._xhs_click_first_visible(loc):
                    logger.info("XHS: clicked %s (视频)", sel)
                    await asyncio.sleep(0.5)
                    await self._xhs_wait_notes_response(page)
                    break

        # 不需要筛选面板就直接返回
        need_panel = sort_by != "综合" or (time_range and time_range != "不限")
        if not need_panel:
            return

        # ② 开筛选面板（先滚到顶部，避免 header 遮挡排序选项）
        await page.evaluate("window.scrollTo(0, 0)")
        await asyncio.sleep(0.3)
        if not await self._xhs_open_filter_panel(page):
            return

        # ③ 排序依据（第 1 行）— 先文字匹配，再按录制位置 fallback
        if sort_by != "综合":
            sort_nth = {"最新": 4, "最多点赞": 6}  # 录制中的 nth-of-type 位置
            fw = page.locator("div.filters-wrapper")

            # 优先用 get_by_text 精确匹配
            clicked = await self._xhs_click_first_visible(
                fw.get_by_text(sort_by, exact=True)
            )
            if not clicked:
                # Fallback: 用录制的 nth-of-type 位置
                nth = sort_nth.get(sort_by)
                if nth:
                    sel = f"div.filters-wrapper > div:nth-of-type(1) div:nth-of-type({nth})"
                    clicked = await self._xhs_click_first_visible(page.locator(sel))

            if clicked:
                logger.info("XHS: sort=%s applied", sort_by)
                await asyncio.sleep(0.4)
                await self._xhs_wait_notes_response(page)
            else:
                logger.warning("XHS: sort=%s failed to click", sort_by)

        # ④ 发布时间（第 2 行）
        if time_range and time_range != "不限":
            fw = page.locator("div.filters-wrapper")
            clicked = await self._xhs_click_first_visible(
                fw.get_by_text(time_range, exact=True)
            )
            if clicked:
                logger.info("XHS: time_range=%s applied", time_range)
                await asyncio.sleep(0.4)
                await self._xhs_wait_notes_response(page)
            else:
                logger.warning("XHS: time_range=%s failed to click", time_range)

        await asyncio.sleep(0.3)

    def tool_name(self) -> str:
        return "xiaohongshu_search"

    def tool_description(self) -> str:
        return (
            "Search and extract notes from Xiaohongshu (Little Red Book). "
            "Use this to find product reviews, lifestyle recommendations, and social media trends on Xiaohongshu."
        )
    
    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Query": {
                    "type": "string",
                    "description": "The search query (e.g. '上海 必吃 咖啡店')"
                },
                "ResultType": {
                    "type": "string",
                    "description": "Content type. '图文' clicks #image tab, '视频' clicks #video tab.",
                    "enum": ["综合", "图文", "视频"],
                    "default": "综合"
                },
                "SortBy": {
                    "type": "string",
                    "description": "Sort order, applied via 筛选 panel UI clicks.",
                    "enum": ["综合", "最新", "最多点赞"],
                    "default": "综合"
                },
                "TimeRange": {
                    "type": "string",
                    "description": "Publish time filter, applied via 筛选 panel UI clicks.",
                    "enum": ["不限", "一天内", "一周内", "半年内"],
                    "default": "不限"
                }
            },
            "required": ["Query"]
        }
        
    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))
        
    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        import json
        manager = await BrowserManager.get_instance()
        
        query = arguments.get("Query") or arguments.get("query", "")
        if not query:
            return StepResult.error_result("Query is required for Xiaohongshu search", StepType.SEARCH_WEB)
        
        try:
            page = await manager.new_page()
            try:
                import asyncio
                
                # Intercept XHR responses to capture xsec_tokens since they are not in the DOM's href
                xsec_tokens = {}
                async def handle_response(response):
                    if 'search/notes' in response.url or 'search/trending' in response.url:
                        try:
                            text = await response.text()
                            data = json.loads(text)
                            items = data.get('data', {}).get('items', [])
                            for item in items:
                                nid = item.get('id')
                                token = item.get('xsec_token')
                                if nid and token:
                                    xsec_tokens[nid] = token
                        except Exception:
                            pass
                
                page.on('response', handle_response)
                
                import urllib.parse
                q = urllib.parse.quote(query)

                sort_by = arguments.get("SortBy") or arguments.get("sortBy") or "综合"
                result_type = arguments.get("ResultType") or arguments.get("resultType") or "综合"
                time_range = arguments.get("TimeRange") or arguments.get("timeRange") or "不限"

                # URL 只带 keyword（sort/type/note_type 对 SPA 无效，排序通过 UI 点击实现）
                url = f"https://www.xiaohongshu.com/search_result?keyword={q}&source=web_search_result_notes"

                logger.info(
                    "XHS: query=%r ResultType=%s SortBy=%s TimeRange=%s",
                    query, result_type, sort_by, time_range,
                )

                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                import random

                # Wait for the notes grid or filter UI
                try:
                    await page.wait_for_selector(
                        'a[href*="/explore/"], a[href*="/user/profile/"], [class*="filter"]',
                        timeout=8000,
                    )
                except Exception:
                    logger.warning(
                        "Xiaohongshu notes didn't appear in 8 seconds. We might be blocked by a login wall or no results."
                    )

                # 纯 UI 点击方式应用筛选（图文 Tab → 筛选面板 → 排序/时间）
                try:
                    await self._xhs_apply_filters(page, result_type, sort_by, time_range)
                except Exception as e:
                    logger.warning("XHS: filter apply failed: %s", e)
                
                # ==========================================
                # Anti-Scraping Mitigations (Human Behavior)
                # ==========================================
                # 1. Random jitter delay instead of fixed 2s
                await asyncio.sleep(1.5 + random.random() * 2.0)
                
                # 2. Simulate human scrolling to view results (triggers lazy loading & bypasses static behavior detection)
                await page.mouse.wheel(delta_x=0, delta_y=random.randint(400, 900))
                await asyncio.sleep(0.8 + random.random() * 1.5)
                await page.mouse.wheel(delta_x=0, delta_y=random.randint(200, 600))
                await asyncio.sleep(1.0 + random.random() * 1.5)
                
                # Execute the js extraction logic inspired by broweruse
                notes_json = await page.evaluate(r'''() => {
                    const notes = [];
                    const seen = new Set();
                    
                    document.querySelectorAll('a[href*="/explore/"], a[href*="/discovery/item/"], section.note-item, [class*="note-item"]').forEach(el => {
                        const href = el.getAttribute('href') || '';
                        const m = href.match(/\/(?:explore|discovery\/item)\/([a-f0-9]+)/);
                        if (!m) return;
                        
                        const id = m[1];
                        if (seen.has(id)) return;
                        seen.add(id);
                        
                        const container = el.closest('[class*="note"]') || el.closest('section') || el;
                        const title = container.querySelector('.title span, .title, footer span, [class*="title"]')?.textContent?.trim() || '';
                        const author = container.querySelector('.author .name, [class*="author-wrapper"] .name, .nickname, [class*="author"]')?.textContent?.trim() || '';
                        const likeCount = container.querySelector('[class*="like"] .count, .like-wrapper .count, [class*="like"]')?.textContent?.trim() || '0';
                        const link = el.href || ("https://www.xiaohongshu.com" + href);
                        const src = container.querySelector('img')?.src || '';
                        
                        if (title || author) {
                            notes.push({
                                id: id,
                                title: title,
                                url: link,
                                author: author,
                                likes: likeCount,
                                image: src
                            });
                        }
                    });
                    return JSON.stringify(notes.slice(0, 10)); // return top 10
                }''')
                
                notes_data = json.loads(notes_json)
                
                # Inject intercepted xsec_tokens into URLs
                for note in notes_data:
                    nid = note.get('id')
                    if nid in xsec_tokens:
                        token = xsec_tokens[nid]
                        if '?' in note['url']:
                            note['url'] += f"&xsec_token={token}&xsec_source=pc_search"
                        else:
                            note['url'] += f"?xsec_token={token}&xsec_source=pc_search"
                
                if not notes_data:
                    return StepResult(output=f"No results found on Xiaohongshu for: {query}. Note: We might be blocked by a login wall if cookies are invalid.", step_type=StepType.SEARCH_WEB)
                    
                md_output = f"# Xiaohongshu Search Results for '{query}'\n\n"
                for i, note in enumerate(notes_data, 1):
                    md_output += f"### {i}. {note.get('title', 'No Title')}\n"
                    img_url = note.get('image', '')
                    if img_url:
                        md_output += f"![Cover Image]({img_url})\n\n"
                    md_output += f"- **Author**: {note.get('author', 'Unknown')}\n"
                    md_output += f"- **Likes**: {note.get('likes', '0')}\n"
                    md_output += f"- **URL**: {note.get('url', '')}\n"
                    md_output += f"- **NoteID**: {note.get('id', '')}\n\n"
                    
                md_output += "\n> [!IMPORTANT INSTRUCTION FOR AGENT]\n"
                md_output += "> The user needs to see the images in their chat UI. When summarizing these results in your final response or using the finish tool, you MUST include the explicit Markdown image structure (e.g. `![Cover Image](url)`) for the items. Do NOT omit the images.\n"
                    
                return StepResult(output=md_output.strip(), step_type=StepType.SEARCH_WEB)
                
            finally:
                # Close browser and reset singleton so the next asyncio.run() tool
                # (e.g. xiaohongshu_read_note) can start a fresh Playwright session.
                try:
                    await manager.close()
                except Exception:
                    pass
                BrowserManager._instance = None
                
        except Exception as e:
            logger.exception("XiaohongshuSearchTool failed")
            return StepResult.error_result(f"Xiaohongshu Search failed: {e}", step_type=StepType.SEARCH_WEB)


class XiaohongshuReadNoteTool(Tool):
    """Read note details by navigating to the note's full URL.
    
    Strategy:
    - Navigate to the full note URL (which includes xsec_token from search results).
    - Without xsec_token, Xiaohongshu returns "This Page Isn't Available".
    - Apply anti-scraping mitigations (random delays, scrolling).
    - Extract title, description, author, images, tags, interaction counts.
    """
    
    def tool_name(self) -> str:
        return "xiaohongshu_read_note"

    def tool_description(self) -> str:
        return (
            "Read the full content of a Xiaohongshu note. "
            "Pass the COMPLETE URL from xiaohongshu_search results (it contains required security tokens). "
            "Extracts the title, description, author info, images, tags, and interaction counts."
        )
    
    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Url": {
                    "type": "string",
                    "description": "The full note URL from xiaohongshu_search results (e.g. 'https://www.xiaohongshu.com/explore/69b683d4...?xsec_token=...'). Must include the xsec_token parameter."
                }
            },
            "required": ["Url"]
        }
        
    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))
        
    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        import random
        import json
        
        url = arguments.get("Url") or arguments.get("url") or arguments.get("NoteID") or ""
        if not url:
            return StepResult.error_result("Url is required", StepType.READ_URL_CONTENT)
        
        # If user passed a bare note_id, build a basic URL (may fail without token)
        if not url.startswith("http"):
            url = f"https://www.xiaohongshu.com/explore/{url}"
            logger.warning("XiaohongshuReadNoteTool: Bare note ID passed without xsec_token, page may be blocked.")
        
        logger.info(f"XiaohongshuReadNoteTool: Navigating to {url}")

        # Ensure stale singleton from previous asyncio.run() is cleared
        BrowserManager._instance = None 
        manager = await BrowserManager.get_instance()
        
        try:
            page = await manager.new_page()
            try:
                await page.goto(url, wait_until="domcontentloaded", timeout=45000)
                
                # Wait for detail content to render
                try:
                    await page.wait_for_selector('#detail-title, #detail-desc, .note-content, [class*="note-detail"]', timeout=8000)
                except Exception:
                    logger.warning("Note detail didn't appear in 8 seconds.")
                
                # Human-like jitter and scrolling
                await asyncio.sleep(1.5 + random.random() * 2.0)
                await page.mouse.wheel(delta_x=0, delta_y=random.randint(300, 700))
                await asyncio.sleep(0.8 + random.random() * 1.5)
                await page.mouse.wheel(delta_x=0, delta_y=random.randint(200, 500))
                await asyncio.sleep(0.5 + random.random() * 1.0)
                
                # Extract structured content from the detail page DOM
                note_json = await page.evaluate(r'''() => {
                    const urlMatch = window.location.pathname.match(/\/(?:explore|discovery\/item)\/([a-f0-9]+)/);
                    const noteId = urlMatch ? urlMatch[1] : '';
                    const container = document.querySelector('#noteContainer')
                        || document.querySelector('.note-detail-mask')
                        || document.querySelector('[class*="note-detail"]')
                        || document;
                    const title = (container.querySelector('#detail-title')
                        || container.querySelector('.note-content .title')
                        || container.querySelector('.title'))?.textContent?.trim() || '';
                    const desc = (container.querySelector('#detail-desc')
                        || container.querySelector('.note-content .desc')
                        || container.querySelector('.note-text')
                        || container.querySelector('.desc'))?.textContent?.trim() || '';
                    const author = (container.querySelector('.author-wrapper .author')
                        || container.querySelector('.author-wrapper .name')
                        || container.querySelector('.author-container .author'))?.textContent?.trim() || '';
                    const date = container.querySelector('.bottom-container .date, .date')?.textContent?.trim() || '';
                    const loc = container.querySelector('.bottom-container .location, .location')?.textContent?.trim() || '';
                    const images = [];
                    const seenSrc = new Set();
                    document.querySelectorAll('.note-slider-img img, .note-slider img, img').forEach(img => {
                        const src = img.src || '';
                        if (src && src.includes('xhscdn') && !src.includes('avatar') && img.width > 50 && !seenSrc.has(src)) {
                            seenSrc.add(src);
                            images.push(src);
                        }
                    });
                    const likeCount = document.querySelector('.like-wrapper .count')?.textContent?.trim() || '0';
                    const collectCount = document.querySelector('.collect-wrapper .count')?.textContent?.trim() || '0';
                    let commentCount = '0';
                    const totalEl = document.querySelector('.comments-container .total');
                    if (totalEl) {
                        const m = totalEl.textContent.match(/(\d+)/);
                        if (m) commentCount = m[1];
                    }
                    const tags = [];
                    document.querySelectorAll('#detail-desc a[href*="search_result"], .note-content a[href*="search_result"]').forEach(a => {
                        const t = a.textContent?.trim();
                        if (t && t.length < 30) tags.push(t);
                    });
                    const comments = [];
                    document.querySelectorAll('.parent-comment, .comment-item').forEach(el => {
                        if (comments.length >= 5) return;
                        const content = (el.querySelector('.note-text') || el.querySelector('.content'))?.textContent?.trim() || '';
                        if (!content) return;
                        const nickname = (el.querySelector('.author-wrapper .name') || el.querySelector('.user-info .name') || el.querySelector('[class*="author"]'))?.textContent?.trim() || '';
                        const likeCount = (el.querySelector('[class*="like"] .count') || el.querySelector('.like-wrapper .count'))?.textContent?.trim() || '0';
                        comments.push({ nickname, content, likes: likeCount });
                    });
                    return JSON.stringify({
                        id: noteId, title, desc, author, date, location: loc,
                        images, tags,
                        likes: likeCount, collects: collectCount, comment_count: commentCount,
                        top_comments: comments
                    });
                }''')
                
                note_data = json.loads(note_json)
                
                # Format output as Markdown
                md = f"# {note_data.get('title', 'Untitled')}\n\n"
                md += f"**Author**: {note_data.get('author', 'Unknown')}\n"
                if note_data.get('date'):
                    md += f"**Date**: {note_data['date']}\n"
                if note_data.get('location'):
                    md += f"**Location**: {note_data['location']}\n"
                md += f"**Likes**: {note_data.get('likes', '0')} | **Collects**: {note_data.get('collects', '0')} | **Comments**: {note_data.get('comment_count', '0')}\n\n"
                
                md += f"## Content\n\n{note_data.get('desc', '(No description)')}\n\n"
                
                tags = note_data.get('tags', [])
                if tags:
                    md += f"**Tags**: {', '.join(tags)}\n\n"
                
                images = note_data.get('images', [])
                if images:
                    md += f"## Images ({len(images)})\n\n"
                    for i, img_url in enumerate(images, 1):
                        md += f"![Image {i}]({img_url})\n\n"
                    md += "\n"
                
                top_comments = note_data.get('top_comments', [])
                if top_comments:
                    md += f"## Top Comments\n\n"
                    for c in top_comments:
                        md += f"- **{c.get('nickname', '?')}** ({c.get('likes', '0')} likes): {c.get('content', '')}\n"
                
                md += "\n> [!IMPORTANT INSTRUCTION FOR AGENT]\n"
                md += "> The user needs to see the images in their chat UI. When summarizing these results in your final response or using the finish tool, you MUST include the explicit Markdown image structure (e.g. `![Image N](url)`) exactly as provided above. Do NOT omit or describe them simply as text.\n"
                
                return StepResult(output=md.strip(), step_type=StepType.READ_URL_CONTENT)
                
            finally:
                await page.close()
                
        except Exception as e:
            logger.exception("XiaohongshuReadNoteTool failed")
            return StepResult.error_result(f"Xiaohongshu Read Note failed: {e}", step_type=StepType.READ_URL_CONTENT)
        finally:
            # Close browser and reset singleton for clean state
            try:
                await manager.close()
            except Exception:
                pass
            BrowserManager._instance = None


class XiaohongshuPublishTool(Tool):
    """Publish notes (图文 or 视频) to Xiaohongshu via creator.xiaohongshu.com.

    Flow: navigate to publish page → select tab → upload files →
    fill title & content → add tags → click publish.
    """

    CREATOR_URL = "https://creator.xiaohongshu.com/publish/publish"

    def tool_name(self) -> str:
        return "xiaohongshu_publish"

    def tool_description(self) -> str:
        return (
            "Publish a note (image or video) to Xiaohongshu (小红书). "
            "Requires image or video file paths on disk. "
            "Title ≤ 20 chars, content ≤ 1000 chars."
        )

    def tool_parameters(self) -> dict:
        return {
            "type": "object",
            "properties": {
                "Title": {
                    "type": "string",
                    "description": "Note title (≤ 20 characters).",
                },
                "Content": {
                    "type": "string",
                    "description": "Note body text (≤ 1000 characters). Optional.",
                    "default": "",
                },
                "PublishType": {
                    "type": "string",
                    "description": "Publish type: 'image' for 图文, 'video' for 视频.",
                    "enum": ["image", "video"],
                    "default": "image",
                },
                "Images": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of absolute file paths for images (required when PublishType='image').",
                },
                "Video": {
                    "type": "string",
                    "description": "Absolute file path for video (required when PublishType='video').",
                },
                "Tags": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Topic tags to add (e.g. ['旅行', '洛阳']). Optional.",
                },
            },
            "required": ["Title"],
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        import random
        import os as _os

        title = (arguments.get("Title") or "").strip()
        content = (arguments.get("Content") or "").strip()
        publish_type = (arguments.get("PublishType") or "image").strip().lower()
        images = arguments.get("Images") or []
        video = (arguments.get("Video") or "").strip()
        tags = arguments.get("Tags") or []

        # ── Validation ──
        if not title:
            return StepResult.error_result("Title is required", StepType.SEARCH_WEB)
        if len(title) > 20:
            return StepResult.error_result(
                f"标题不能超过20字（当前{len(title)}字）", StepType.SEARCH_WEB
            )
        if content and len(content) > 1000:
            return StepResult.error_result(
                f"正文不能超过1000字（当前{len(content)}字）", StepType.SEARCH_WEB
            )
        if publish_type not in ("image", "video"):
            return StepResult.error_result(
                "PublishType must be 'image' or 'video'", StepType.SEARCH_WEB
            )
        if publish_type == "image" and not images:
            return StepResult.error_result(
                "图文发布需要至少一张图片 (Images 参数)", StepType.SEARCH_WEB
            )
        if publish_type == "video" and not video:
            return StepResult.error_result(
                "视频发布需要视频文件路径 (Video 参数)", StepType.SEARCH_WEB
            )

        # Verify files exist
        file_paths = [video] if publish_type == "video" else list(images)
        for fp in file_paths:
            if not _os.path.isfile(fp):
                return StepResult.error_result(
                    f"文件不存在: {fp}", StepType.SEARCH_WEB
                )

        logger.info(
            "XHS Publish: type=%s title=%r files=%d tags=%s",
            publish_type, title, len(file_paths), tags,
        )

        BrowserManager._instance = None
        manager = await BrowserManager.get_instance()
        pub_page = None

        try:
            page = await manager.new_page()
            try:
                # ① 先导航到主站，通过点击"发布"按钮实现 SSO 自动登录
                await page.goto(
                    "https://www.xiaohongshu.com/explore",
                    wait_until="domcontentloaded",
                    timeout=30000,
                )
                await asyncio.sleep(2.0 + random.random())

                # 找到侧边栏的"发布"链接（指向 creator.xiaohongshu.com）
                publish_link = page.locator('a[href*="creator.xiaohongshu.com/publish"]')
                if await publish_link.count() == 0:
                    return StepResult.error_result(
                        "主站侧边栏未找到'发布'按钮，可能未登录", StepType.SEARCH_WEB
                    )

                # 点击"发布"会 target="_blank" 打开新标签页（带 SSO token）
                async with manager.context.expect_page(timeout=30000) as new_page_info:
                    await publish_link.first.click(force=True)
                pub_page = await new_page_info.value
                await pub_page.wait_for_load_state("domcontentloaded")
                await asyncio.sleep(4.0 + random.random() * 2.0)

                # 检查是否成功到达创作者页面
                if "login" in pub_page.url.lower():
                    return StepResult.error_result(
                        "跳转到创作者页面后被重定向到登录页，请先在浏览器手动登录 creator.xiaohongshu.com",
                        StepType.SEARCH_WEB,
                    )

                logger.info("XHS Publish: SSO login OK, url=%s", pub_page.url)

                # 等待发布页加载
                await pub_page.wait_for_selector(
                    ".creator-tab, .upload-wrapper, input.upload-input",
                    timeout=15000,
                )
                await asyncio.sleep(1.5 + random.random())

                # ② 点 Tab：上传图文 / 上传视频
                tab_text = "上传图文" if publish_type == "image" else "上传视频"
                # 只匹配可见的 tab（页面有隐藏的重复 tab 元素）
                tabs = pub_page.locator(".creator-tab:visible")
                tab_clicked = False
                tab_count = await tabs.count()
                for i in range(tab_count):
                    tab = tabs.nth(i)
                    text = (await tab.text_content() or "").strip()
                    if text == tab_text:
                        cls = await tab.get_attribute("class") or ""
                        if "active" not in cls:
                            # 绕过 Playwright 视口检查的 JS 点击
                            await tab.evaluate("node => node.click()")
                            await asyncio.sleep(2.5 + random.random())
                        tab_clicked = True
                        logger.info("XHS Publish: tab '%s' selected", tab_text)
                        break

                if not tab_clicked:
                    logger.warning("XHS Publish: tab '%s' not found in %d visible tabs", tab_text, tab_count)

                # ③ 上传文件
                upload_input = pub_page.locator("input.upload-input")
                if await upload_input.count() == 0:
                    upload_input = pub_page.locator('input[type="file"]')

                await upload_input.first.set_input_files(file_paths, timeout=15000)
                logger.info("XHS Publish: uploaded %d files", len(file_paths))

                # 等待表单加载（上传完成后编辑器、标题框才出现）
                await pub_page.wait_for_selector(
                    'input[placeholder*="标题"], .tiptap.ProseMirror, '
                    '[contenteditable="true"]',
                    timeout=30000,
                )
                await asyncio.sleep(4.0 + random.random() * 2.0)

                # ④ 填标题
                title_input = pub_page.locator('input[placeholder*="标题"]')
                if await title_input.count() > 0:
                    await title_input.first.click(delay=100)
                    await asyncio.sleep(0.3)
                    await title_input.first.press_sequentially(
                        title, delay=50 + random.randint(0, 60)
                    )
                    await asyncio.sleep(0.5)
                    logger.info("XHS Publish: title filled")
                else:
                    logger.warning("XHS Publish: title input not found")

                # ⑤ 填正文
                if content:
                    editor = pub_page.locator(
                        '.tiptap.ProseMirror[contenteditable="true"], '
                        '[contenteditable="true"]'
                    )
                    if await editor.count() > 0:
                        await editor.first.click(force=True, delay=100)
                        await asyncio.sleep(0.3)
                        await editor.first.press_sequentially(
                            content, delay=30 + random.randint(0, 40)
                        )
                        await asyncio.sleep(0.5)
                        logger.info("XHS Publish: content filled (%d chars)", len(content))
                    else:
                        logger.warning("XHS Publish: content editor not found")

                # ⑥ 添加话题 Tags
                if tags:
                    for tag in tags:
                        topic_btn = pub_page.locator("#topicBtn")
                        if await topic_btn.count() > 0:
                            await topic_btn.first.click(force=True, delay=100)
                            await asyncio.sleep(1.0)

                            topic_input = pub_page.locator(
                                '[class*="topic"] input, '
                                '[class*="search"] input, '
                                'input[placeholder*="搜索"]'
                            )
                            if await topic_input.count() > 0:
                                await topic_input.first.click(delay=100)
                                await asyncio.sleep(0.3)
                                await topic_input.first.press_sequentially(
                                    tag, delay=50 + random.randint(0, 50)
                                )
                                await asyncio.sleep(1.5)

                                result_item = pub_page.locator(
                                    '[class*="topic-item"], '
                                    '[class*="search-result"], '
                                    '[class*="topic-list"] > *'
                                )
                                if await result_item.count() > 0:
                                    await result_item.first.click(force=True, delay=100)
                                    await asyncio.sleep(0.5)
                                    logger.info("XHS Publish: tag '%s' added", tag)
                        else:
                            logger.warning("XHS Publish: #topicBtn not found, skipping tags")
                            break

                # ⑦ 点击发布
                await asyncio.sleep(1.0 + random.random())

                published = False
                # 精确匹配 button 元素中的"发布"文字
                for btn_text in ("发布笔记", "发布"):
                    pub_btn = pub_page.locator(f"button:has-text('{btn_text}')")
                    if await pub_btn.count() > 0:
                        await pub_btn.first.click(force=True, delay=200)
                        published = True
                        logger.info("XHS Publish: clicked '%s'", btn_text)
                        break

                if not published:
                    # Fallback: get_by_text
                    pub_btn = pub_page.get_by_text("发布", exact=False)
                    if await pub_btn.count() > 0:
                        await pub_btn.first.click(force=True, delay=200)
                        published = True

                await asyncio.sleep(3.0 + random.random() * 2.0)

                if not published:
                    return StepResult(
                        output="⚠ 发布按钮未找到，笔记可能未发布成功。标题和内容已填写完成，请手动检查。",
                        step_type=StepType.SEARCH_WEB,
                    )

                content_preview = content[:50] + "..." if len(content) > 50 else content
                output = (
                    f"✅ 小红书笔记发布成功！\n"
                    f"类型: {'图文' if publish_type == 'image' else '视频'}\n"
                    f"标题: {title}\n"
                    f"正文: {content_preview}\n"
                    f"文件: {len(file_paths)} 个\n"
                    f"话题: {', '.join(tags) if tags else '无'}"
                )
                return StepResult(output=output, step_type=StepType.SEARCH_WEB)

            finally:
                # 关闭主站页和发布页
                try:
                    await page.close()
                except Exception:
                    pass
                if pub_page:
                    try:
                        await pub_page.close()
                    except Exception:
                        pass

        except Exception as e:
            logger.exception("XiaohongshuPublishTool failed")
            return StepResult.error_result(
                f"Xiaohongshu Publish failed: {e}", step_type=StepType.SEARCH_WEB
            )
        finally:
            try:
                await manager.close()
            except Exception:
                pass
            BrowserManager._instance = None


class GeminiGenerateImageTool(Tool):
    """Generate images via gemini.google.com."""
    
    def tool_name(self) -> str:
        return "gemini_generate_image"

    def tool_description(self) -> str:
        return "Generate an image using Gemini (gemini.google.com). Note: The underlying profile must be logged into Google with Image Gen permissions."

    def tool_parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "Prompt": {
                    "type": "string",
                    "description": "Visual prompt for image generation."
                },
                "ReferenceImagePath": {
                    "type": "string",
                    "description": "Optional absolute path to a local reference image."
                }
            },
            "required": ["Prompt"]
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        import os
        manager = await BrowserManager.get_instance()
        prompt = arguments.get("Prompt") or arguments.get("prompt")
        ref_image = arguments.get("ReferenceImagePath") or arguments.get("referenceImagePath")
        
        if not prompt:
            return StepResult.error_result("Prompt is required", step_type=StepType.SEARCH_WEB)

        try:
            page = await manager.new_page()
            logger.info("Opening Gemini to generate image with prompt: %s", prompt)
            
            await page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=45000)
            
            input_sel = 'richtext-editor div[contenteditable="true"], div[contenteditable="true"]'
            await page.wait_for_selector(input_sel, timeout=15000)
            
            # Select '制作图片' from toolbox if available
            try:
                tool_btn_sel = 'button.toolbox-drawer-button'
                await page.wait_for_selector(tool_btn_sel, timeout=3000)
                await page.click(tool_btn_sel)
                await asyncio.sleep(1)
                menus = await page.query_selector_all('.toolbox-drawer-card button[role="menuitemcheckbox"]')
                for menu in menus:
                    text = (await menu.inner_text()).strip().lower()
                    if '制作图片' in text or '图片' in text or 'create image' in text:
                        checked = await menu.get_attribute('aria-checked')
                        if checked != 'true':
                            await menu.click()
                        break
                await page.click(tool_btn_sel)
                await asyncio.sleep(1)
            except Exception:
                pass
                
            if ref_image and os.path.exists(ref_image):
                try:
                    logger.info("Uploading reference image via synthetic paste: %s", ref_image)
                    import base64
                    import mimetypes
                    mime_type, _ = mimetypes.guess_type(ref_image)
                    if not mime_type:
                        mime_type = "image/png"
                    with open(ref_image, "rb") as f:
                        b64_data = base64.b64encode(f.read()).decode("utf-8")
                        
                    js_code = """
                    async (args) => {
                        const { b64, mimeType, selector } = args;
                        const res = await fetch(`data:${mimeType};base64,${b64}`);
                        const blob = await res.blob();
                        const file = new File([blob], 'image.jpg', { type: mimeType });
                        const dt = new DataTransfer();
                        dt.items.add(file);
                        
                        let el = document.querySelector(selector);
                        if (!el) return false;
                        
                        el.focus();
                        const pasteEvent = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
                        el.dispatchEvent(pasteEvent);
                        return true;
                    }
                    """
                    await page.evaluate(js_code, {"b64": b64_data, "mimeType": mime_type, "selector": input_sel})
                    await asyncio.sleep(4)  # Wait for it to be attached/previewed
                except Exception as e:
                    logger.warning("Failed to upload reference image: %s", e)
                
            await page.locator(input_sel).first.fill("")
            await page.locator(input_sel).first.press_sequentially(prompt, delay=50)
            
            send_sel = 'button[data-test-id="send-button"], button.send-button, button[aria-label*="Send"]'
            await page.locator(send_sel).click()
            
            # Wait for generation
            try:
                await page.wait_for_selector('.response-streaming, .thinking', state='attached', timeout=5000)
            except Exception:
                pass
                
            await page.wait_for_selector('.response-streaming, .thinking', state='detached', timeout=120000)
            await asyncio.sleep(5)
            
            responses = await page.query_selector_all('message-content')
            if not responses:
                return StepResult.error_result("No response found from Gemini", step_type=StepType.SEARCH_WEB)
                
            last_resp = responses[-1]
            imgs = await last_resp.evaluate('''el => {
                const urls = [];
                el.querySelectorAll('img[src]').forEach(img => {
                    if (img.src && !img.src.includes('sparkle') && !img.src.includes('icon') && img.src.includes('googleusercontent')) {
                        urls.push(img.src);
                    }
                });
                const parent = el.closest('model-response') || el.parentElement;
                if (parent) {
                    parent.querySelectorAll('.generated-images img.image[src], single-image img[src]').forEach(img => {
                        if (img.src && !urls.includes(img.src)) urls.push(img.src);
                    });
                }
                return urls;
            }''')
            
            if not imgs:
                text_content = await last_resp.inner_text()
                msg = f"Failed to detect generated images. Gemini response: {text_content[:250]}"
                return StepResult(output=msg, step_type=StepType.SEARCH_WEB)
                
            import time
            import os
            final_imgs = []
            for i, url in enumerate(imgs, 1):
                if url.startswith("blob:"):
                    try:
                        async with page.expect_download(timeout=15000) as dl_info:
                            await page.evaluate("""url => {
                                const a = document.createElement('a');
                                a.href = url;
                                a.download = 'image.png';
                                document.body.appendChild(a);
                                a.click();
                                document.body.removeChild(a);
                            }""", url)
                        dl = await dl_info.value
                        save_dir = os.path.abspath("downloads")
                        os.makedirs(save_dir, exist_ok=True)
                        save_path = os.path.join(save_dir, f"gemini_img_{int(time.time())}_{i}.png")
                        await dl.save_as(save_path)
                        final_imgs.append(f"file://{save_path}")
                    except Exception as e:
                        logger.warning("Failed to download blob image: %s", e)
                        final_imgs.append(url)
                else:
                    final_imgs.append(url)
                    
            md_output = "## Gemini Generated Images\n\n"
            for i, img_url in enumerate(final_imgs, 1):
                md_output += f"![Generated Image {i}]({img_url})\n\n"
                
            md_output += "\n> [!IMPORTANT INSTRUCTION FOR AGENT]\n"
            md_output += "> The user needs to see the images in their chat UI. When summarizing these results in your final response or using the finish tool, you MUST include the explicit Markdown image structure (e.g. `![Generated Image 1](url)`) exactly as provided above. Do NOT omit or describe them simply as text.\n"
            
            return StepResult(output=md_output.strip(), step_type=StepType.SEARCH_WEB)
            
        except Exception as e:
            logger.exception("GeminiGenerateImageTool failed")
            return StepResult.error_result(f"Gemini image generation failed: {e}", step_type=StepType.SEARCH_WEB)
        finally:
            try:
                await page.close()
            except Exception:
                pass


class GeminiGenerateVideoTool(Tool):
    """Generate videos via gemini.google.com."""
    
    def tool_name(self) -> str:
        return "gemini_generate_video"

    def tool_description(self) -> str:
        return "Generate a video using Gemini (gemini.google.com/app). Note: The underlying profile must be logged into Google with Video Gen (Veo) permissions."

    def tool_parameters(self) -> dict[str, Any]:
        return {
            "type": "object",
            "properties": {
                "Prompt": {
                    "type": "string",
                    "description": "Visual prompt for video generation."
                },
                "ReferenceImagePath": {
                    "type": "string",
                    "description": "Optional absolute path to a local reference image for the first video frame."
                }
            },
            "required": ["Prompt"]
        }

    def execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        return asyncio.get_event_loop().run_until_complete(self.async_execute(arguments, context))

    async def async_execute(self, arguments: dict[str, Any], context: ExecutionContext) -> StepResult:
        import os
        manager = await BrowserManager.get_instance()
        prompt = arguments.get("Prompt") or arguments.get("prompt")
        ref_image = arguments.get("ReferenceImagePath") or arguments.get("referenceImagePath")
        
        if not prompt:
            return StepResult.error_result("Prompt is required", step_type=StepType.SEARCH_WEB)

        try:
            page = await manager.new_page()
            logger.info("Opening Gemini to generate video with prompt: %s", prompt)
            
            # Explicit instruction applied: MUST create a new session/chat natively first.
            new_chat_sel = '[data-test-id="new-chat-button"], button[aria-label*="New chat"], button[aria-label*="新对话"], button[aria-label*="新建对话"]'
            try:
                await page.wait_for_selector(new_chat_sel, timeout=5000)
                await page.click(new_chat_sel)
                await asyncio.sleep(2)
                logger.info("Clicked New Chat for Video Generation")
            except Exception as e:
                logger.warning(f"Could not click New Chat (might already be on new chat): {e}")
            await page.goto("https://gemini.google.com/app", wait_until="domcontentloaded", timeout=45000)
            
            input_sel = 'richtext-editor div[contenteditable="true"], div[contenteditable="true"]'
            await page.wait_for_selector(input_sel, timeout=15000)
            
            # Select '制作视频' from toolbox if available
            try:
                tool_btn_sel = 'button.toolbox-drawer-button'
                await page.wait_for_selector(tool_btn_sel, timeout=3000)
                await page.click(tool_btn_sel)
                await asyncio.sleep(1)
                menus = await page.query_selector_all('.toolbox-drawer-card button[role="menuitemcheckbox"]')
                for menu in menus:
                    text = (await menu.inner_text()).strip().lower()
                    if '制作视频' in text or '视频' in text or 'create video' in text:
                        checked = await menu.get_attribute('aria-checked')
                        if checked != 'true':
                            await menu.click()
                        break
                await page.click(tool_btn_sel)
                await asyncio.sleep(1)
            except Exception:
                pass
                
            if ref_image and os.path.exists(ref_image):
                try:
                    logger.info("Uploading reference image via synthetic paste: %s", ref_image)
                    import base64
                    import mimetypes
                    mime_type, _ = mimetypes.guess_type(ref_image)
                    if not mime_type:
                        mime_type = "image/png"
                    with open(ref_image, "rb") as f:
                        b64_data = base64.b64encode(f.read()).decode("utf-8")
                        
                    js_code = """
                    async (args) => {
                        const { b64, mimeType, selector } = args;
                        const res = await fetch(`data:${mimeType};base64,${b64}`);
                        const blob = await res.blob();
                        const file = new File([blob], 'image.jpg', { type: mimeType });
                        const dt = new DataTransfer();
                        dt.items.add(file);
                        
                        let el = document.querySelector(selector);
                        if (!el) return false;
                        
                        el.focus();
                        const pasteEvent = new ClipboardEvent('paste', { bubbles: true, cancelable: true, clipboardData: dt });
                        el.dispatchEvent(pasteEvent);
                        return true;
                    }
                    """
                    await page.evaluate(js_code, {"b64": b64_data, "mimeType": mime_type, "selector": input_sel})
                    await asyncio.sleep(4)  # Wait for it to be attached/previewed
                except Exception as e:
                    logger.warning("Failed to upload reference image: %s", e)
                
            await page.locator(input_sel).first.fill("")
            await page.locator(input_sel).first.press_sequentially(prompt, delay=50)
            
            send_sel = 'button[data-test-id="send-button"], button.send-button, button[aria-label*="Send"]'
            await page.locator(send_sel).click()
            
            # Video generation in Gemini takes a VERY long time (Veo: up to 6 minutes).
            # We use a polling loop identical to the battle-tested JS implementation:
            # 1. Wait for a new response to appear
            # 2. Keep polling until video elements are found OR processing indicators disappear
            # 3. Only return when the video is truly ready
            import time as _time
            
            before_count = len(await page.query_selector_all('message-content'))
            await asyncio.sleep(2)  # Initial wait for response to start appearing
            
            timeout_ms = 360000  # 6 minutes
            start_time = _time.time()
            videos = []
            last_resp = None
            
            while (_time.time() - start_time) * 1000 < timeout_ms:
                responses = await page.query_selector_all('message-content')
                current_count = len(responses)
                
                if current_count > before_count:
                    last_resp = responses[-1]
                    
                    # Extract any video URLs
                    videos = await last_resp.evaluate('''el => {
                        const urls = [];
                        const seen = new Set();
                        const push = (url) => { if (url && !seen.has(url)) { seen.add(url); urls.push(url); } };
                        
                        el.querySelectorAll('video[src], source[src], a[href*="video.mp4"], a[href*=".mp4"]').forEach(v => {
                            push(v.currentSrc || v.src || v.getAttribute('href') || '');
                        });
                        const parent = el.closest('model-response') || el.parentElement;
                        if (parent) {
                            parent.querySelectorAll('generated-video video[src], video[src], source[src], a[href*="video.mp4"], a[href*=".mp4"]').forEach(v => {
                                push(v.currentSrc || v.src || v.getAttribute('href') || '');
                            });
                        }
                        return urls;
                    }''')
                    
                    # Check if video is still processing
                    still_processing = await page.evaluate('''() => {
                        const parent = document.querySelector('model-response:last-of-type') || document.body;
                        return !!parent.querySelector('async-processing-chip, video.pending, .pending, [class*="processing"], [class*="loading"]');
                    }''')
                    
                    text_content = await last_resp.inner_text()
                    
                    # Condition 1: Videos found and ready
                    if videos and not still_processing:
                        logger.info("Video generation complete, found %d video(s)", len(videos))
                        break
                    
                    # Condition 2: Videos found and text indicates ready
                    if videos and ('已准备就绪' in text_content or '0:00' in text_content):
                        logger.info("Video ready (text indicator)")
                        break
                    
                    # Condition 3: No processing, no "generating" text → probably an error or text-only response
                    generating_keywords = ['正在生成视频', '需要 2-3 分钟', '稍后回来查看', 'generating', 'processing']
                    is_generating_text = any(kw in text_content for kw in generating_keywords)
                    if not still_processing and not is_generating_text and not videos:
                        # Response came back but it's not a video generation response
                        logger.warning("Response received but no video generation detected: %s", text_content[:200])
                        break
                
                await asyncio.sleep(3)  # Poll every 3 seconds
            
            # Final fallback: if we timed out but have a response, still try to extract
            if not last_resp:
                responses = await page.query_selector_all('message-content')
                if len(responses) > before_count:
                    last_resp = responses[-1]
                    
            if not last_resp:
                return StepResult.error_result("No response found from Gemini after video generation", step_type=StepType.SEARCH_WEB)
            
            if not videos:
                # One last attempt to extract videos after the loop
                videos = await last_resp.evaluate('''el => {
                    const urls = [];
                    const seen = new Set();
                    const push = (url) => { if (url && !seen.has(url)) { seen.add(url); urls.push(url); } };
                    el.querySelectorAll('video[src], source[src], a[href*="video.mp4"], a[href*=".mp4"]').forEach(v => {
                        push(v.currentSrc || v.src || v.getAttribute('href') || '');
                    });
                    const parent = el.closest('model-response') || el.parentElement;
                    if (parent) {
                        parent.querySelectorAll('generated-video video[src], video[src], source[src], a[href*="video.mp4"], a[href*=".mp4"]').forEach(v => {
                            push(v.currentSrc || v.src || v.getAttribute('href') || '');
                        });
                    }
                    return urls;
                }''')
                
            if not videos:
                text_content = await last_resp.inner_text()
                msg = f"Failed to detect generated videos. Gemini response: {text_content[:250]}"
                return StepResult(output=msg, step_type=StepType.SEARCH_WEB)
                
            import time
            import os
            final_videos = []
            for i, url in enumerate(videos, 1):
                if url.startswith("blob:"):
                    try:
                        async with page.expect_download(timeout=20000) as dl_info:
                            await page.evaluate("""url => {
                                const a = document.createElement('a');
                                a.href = url;
                                a.download = 'video.mp4';
                                document.body.appendChild(a);
                                a.click();
                                document.body.removeChild(a);
                            }""", url)
                        dl = await dl_info.value
                        save_dir = os.path.abspath("downloads")
                        os.makedirs(save_dir, exist_ok=True)
                        save_path = os.path.join(save_dir, f"gemini_vid_{int(time.time())}_{i}.mp4")
                        await dl.save_as(save_path)
                        final_videos.append(f"file://{save_path}")
                    except Exception as e:
                        logger.warning("Failed to download blob video: %s", e)
                        final_videos.append(url)
                else:
                    final_videos.append(url)
                    
            md_output = "## Gemini Generated Videos\n\n"
            for i, vid_url in enumerate(final_videos, 1):
                # Video format using fallback to link
                md_output += f"**Video {i}**: [Download/View Video]({vid_url})\n\n"
            
            md_output += "\n> [!IMPORTANT INSTRUCTION FOR AGENT]\n"
            md_output += "> The user expects to see the video links in their chat UI. Ensure you provide the Markdown links EXACTLY as above in your final response.\n"

            return StepResult(output=md_output.strip(), step_type=StepType.SEARCH_WEB)
            
        except Exception as e:
            logger.exception("GeminiGenerateVideoTool failed")
            return StepResult.error_result(f"Gemini video generation failed: {e}", step_type=StepType.SEARCH_WEB)
        finally:
            try:
                await page.close()
            except Exception:
                pass
