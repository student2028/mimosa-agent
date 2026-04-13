"""App-triggered WeChat iLink QR login — mirrors weixin-agent-sdk HTTP flow."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
import os
import secrets
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Query

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/channels/wechat", tags=["wechat-channel"])

FIXED_BASE = "https://ilinkai.weixin.qq.com"
SESSION_TTL_SEC = 600
START_COOLDOWN_SEC = 12.0
GET_QRCODE_TIMEOUT = 10.0
POLL_TIMEOUT = 38.0


def _state_dir() -> Path:
    explicit = (
        os.environ.get("MIMOSA_STATE_DIR", "").strip()
        or os.environ.get("OPENCLAW_STATE_DIR", "").strip()
        or os.environ.get("CLAWDBOT_STATE_DIR", "").strip()
    )
    if explicit:
        return Path(explicit)
    return Path.home() / ".mimosa"


def _weixin_root() -> Path:
    d = _state_dir() / "mimosa-weixin"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _legacy_weixin_root() -> Path:
    return _state_dir() / "openclaw-weixin"


def _load_route_tag() -> str | None:
    candidates = [
        (_state_dir() / "mimosa.json", "mimosa-weixin"),
        (_state_dir() / "openclaw.json", "openclaw-weixin"),
    ]
    for cfg, section_name in candidates:
        try:
            if not cfg.is_file():
                continue
            raw = json.loads(cfg.read_text("utf-8"))
            section = (raw.get("channels") or {}).get(section_name)
            if not section:
                continue
            tag = section.get("routeTag")
            if isinstance(tag, int):
                return str(tag)
            if isinstance(tag, str) and tag.strip():
                return tag.strip()
        except (OSError, json.JSONDecodeError, TypeError):
            continue
    return None


def _random_wechat_uin() -> str:
    u32 = int.from_bytes(secrets.token_bytes(4), "big")
    return base64.b64encode(str(u32).encode("utf-8")).decode("ascii")


def _get_headers() -> dict[str, str]:
    h: dict[str, str] = {"X-WECHAT-UIN": _random_wechat_uin()}
    rt = _load_route_tag()
    if rt:
        h["SKRouteTag"] = rt
    return h


async def _api_get_json(
    client: httpx.AsyncClient, base: str, endpoint: str, timeout: float
) -> dict[str, Any]:
    base_u = base.rstrip("/") + "/"
    url = urllib.parse.urljoin(base_u, endpoint)
    r = await client.get(url, headers=_get_headers(), timeout=timeout)
    if not r.is_success:
        raise httpx.HTTPStatusError(
            f"{r.status_code}: {r.text[:500]}", request=r.request, response=r
        )
    text = (r.text or "").strip()
    if not text:
        raise ValueError("empty response body from weixin")
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ValueError(f"invalid JSON from weixin: {text[:200]}") from e
    ret = data.get("ret")
    if ret is not None and ret != 0:
        err = data.get("errmsg") or data.get("message") or str(data)
        raise ValueError(f"weixin API ret={ret}: {err}")
    return data


def _normalize_account_id(raw: str) -> str:
    return raw.strip().lower().replace("@", "-").replace(".", "-")


def _save_weixin_account(
    ilink_bot_id: str,
    bot_token: str,
    baseurl: str | None,
    ilink_user_id: str | None,
) -> str:
    aid = _normalize_account_id(ilink_bot_id)
    acc_dir = _weixin_root() / "accounts"
    acc_dir.mkdir(parents=True, exist_ok=True)
    data: dict[str, Any] = {
        "token": bot_token.strip(),
        "savedAt": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    if baseurl and str(baseurl).strip():
        data["baseUrl"] = str(baseurl).strip()
    if ilink_user_id and str(ilink_user_id).strip():
        data["userId"] = str(ilink_user_id).strip()
    p = acc_dir / f"{aid}.json"
    p.write_text(json.dumps(data, indent=2), encoding="utf-8")
    try:
        p.chmod(0o600)
    except OSError:
        pass
    idx = _weixin_root() / "accounts.json"
    idx.write_text(json.dumps([aid], indent=2), encoding="utf-8")
    try:
        idx.chmod(0o600)
    except OSError:
        pass
    logger.info("WeChat account saved for app QR login: %s", aid)
    return aid


@dataclass
class _LoginSession:
    session_id: str
    qrcode: str
    qrcode_url: str
    poll_base: str
    created: float
    bot_type: str = "3"
    done: bool = False
    account_id: str | None = None
    error: str | None = None
    qr_refresh_count: int = 0


_sessions: dict[str, _LoginSession] = {}
_last_start_monotonic: float = 0.0
_lock = asyncio.Lock()
_MAX_QR_REFRESH = 3


def _purge_sessions() -> None:
    now = time.time()
    dead = [k for k, s in _sessions.items() if now - s.created > SESSION_TTL_SEC]
    for k in dead:
        _sessions.pop(k, None)


def _wechat_login_link_response(url: str) -> dict[str, str]:
    """Expose stable keys; qrcode_url is legacy alias (same string as login_url)."""
    u = str(url).strip()
    return {"login_url": u, "qrcode_url": u}


def _pick_login_urls(data: dict[str, Any]) -> tuple[str, str | None]:
    """Pick the best URL to open: `url` / jump fields first, else liteapp `qrcode_img_content`."""
    primary_keys = (
        "url",
        "jump_url",
        "deeplink",
        "wx_url",
        "open_url",
        "scheme_url",
    )
    primary: str | None = None
    for key in primary_keys:
        v = data.get(key)
        if isinstance(v, str) and v.strip():
            primary = v.strip()
            break
    lite_v = data.get("qrcode_img_content")
    lite = str(lite_v).strip() if lite_v else ""
    if not primary and lite:
        primary = lite
    secondary: str | None = None
    if primary and lite and lite != primary:
        secondary = lite
    if not primary:
        return "", None
    return primary, secondary


def _login_start_json(
    sid: str, open_primary: str, open_secondary: str | None
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "status": "ok",
        "session_id": sid,
        **_wechat_login_link_response(open_primary),
        "expires_in_seconds": 300,
        "message": "优先点「用微信打开」；若未唤起再试浏览器或复制链接",
    }
    if open_secondary:
        out["liteapp_url"] = open_secondary
    return out


@router.post("/login-qr/start")
async def wechat_login_qr_start() -> dict[str, Any]:
    """Start WeChat iLink login; returns a liteapp URL to open in browser / WeChat (not an image URL)."""
    global _last_start_monotonic
    async with _lock:
        _purge_sessions()
        now_m = time.monotonic()
        if now_m - _last_start_monotonic < START_COOLDOWN_SEC:
            raise HTTPException(
                status_code=429,
                detail=f"请求过频，请 {START_COOLDOWN_SEC:.0f} 秒后再试",
            )
        _last_start_monotonic = now_m
        try:
            async with httpx.AsyncClient() as client:
                data = await _api_get_json(
                    client,
                    FIXED_BASE,
                    "ilink/bot/get_bot_qrcode?bot_type=3",
                    GET_QRCODE_TIMEOUT,
                )
        except (httpx.HTTPError, json.JSONDecodeError, ValueError, OSError) as e:
            logger.exception("fetch wechat QR failed: %s", e)
            raise HTTPException(status_code=502, detail=f"获取微信二维码失败: {e}") from e
        qrcode = data.get("qrcode")
        open_primary, open_secondary = _pick_login_urls(data)
        if not qrcode or not open_primary:
            raise HTTPException(
                status_code=502,
                detail="微信接口未返回完整二维码数据",
            )
        sid = secrets.token_urlsafe(16)
        _sessions[sid] = _LoginSession(
            session_id=sid,
            qrcode=str(qrcode),
            qrcode_url=open_primary,
            poll_base=f"{FIXED_BASE}/",
            created=time.time(),
        )
        return _login_start_json(sid, open_primary, open_secondary)


@router.get("/login-qr/status")
async def wechat_login_qr_status(
    session_id: str = Query(..., min_length=8),
) -> dict[str, Any]:
    """Poll login progress and persist credentials to the local WeChat channel state directory."""
    _purge_sessions()
    sess = _sessions.get(session_id)
    if not sess:
        raise HTTPException(status_code=404, detail="会话不存在或已过期，请重新获取二维码")
    if time.time() - sess.created > SESSION_TTL_SEC:
        _sessions.pop(session_id, None)
        raise HTTPException(status_code=404, detail="会话已超时")
    if sess.done and sess.account_id:
        return {
            "status": "confirmed",
            "account_id": sess.account_id,
            "message": "登录成功，微信 Channel 可使用新凭证",
        }
    if sess.error:
        return {"status": "error", "message": sess.error}

    try:
        enc = urllib.parse.quote(sess.qrcode, safe="")
        async with httpx.AsyncClient() as client:
            st = await _api_get_json(
                client,
                sess.poll_base.rstrip("/"),
                f"ilink/bot/get_qrcode_status?qrcode={enc}",
                POLL_TIMEOUT,
            )
    except (httpx.HTTPError, json.JSONDecodeError, ValueError, OSError) as e:
        logger.warning("poll wechat QR: %s", e)
        return {"status": "pending", "message": "网络波动，继续等待"}

    code = st.get("status")
    if code == "wait":
        return {"status": "pending", "message": "等待扫码"}
    if code == "scaned":
        return {"status": "scanned", "message": "已扫码，请在微信中确认"}
    if code == "scaned_but_redirect":
        host = st.get("redirect_host")
        if host:
            sess.poll_base = f"https://{host}/"
        return {"status": "pending", "message": "连接中"}
    if code == "expired":
        sess.qr_refresh_count += 1
        if sess.qr_refresh_count > _MAX_QR_REFRESH:
            sess.error = "二维码多次过期，请重新获取"
            return {"status": "expired", "message": sess.error}
        try:
            async with httpx.AsyncClient() as client:
                data = await _api_get_json(
                    client,
                    FIXED_BASE,
                    f"ilink/bot/get_bot_qrcode?bot_type={sess.bot_type}",
                    GET_QRCODE_TIMEOUT,
                )
            qrcode = data.get("qrcode")
            open_primary, open_secondary = _pick_login_urls(data)
            if qrcode and open_primary:
                sess.qrcode = str(qrcode)
                sess.qrcode_url = open_primary
                sess.created = time.time()
                out: dict[str, Any] = {
                    "status": "refresh",
                    **_wechat_login_link_response(open_primary),
                    "message": "登录链接已更新，请用微信或浏览器重新打开",
                }
                if open_secondary:
                    out["liteapp_url"] = open_secondary
                return out
        except (httpx.HTTPError, json.JSONDecodeError, ValueError, OSError) as e:
            logger.warning("refresh QR: %s", e)
        return {"status": "expired", "message": "二维码已过期，请重新点击获取"}

    if code == "confirmed":
        bot_id = st.get("ilink_bot_id")
        bot_token = st.get("bot_token")
        if not bot_id or not bot_token:
            sess.error = "登录确认但缺少账号信息"
            return {"status": "error", "message": sess.error}
        try:
            aid = _save_weixin_account(
                str(bot_id),
                str(bot_token),
                st.get("baseurl"),
                st.get("ilink_user_id"),
            )
        except OSError as e:
            logger.exception("save wechat account: %s", e)
            raise HTTPException(status_code=500, detail=f"保存登录信息失败: {e}") from e
        sess.done = True
        sess.account_id = aid
        _sessions.pop(session_id, None)
        return {
            "status": "confirmed",
            "account_id": aid,
            "message": "登录成功",
        }

    return {"status": "pending", "message": f"状态: {code}"}
