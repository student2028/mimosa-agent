"""
TTS (Text-to-Speech) routes — streaming via dashscope in-process.
"""

import asyncio
import hashlib
import logging
import os
import queue as _queue
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, StreamingResponse

logger = logging.getLogger(__name__)

from host.app_state import get_mimosa_state

router = APIRouter(tags=["tts"])

# ── Constants ──
from cortex.config.env import get_real_home
VOICE_SKILL_DIR = get_real_home() / ".agents" / "skills" / "voiceskill"
VOICE_IDS_FILE = VOICE_SKILL_DIR / "scripts" / "voiceids.txt"
TTS_MODEL = "cosyvoice-v3.5-plus"
TTS_API_KEY = os.environ.get("DASHSCOPE_API_KEY", "")

# ── TTS output directory (from server) ──
def _get_tts_output_dir() -> Path:
    return get_mimosa_state().cortex_dir / "tts_cache"


# Configure dashscope once at import
try:
    import dashscope
    from dashscope.audio.tts_v2 import SpeechSynthesizer, AudioFormat, ResultCallback
    dashscope.api_key = TTS_API_KEY
    dashscope.base_websocket_api_url = "wss://dashscope.aliyuncs.com/api-ws/v1/inference"
    dashscope.base_http_api_url = "https://dashscope.aliyuncs.com/api/v1"
    _TTS_AVAILABLE = True
    logger.info("TTS: dashscope loaded, streaming mode ready")
except ImportError:
    _TTS_AVAILABLE = False
    ResultCallback = object  # stub for type annotation
    logger.warning("TTS: dashscope not installed, TTS disabled")


def _load_voice_ids() -> list[dict]:
    """Parse voiceids.txt → list of {name, voice_id}."""
    if not VOICE_IDS_FILE.exists():
        return []
    voices = []
    for line in VOICE_IDS_FILE.read_text("utf-8").splitlines():
        line = line.strip()
        if not line or ":" not in line:
            continue
        name, vid = line.split(":", 1)
        voices.append({"name": name.strip(), "voice_id": vid.strip()})
    return voices


def _tts_cache_key(voice_id: str, text: str) -> str:
    return hashlib.md5(f"{voice_id}:{text}".encode("utf-8")).hexdigest()


def _iter_file(path: Path):
    """Stream cached file content."""
    with open(path, "rb") as f:
        while chunk := f.read(8192):
            yield chunk


class _StreamingCallback(ResultCallback):
    """Callback that pushes audio chunks into a queue for streaming."""

    def __init__(self, audio_queue: _queue.Queue, cache_file: Path | None):
        self._queue = audio_queue
        self._cache_file = cache_file
        self._cache_fp = None
        if cache_file:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            self._cache_fp = open(cache_file, "wb")

    def on_open(self):
        pass

    def on_data(self, data: bytes) -> None:
        self._queue.put(data)
        if self._cache_fp:
            self._cache_fp.write(data)

    def on_complete(self):
        self._queue.put(None)  # sentinel
        if self._cache_fp:
            self._cache_fp.close()
            self._cache_fp = None

    def on_error(self, message: str):
        logger.error("TTS streaming error: %s", message)
        self._queue.put(None)
        if self._cache_fp:
            self._cache_fp.close()
            self._cache_fp = None

    def on_close(self):
        if self._cache_fp:
            self._cache_fp.close()
            self._cache_fp = None


@router.get("/v1/voices")
async def list_voices():
    return {"voices": _load_voice_ids()}


@router.post("/v1/tts")
async def text_to_speech(request: Request):
    """Generate TTS audio with real-time streaming."""
    if not _TTS_AVAILABLE:
        return JSONResponse({"error": "dashscope not installed"}, status_code=503)

    body = await request.json()
    voice_id = body.get("voice_id", "")
    text = body.get("text", "")

    if not voice_id or not text:
        return JSONResponse({"error": "voice_id and text required"}, status_code=400)

    text = text[:2000]
    tts_dir = _get_tts_output_dir()
    tts_dir.mkdir(parents=True, exist_ok=True)

    # Check cache
    cache_key = _tts_cache_key(voice_id, text)
    cached_file = tts_dir / f"{cache_key}.mp3"

    if cached_file.exists() and cached_file.stat().st_size > 0:
        logger.info("TTS cache hit: %s", cache_key[:8])
        return StreamingResponse(
            _iter_file(cached_file),
            media_type="audio/mpeg",
            headers={"Content-Disposition": 'inline; filename="tts.mp3"'},
        )

    # Stream new TTS via callback
    audio_q: _queue.Queue = _queue.Queue()
    callback = _StreamingCallback(audio_q, cached_file)

    try:
        synthesizer = SpeechSynthesizer(
            model=TTS_MODEL,
            voice=voice_id,
            callback=callback,
        )
        logger.info("TTS streaming: voice=%s text=%s...", voice_id[:30], text[:30])

        loop = asyncio.get_running_loop()

        def _run_synthesis():
            try:
                synthesizer.streaming_call(text)
                synthesizer.streaming_complete()
            except Exception as exc:
                logger.error("TTS synthesis thread error: %s", exc)
                audio_q.put(None)

        synthesis_future = loop.run_in_executor(None, _run_synthesis)

        async def audio_stream():
            try:
                while True:
                    try:
                        chunk = await loop.run_in_executor(None, lambda: audio_q.get(timeout=30))
                        if chunk is None:
                            break
                        yield chunk
                    except _queue.Empty:
                        break
            finally:
                await synthesis_future

        return StreamingResponse(
            audio_stream(),
            media_type="audio/mpeg",
            headers={"Content-Disposition": 'inline; filename="tts.mp3"'},
        )

    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.error("TTS error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)


@router.get("/v1/tts/stream")
async def tts_stream_get(voice_id: str, text: str):
    """GET-based TTS for direct URL streaming (just_audio / <audio> tag)."""
    if not _TTS_AVAILABLE:
        return JSONResponse({"error": "dashscope not installed"}, status_code=503)
    if not voice_id or not text:
        return JSONResponse({"error": "voice_id and text required"}, status_code=400)

    text = text[:2000]
    tts_dir = _get_tts_output_dir()
    tts_dir.mkdir(parents=True, exist_ok=True)

    cache_key = _tts_cache_key(voice_id, text)
    cached_file = tts_dir / f"{cache_key}.mp3"

    if cached_file.exists() and cached_file.stat().st_size > 0:
        logger.info("TTS stream cache hit: %s", cache_key[:8])
        return StreamingResponse(
            _iter_file(cached_file),
            media_type="audio/mpeg",
        )

    audio_q: _queue.Queue = _queue.Queue()
    callback = _StreamingCallback(audio_q, cached_file)

    try:
        synthesizer = SpeechSynthesizer(model=TTS_MODEL, voice=voice_id, callback=callback)
        logger.info("TTS stream: voice=%s text=%s...", voice_id[:30], text[:30])

        loop = asyncio.get_running_loop()

        def _run():
            try:
                synthesizer.streaming_call(text)
                synthesizer.streaming_complete()
            except Exception as exc:
                logger.error("TTS stream thread error: %s", exc)
                audio_q.put(None)

        synthesis_future = loop.run_in_executor(None, _run)

        async def audio_stream():
            try:
                while True:
                    try:
                        chunk = await loop.run_in_executor(None, lambda: audio_q.get(timeout=30))
                        if chunk is None:
                            break
                        yield chunk
                    except _queue.Empty:
                        break
            finally:
                await synthesis_future

        return StreamingResponse(audio_stream(), media_type="audio/mpeg")

    except (Exception, BaseException) as e:
        if isinstance(e, (KeyboardInterrupt, asyncio.CancelledError)):
            raise
        logger.error("TTS stream error: %s", e)
        return JSONResponse({"error": str(e)}, status_code=500)
