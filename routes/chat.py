"""
Chat completions (SSE) — primary agent conversation endpoint.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid
from pathlib import Path
from typing import Any

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

logger = logging.getLogger(__name__)

router = APIRouter(tags=["chat"])


def coerce_message_text(content: Any) -> str:
    """Flatten a request message content payload into plain text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text_parts: list[str] = []
        for part in content:
            if isinstance(part, dict):
                part_type = part.get("type")
                if part_type == "text":
                    text = part.get("text", "")
                    if text:
                        text_parts.append(str(text))
                elif part_type == "image_url":
                    url_info = part.get("image_url", {})
                    if isinstance(url_info, dict):
                        url_val = url_info.get("url", "")
                        if url_val:
                            trunc_url = url_val[:30] + "..." if len(url_val) > 40 else url_val
                            text_parts.append(f"[Image provided via UI: {trunc_url}]")
        return "\n".join(text_parts).strip()
    return ""


# Backward-compatible alias for tests importing from server
_coerce_message_text = coerce_message_text


def _save_uploaded_images(raw_images: list[dict]) -> tuple[list[dict], list[str]]:
    import base64 as _b64
    import mimetypes

    upload_dir = get_mimosa_state().cortex_dir / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)

    enriched: list[dict] = []
    saved_paths: list[str] = []

    for img in raw_images:
        try:
            ext = mimetypes.guess_extension(img["mime"]) or ".png"
            if ext == ".jpeg":
                ext = ".jpg"
            filename = f"upload_{uuid.uuid4().hex[:12]}{ext}"
            filepath = upload_dir / filename
            filepath.write_bytes(_b64.b64decode(img["base64"]))
            enriched.append({**img, "local_path": str(filepath)})
            saved_paths.append(str(filepath))
        except (Exception, BaseException) as e:
            if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
                raise
            logger.warning("Failed to save uploaded image: %s", e)
            enriched.append(img)

    return enriched, saved_paths


async def _transcribe_audio_asr(audio_data: dict) -> str:
    import base64 as _b64
    import mimetypes

    from host.app_state import get_mimosa_state

    api_key = os.environ.get("SILICON_API_KEY", "")
    if not api_key:
        logger.warning("ASR: SILICON_API_KEY not configured")
        return ""

    asr_model = os.environ.get("ASR_MODEL", "FunAudioLLM/SenseVoiceSmall")
    mime = audio_data.get("mime", "audio/webm")
    clean_mime = mime.split(";", 1)[0] if ";" in mime else mime
    ext = mimetypes.guess_extension(clean_mime) or ".webm"
    if ext == ".oga":
        ext = ".ogg"

    audio_bytes = _b64.b64decode(audio_data["base64"])
    audio_dir = get_mimosa_state().cortex_dir / "uploads"
    audio_dir.mkdir(parents=True, exist_ok=True)
    audio_path = audio_dir / f"voice_{uuid.uuid4().hex[:12]}{ext}"

    try:
        audio_path.write_bytes(audio_bytes)
        async with httpx.AsyncClient(timeout=30.0) as client:
            with open(audio_path, "rb") as f:
                files = {"file": (audio_path.name, f, clean_mime)}
                data = {"model": asr_model, "response_format": "json"}
                headers = {"Authorization": f"Bearer {api_key}"}
                resp = await client.post(
                    "https://api.siliconflow.cn/v1/audio/transcriptions",
                    headers=headers,
                    files=files,
                    data=data,
                )
            if resp.status_code == 200:
                result = resp.json()
                text = result.get("text", "").strip()
                logger.info("ASR (%s): %d bytes → %r", asr_model, len(audio_bytes), text[:60])
                return text
            logger.error("ASR API error %d: %s", resp.status_code, resp.text[:200])
            return ""
    except Exception as e:
        logger.error("ASR request failed: %s", e)
        return ""
    finally:
        try:
            audio_path.unlink(missing_ok=True)
        except OSError:
            pass


@router.post("/v1/chat/completions")
async def chat_completions(request: Request):
    import server
    from cortex.config.settings import CascadeConfig

    body = await request.json()
    if not server.MODEL_OPTIONS:
        return JSONResponse({"error": "no models configured"}, status_code=503)
    messages = body.get("messages", [])
    cascade_id = body.get("cascade_id") or uuid.uuid4().hex[:16]
    explicit_prompt_append = str(body.get("system_prompt_append") or "").strip()
    agent_id = str(body.get("agent_id") or "").strip()
    workdir = str(body.get("workdir") or "").strip()
    if workdir:
        expanded_workdir = os.path.expanduser(workdir)
        if not os.path.isdir(expanded_workdir):
            logger.warning("Incoming workdir %r is not a valid directory on server. Resetting to default.", workdir)
            workdir = ""
        else:
            workdir = os.path.abspath(expanded_workdir)
    model, bound_profile = server._resolve_runner_model(body.get("model"), agent_id=agent_id)
    system_parts = [
        text
        for text in (
            coerce_message_text(m.get("content", ""))
            for m in messages
            if m.get("role") == "system"
        )
        if text
    ]

    user_msg = ""
    user_images: list[dict] | None = None
    user_audio: dict | None = None
    for m in reversed(messages):
        if m.get("role") == "user":
            content = m.get("content", "")
            if isinstance(content, list):
                text_parts = [p.get("text", "") for p in content if p.get("type") == "text"]
                user_msg = " ".join(text_parts)
                raw_images = []
                for p in content:
                    if p.get("type") == "image_url":
                        url = (p.get("image_url") or {}).get("url", "")
                        if url.startswith("data:") and ";base64," in url:
                            header, b64data = url.split(";base64,", 1)
                            mime = header[len("data:"):]
                            raw_images.append({"base64": b64data, "mime": mime})
                    elif p.get("type") == "audio":
                        audio_url = (p.get("audio") or {}).get("url", "")
                        audio_duration = (p.get("audio") or {}).get("duration", 0)
                        if audio_url.startswith("data:") and ";base64," in audio_url:
                            header, b64data = audio_url.split(";base64,", 1)
                            mime = header[len("data:"):]
                            user_audio = {"base64": b64data, "mime": mime, "duration": audio_duration}
                if raw_images:
                    user_images = raw_images
            else:
                user_msg = content
            break

    logger.info(
        "[Voice Debug] user_msg=%r (len=%d), has_audio=%s, has_images=%s",
        (user_msg[:60] if user_msg else ""),
        len(user_msg) if isinstance(user_msg, str) else 0,
        user_audio is not None,
        user_images is not None,
    )

    if user_audio:
        try:
            transcribed = await _transcribe_audio_asr(user_audio)
            if transcribed:
                user_msg = transcribed
                logger.info("ASR transcription: %s", transcribed[:80])
            else:
                user_msg = user_msg or "(语音消息转写失败)"
        except Exception as e:
            logger.error("ASR transcription failed: %s", e)
            user_msg = user_msg or "(语音消息转写失败)"

    if not user_msg and not user_images:
        return JSONResponse({"error": "No user message found"}, status_code=400)

    if not user_msg and user_images:
        user_msg = "请分析这张图片"

    if user_images:
        user_images, saved_paths = _save_uploaded_images(user_images)
        if saved_paths:
            paths_note = "\n".join(f"- `{p}`" for p in saved_paths)
            user_msg = (
                f"{user_msg}\n\n"
                f"[_系统注：用户上传了图片。作为多模态模型，你已能直接看清内容，优先使用原生视觉分析。除非用户明确要求用代码编辑/裁剪图片，否则绝不要对以下本地路径使用 OCR/读取工具：\n{paths_note}]"
            )

    request_prompt_append = "\n\n".join(
        part for part in [explicit_prompt_append, *system_parts] if part
    )

    if body.get("artifacts_mode", False):
        base_dir = workdir if workdir else str(Path.home() / "code")
        artifacts_dir = str(Path(base_dir) / "artifacts")
        Path(artifacts_dir).mkdir(parents=True, exist_ok=True)
        artifacts_note = (
            f"\n\n[_系统注：Artifacts 模式已开启_]\n"
            f"请将你接下来编写或修改的所有**全新或长篇的代码文件、独立图文、项目配置等工作产物**存放并写入到专属目录 `{artifacts_dir}` 中。\n"
            f"你需要保持当前工程根目录的极度整洁！任何实质性修改必须在该 artifacts 目录下操作。"
        )
        request_prompt_append = request_prompt_append + artifacts_note

    allowed_tools = body.get("allowed_tools")
    skills = body.get("skills")
    history_msgs = [
        {"role": m.get("role"), "content": coerce_message_text(m.get("content", ""))}
        for m in messages
        if m.get("role") in ("user", "assistant") and coerce_message_text(m.get("content", ""))
    ]
    if history_msgs and history_msgs[-1]["role"] == "user":
        history_msgs = history_msgs[:-1]

    max_history_len = CascadeConfig().prompt.max_history_messages
    if max_history_len > 0 and history_msgs and len(history_msgs) > max_history_len:
        history_msgs = history_msgs[-max_history_len:]

    chat_mode = server._normalize_chat_mode(body.get("mode"))

    runner = server.StreamingAgentRunner(
        model=model,
        cascade_id=cascade_id,
        system_prompt_append=request_prompt_append,
        agent_id=agent_id,
        allowed_tools=list(allowed_tools) if isinstance(allowed_tools, list) else None,
        skills=list(skills) if isinstance(skills, list) else None,
        history_messages=history_msgs if history_msgs else None,
        mode=chat_mode,
        public_base_url=server._infer_public_base_url(request),
        workdir=workdir,
        deps=server.build_runner_deps(),
    )
    if bound_profile:
        runner._cached_profile = bound_profile
        runner._cached_profile_agent_id = agent_id

    return StreamingResponse(
        runner.run_and_stream(user_msg, images=user_images),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
