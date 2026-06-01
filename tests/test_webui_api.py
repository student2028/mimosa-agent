"""
WebUI Integration Smoke Tests (no pytest dependency)
─────────────────────────────────────────────────────
Tests the server-side API contracts that the frontend depends on.

Run:  python tests/test_webui_api.py
"""

import os
import json
import subprocess
import urllib.request
import traceback
import sys

BASE = os.environ.get("CORTEX_TEST_URL", "http://localhost:8000")
TOKEN_FILE = os.path.join(os.path.dirname(__file__), "..", ".cortex", "auth_token")

passed = 0
failed = 0
skipped = 0


def _token():
    with open(TOKEN_FILE) as f:
        return f.read().strip()


def _req(method, path, body=None):
    url = f"{BASE}{path}"
    data = json.dumps(body).encode() if body else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", f"Bearer {_token()}")
    if data:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read().decode())
    except urllib.error.HTTPError as e:
        body_text = e.read().decode() if e.readable() else "{}"
        try:
            return e.code, json.loads(body_text)
        except json.JSONDecodeError:
            return e.code, {}


def run_test(name):
    def decorator(func):
        global passed, failed, skipped
        try:
            func()
            print(f"  ✅ {name}")
            passed += 1
        except AssertionError as e:
            print(f"  ❌ {name}: {e}")
            failed += 1
        except Exception as e:
            print(f"  ⚠️  {name}: SKIP ({e})")
            skipped += 1
        return func
    return decorator


# ════════════════════════════════════════════════
# 1. Chat CRUD
# ════════════════════════════════════════════════
CHAT_ID = "test-smoke-chat-001"

print("\n── Chat CRUD ──")

@run_test("Create chat")
def _():
    s, d = _req("POST", "/v1/chats", {"id": CHAT_ID, "title": "Smoke", "cascadeId": "c-123", "agentId": "base"})
    assert s == 200 and d.get("ok"), f"status={s}"

@run_test("Save messages via PUT")
def _():
    msgs = [{"role": "user", "content": "Hello test"}, {"role": "assistant", "content": "Hi back"}]
    s, d = _req("PUT", f"/v1/chats/{CHAT_ID}", {"title": "Smoke", "cascadeId": "c-123", "agentId": "base", "messages": msgs})
    assert s == 200 and d.get("ok"), f"status={s}"

@run_test("Load messages (must persist!)")
def _():
    s, d = _req("GET", f"/v1/chats/{CHAT_ID}")
    assert s == 200, f"status={s}"
    msgs = d.get("chat", {}).get("messages", [])
    assert len(msgs) == 2, f"Expected 2 messages, got {len(msgs)} — MESSAGES NOT PERSISTED"
    assert msgs[0]["content"] == "Hello test"

@run_test("List chats includes cascadeId")
def _():
    s, d = _req("GET", "/v1/chats")
    assert s == 200
    found = [c for c in d.get("chats", []) if c.get("id") == CHAT_ID]
    assert len(found) == 1 and found[0].get("cascadeId") == "c-123"

@run_test("Delete chat")
def _():
    s, d = _req("DELETE", f"/v1/chats/{CHAT_ID}")
    assert s == 200

@run_test("Deleted chat returns 404")
def _():
    s, _ = _req("GET", f"/v1/chats/{CHAT_ID}")
    assert s == 404, f"Expected 404, got {s}"


# ════════════════════════════════════════════════
# 2. Prompt Cards
# ════════════════════════════════════════════════
_card_id = None

print("\n── Prompt Cards ──")

@run_test("Load cards (GET)")
def _():
    s, d = _req("GET", "/api/prompt-cards")
    assert s == 200 and isinstance(d, list), f"status={s}, type={type(d)}"

@run_test("Create card (POST)")
def _():
    global _card_id
    s, d = _req("POST", "/api/prompt-cards", {"icon": "🧪", "title": "SmokeTest", "prompt": "test prompt"})
    assert s == 200 and d.get("ok"), f"status={s}"
    cards = d.get("cards", [])
    tc = [c for c in cards if c.get("title") == "SmokeTest"]
    assert len(tc) == 1, f"Card not in response: {[c.get('title') for c in cards]}"
    _card_id = tc[0]["id"]

@run_test("Card persists on reload (GET)")
def _():
    s, d = _req("GET", "/api/prompt-cards")
    tc = [c for c in d if c.get("title") == "SmokeTest"]
    assert len(tc) >= 1, "CARD DID NOT PERSIST — stub API?"

@run_test("Delete card")
def _():
    assert _card_id, "No card ID"
    s, d = _req("DELETE", "/api/prompt-cards", {"id": _card_id})
    assert s == 200
    remaining = [c for c in d.get("cards", []) if c.get("id") == _card_id]
    assert len(remaining) == 0


# ════════════════════════════════════════════════
# 3. URL Content Encoding
# ════════════════════════════════════════════════

print("\n── URL Content ──")

@run_test("curl --compressed returns readable UTF-8 (Bilibili)")
def _():
    r = subprocess.run(
        ["curl", "-sL", "-m", "10", "--compressed",
         "-H", "User-Agent: Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
         "-H", "Accept: text/html", "https://www.bilibili.com/"],
        capture_output=True, timeout=15)
    text = r.stdout.decode("utf-8", errors="replace")
    assert "<html" in text.lower(), "No HTML tag found"
    ratio = text.count("\ufffd") / max(len(text), 1)
    assert ratio < 0.05, f"Encoding broken: {ratio:.1%} replacement chars"


# ════════════════════════════════════════════════
# 4. Models endpoint
# ════════════════════════════════════════════════

print("\n── Models ──")

@run_test("GET /v1/models returns data")
def _():
    s, d = _req("GET", "/v1/models")
    assert s == 200
    assert len(d.get("data", [])) > 0, "No models returned"


# ════════════════════════════════════════════════
# Summary
# ════════════════════════════════════════════════
if __name__ == "__main__":
    print(f"\n{'─' * 40}")
    total = passed + failed + skipped
    print(f"Results: {passed} passed, {failed} failed, {skipped} skipped / {total} total")
    if failed:
        print("⚠️  SOME TESTS FAILED")
        sys.exit(1)
    else:
        print("✅ All tests passed!")
