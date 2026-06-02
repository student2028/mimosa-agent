"""Local filesystem and remote image proxy routes."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path
from urllib.parse import unquote, urlparse

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import FileResponse, JSONResponse, Response

logger = logging.getLogger(__name__)

router = APIRouter(tags=["files"])


def _collect_allowed_fs_roots() -> list[str]:
    env_roots = os.environ.get(
        "CORTEX_ALLOWED_FS_ROOTS",
        "~/Desktop,~/Downloads,~/Documents,~/Pictures,~/tmp",
    )
    allowed_roots = [
        os.path.abspath(os.getcwd()),
        "/tmp",
        os.path.abspath(os.path.expanduser("~/.gemini")),
    ]
    for r in env_roots.split(","):
        if r.strip():
            allowed_roots.append(os.path.abspath(os.path.expanduser(r.strip())))

    cwd = os.getcwd()
    m = re.match(r"^(/Users/[^/]+)", cwd) or re.match(r"^(/home/[^/]+)", cwd)
    if m:
        allowed_roots.append(m.group(1))

    try:
        from cortex.state.session import get_session_manager

        sm = get_session_manager()
        with sm._lock:
            for state_session in sm._sessions.values():
                wd = state_session.runtime_context.get("workdir")
                if wd and isinstance(wd, str):
                    allowed_roots.append(os.path.abspath(wd))

        if sm._db is not None:
            for meta in sm._db.list_sessions():
                raw_ctx = meta.get("execution_context", {})
                if isinstance(raw_ctx, str):
                    try:
                        ctx = json.loads(raw_ctx)
                    except json.JSONDecodeError:
                        ctx = {}
                else:
                    ctx = raw_ctx
                if isinstance(ctx, dict):
                    wd = ctx.get("workdir")
                    if wd and isinstance(wd, str):
                        allowed_roots.append(os.path.abspath(wd))
    except Exception as e:
        logger.warning("Error fetching session workdirs for fs proxy: %s", e)

    return allowed_roots


def _proxy_image_host_allowed(hostname: str) -> bool:
    h = (hostname or "").lower()
    if not h or h == "localhost":
        return False
    for suffix in (
        ".baidu.com",
        ".bdimg.com",
        ".bdstatic.com",
        ".xhscdn.com",
        ".xhscdn.net",
        ".xiaohongshu.com",
        ".127.net",
        ".qpic.cn",
        ".gtimg.cn",
    ):
        if h.endswith(suffix) or h == suffix[1:]:
            return True
    return False


def _proxy_image_referer(parsed) -> str:
    host = (parsed.hostname or "").lower()
    if "xiaohongshu" in host or "xhscdn" in host or host.endswith(".127.net"):
        return "https://www.xiaohongshu.com/"
    return "https://baike.baidu.com/"


@router.get("/v1/fs")
async def serve_local_file(path: str):
    """Serve a local file if it is within allowed workspace/temporary boundaries."""
    if not path or not os.path.exists(path):
        return JSONResponse({"error": "File not found"}, status_code=404)

    resolved = os.path.abspath(path)
    if not os.path.isfile(resolved):
        return JSONResponse({"error": "Not a file"}, status_code=400)

    allowed_roots = _collect_allowed_fs_roots()
    is_allowed = any(
        resolved.startswith(root + os.sep) or resolved == root for root in allowed_roots
    )
    if not is_allowed:
        return JSONResponse({"error": "Path access denied"}, status_code=403)

    return FileResponse(resolved)


@router.get("/v1/proxy-image")
async def proxy_remote_image(url: str):
    """Fetch a remote image with browser-like headers for hotlink-protected CDNs."""
    raw = unquote((url or "").strip())
    if not raw:
        return JSONResponse({"error": "missing url"}, status_code=400)
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https"):
        return JSONResponse({"error": "invalid scheme"}, status_code=400)
    if not _proxy_image_host_allowed(parsed.hostname or ""):
        return JSONResponse({"error": "host not allowed"}, status_code=403)

    referer = _proxy_image_referer(parsed)
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
            "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
        ),
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
        "Referer": referer,
    }
    host = (parsed.hostname or "").lower()
    if "xiaohongshu" in host or "xhscdn" in host or host.endswith(".127.net"):
        headers["Origin"] = "https://www.xiaohongshu.com"
    timeout = httpx.Timeout(20.0, connect=10.0)
    try:
        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            limits=httpx.Limits(max_connections=20),
        ) as client:
            r = await client.get(raw, headers=headers)
    except httpx.HTTPError as e:
        logger.warning("proxy-image fetch failed: %s", e)
        return JSONResponse({"error": "upstream fetch failed"}, status_code=502)

    if not _proxy_image_host_allowed(r.url.host or ""):
        return JSONResponse({"error": "redirect target not allowed"}, status_code=502)
    if r.status_code != 200:
        return JSONResponse(
            {"error": "upstream failed", "status": r.status_code},
            status_code=502,
        )

    body = r.content
    if len(body) > 15 * 1024 * 1024:
        return JSONResponse({"error": "response too large"}, status_code=413)

    ct = (r.headers.get("content-type") or "").split(";")[0].strip().lower()
    if ct and not (
        ct.startswith("image/")
        or ct in ("application/octet-stream", "binary/octet-stream")
    ):
        return JSONResponse({"error": "not an image"}, status_code=502)

    return Response(
        content=body,
        media_type=ct if ct.startswith("image/") else "image/jpeg",
    )


@router.get("/v1/browse-dir")
async def browse_directory(request: Request):
    """Browse server directories for the workdir picker UI."""
    path = request.query_params.get("path", "").strip()
    if not path:
        path = str(Path.home() / "code")
    target = Path(path).expanduser().resolve()
    if not target.exists() or not target.is_dir():
        target = Path.home()
    dirs = []
    try:
        for entry in sorted(target.iterdir()):
            if entry.name.startswith("."):
                continue
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": str(entry)})
    except PermissionError:
        pass
    parent = str(target.parent) if target != target.parent else None
    return {
        "current": str(target),
        "parent": parent,
        "dirs": dirs,
    }


@router.post("/v1/create-dir")
async def create_directory(request: Request):
    """Create a new directory."""
    import fastapi

    try:
        data = await request.json()
        parent = data.get("parent", "").strip()
        name = data.get("name", "").strip()
        if not parent or not name:
            raise fastapi.HTTPException(status_code=400, detail="Missing parent or name")
        target = Path(parent).expanduser().resolve() / name
        target.mkdir(parents=True, exist_ok=True)
        return {"ok": True, "path": str(target)}
    except fastapi.HTTPException:
        raise
    except Exception as e:
        raise fastapi.HTTPException(status_code=500, detail=str(e)) from e
