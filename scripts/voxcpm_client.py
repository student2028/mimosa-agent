#!/usr/bin/env python3
"""
VoxCPM 2 — Gradio API Client

A standalone Python client for the VoxCPM 2 text-to-speech service
(https://voxcpm.modelbest.cn/). Reverse-engineered from the Gradio API.

Supports:
  - Voice Design (controllable cloning with reference audio)
  - Generate with optional control instructions
  - Reuse of uploaded reference audio (avoids redundant uploads)
  - ASR transcription of reference audio (for prompt text matching)

Usage:
    # Basic generation with reference audio
    python scripts/voxcpm_client.py --text "你好世界" --ref-audio ref.wav -o output.wav

    # With control instructions
    python scripts/voxcpm_client.py --text "你好" --ref-audio ref.wav --control "用温柔的语调说话"

    # Use prompt text from ASR
    python scripts/voxcpm_client.py --text "你好" --ref-audio ref.wav --use-prompt-text

    # Adjust parameters
    python scripts/voxcpm_client.py --text "你好" --ref-audio ref.wav --cfg 2.5 --dit-steps 20
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
import uuid
from pathlib import Path
from typing import Any, Optional

import httpx

# ── Default VoxCPM Gradio server ──
DEFAULT_BASE_URL = "https://voxcpm.modelbest.cn"
GRADIO_API_CALL = "/gradio_api/call"
UPLOAD_ENDPOINT = "/gradio_api/upload"

# Cache directory for uploaded reference audio file handles
CACHE_DIR = Path.home() / ".cache" / "voxcpm"


class VoxCPMClient:
    """Client for VoxCPM 2 Gradio TTS API."""

    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 120.0,
        user_id: str | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self.user_id = user_id or f"client-{uuid.uuid4().hex[:8]}"
        self._client = httpx.Client(timeout=self.timeout)
        self._upload_cache: dict[str, dict] = {}  # file hash -> FileData
        CACHE_DIR.mkdir(parents=True, exist_ok=True)

    def close(self):
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *args):
        self.close()

    # ── File Upload ──

    def _file_hash(self, path: str) -> str:
        """Compute SHA256 hash of a file for caching."""
        h = hashlib.sha256()
        with open(path, "rb") as f:
            for chunk in iter(lambda: f.read(8192), b""):
                h.update(chunk)
        return h.hexdigest()[:16]

    def upload_file(self, file_path: str, *, force: bool = False) -> dict:
        """Upload a file to the Gradio server and return FileData dict.

        Results are cached by file hash to avoid redundant uploads.
        """
        file_path = os.path.abspath(file_path)
        if not os.path.isfile(file_path):
            raise FileNotFoundError(f"File not found: {file_path}")

        file_hash = self._file_hash(file_path)
        if not force and file_hash in self._upload_cache:
            return self._upload_cache[file_hash]

        # Also check disk cache
        cache_file = CACHE_DIR / f"{file_hash}.json"
        if not force and cache_file.exists():
            try:
                cached = json.loads(cache_file.read_text())
                self._upload_cache[file_hash] = cached
                return cached
            except (json.JSONDecodeError, KeyError):
                pass

        file_name = os.path.basename(file_path)
        file_size = os.path.getsize(file_path)
        print(f"📤 Uploading {file_name} ({file_size / 1024:.1f} KB)...")

        with open(file_path, "rb") as f:
            files = {"files": (file_name, f)}
            resp = self._client.post(
                f"{self.base_url}{UPLOAD_ENDPOINT}",
                files=files,
            )

        if resp.status_code != 200:
            raise RuntimeError(f"Upload failed ({resp.status_code}): {resp.text[:200]}")

        result = resp.json()
        # Gradio returns a list of uploaded file paths
        if isinstance(result, list) and len(result) > 0:
            server_path = result[0]
        else:
            raise RuntimeError(f"Unexpected upload response: {result}")

        file_data = {
            "path": server_path,
            "meta": {"_type": "gradio.FileData"},
            "orig_name": file_name,
        }

        # Cache
        self._upload_cache[file_hash] = file_data
        cache_file.write_text(json.dumps(file_data))
        print(f"   ✅ Uploaded → {server_path}")
        return file_data

    # ── Gradio API Call (SSE) ──

    def _gradio_call(self, api_name: str, data: list) -> Any:
        """Make a Gradio API call and wait for the result via SSE."""
        # Step 1: POST to initiate the call
        resp = self._client.post(
            f"{self.base_url}{GRADIO_API_CALL}{api_name}",
            json={"data": data},
            headers={"Content-Type": "application/json"},
        )
        if resp.status_code != 200:
            raise RuntimeError(
                f"Gradio call {api_name} failed ({resp.status_code}): {resp.text[:200]}"
            )

        result = resp.json()
        event_id = result.get("event_id")
        if not event_id:
            raise RuntimeError(f"No event_id in response: {result}")

        # Step 2: GET SSE stream for results
        with self._client.stream(
            "GET",
            f"{self.base_url}{GRADIO_API_CALL}{api_name}/{event_id}",
        ) as stream:
            for line in stream.iter_lines():
                if line.startswith("event: error"):
                    raise RuntimeError(f"Gradio error event for {api_name}")
                if line.startswith("data: "):
                    payload = line[6:]
                    try:
                        parsed = json.loads(payload)
                        return parsed
                    except json.JSONDecodeError:
                        continue

        raise RuntimeError(f"No data received for {api_name}")

    # ── ASR (Reference Audio Transcription) ──

    def run_asr(self, audio_path: str, *, use_prompt_text: bool = True) -> str:
        """Run ASR on reference audio to get its transcript (prompt text).

        Args:
            audio_path: Path to audio file.
            use_prompt_text: Whether to enable prompt text mode.

        Returns:
            Transcribed text string.
        """
        file_data = self.upload_file(audio_path)
        result = self._gradio_call("/_run_asr_if_needed", [use_prompt_text, file_data])
        if isinstance(result, list) and len(result) > 0:
            return str(result[0])
        return str(result)

    # ── Generate TTS ──

    def generate(
        self,
        text: str,
        ref_audio_path: str,
        *,
        control_instruction: str = "",
        use_prompt_text: bool = False,
        prompt_text: str = "",
        cfg: float = 2.0,
        normalize: bool = False,
        denoise: bool = False,
        dit_steps: int = 10,
    ) -> str:
        """Generate speech from text using a reference audio for voice cloning.

        Args:
            text: Target text to synthesize.
            ref_audio_path: Path to reference audio for voice cloning.
            control_instruction: Optional control instruction (e.g. "speak softly").
            use_prompt_text: Whether to use ASR prompt text for better alignment.
            prompt_text: Explicit prompt text (if use_prompt_text is True).
            cfg: Classifier-free guidance scale (1.0-3.0).
            normalize: Whether to normalize the audio.
            denoise: Whether to denoise the reference audio.
            dit_steps: Number of diffusion steps (1-50, higher = better quality).

        Returns:
            Path to the generated audio file (downloaded locally).
        """
        # Upload reference audio (cached)
        ref_file_data = self.upload_file(ref_audio_path)

        # Auto-run ASR if prompt text mode is on but no text provided
        if use_prompt_text and not prompt_text:
            print("🔍 Running ASR for prompt text...")
            prompt_text = self.run_asr(ref_audio_path)
            print(f"   ASR result: {prompt_text[:80]}")

        print(f"🎤 Generating: \"{text[:60]}{'...' if len(text) > 60 else ''}\"")
        if control_instruction:
            print(f"   Control: {control_instruction}")
        print(f"   Params: cfg={cfg}, dit_steps={dit_steps}, normalize={normalize}, denoise={denoise}")

        start = time.time()
        result = self._gradio_call(
            "/generate",
            [
                text,                  # text
                control_instruction,   # control_instruction
                ref_file_data,         # ref_wav (FileData)
                use_prompt_text,       # use_prompt_text
                prompt_text,           # prompt_text_value
                cfg,                   # cfg_value
                normalize,             # do_normalize
                denoise,               # denoise
                dit_steps,             # dit_steps
                self.user_id,          # user_id
            ],
        )
        elapsed = time.time() - start

        # Result is FileData — download the audio
        if isinstance(result, list) and len(result) > 0:
            result = result[0]

        audio_url = None
        if isinstance(result, dict):
            audio_url = result.get("url") or result.get("path")
        elif isinstance(result, str):
            audio_url = result

        if not audio_url:
            raise RuntimeError(f"No audio URL in response: {result}")

        # Download the generated audio
        if audio_url.startswith("/"):
            audio_url = f"{self.base_url}{audio_url}"

        print(f"   ⏱ Generation took {elapsed:.2f}s, downloading...")
        audio_resp = self._client.get(audio_url)
        if audio_resp.status_code != 200:
            raise RuntimeError(f"Download failed: {audio_resp.status_code}")

        # Save to temp file
        out_dir = CACHE_DIR / "outputs"
        out_dir.mkdir(parents=True, exist_ok=True)
        out_path = str(out_dir / f"gen_{uuid.uuid4().hex[:8]}.wav")
        with open(out_path, "wb") as f:
            f.write(audio_resp.content)

        size_kb = len(audio_resp.content) / 1024
        print(f"   ✅ Saved → {out_path} ({size_kb:.1f} KB)")
        return out_path


def main():
    parser = argparse.ArgumentParser(
        description="VoxCPM 2 TTS Client",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--text", "-t", required=True, help="Text to synthesize")
    parser.add_argument("--ref-audio", "-r", required=True, help="Reference audio for voice cloning")
    parser.add_argument("--output", "-o", help="Output audio file path")
    parser.add_argument("--control", "-c", default="", help="Control instruction")
    parser.add_argument("--use-prompt-text", action="store_true", help="Enable prompt text from ASR")
    parser.add_argument("--prompt-text", default="", help="Explicit prompt text")
    parser.add_argument("--cfg", type=float, default=2.0, help="CFG scale (1.0-3.0)")
    parser.add_argument("--dit-steps", type=int, default=10, help="DIT steps (1-50)")
    parser.add_argument("--normalize", action="store_true", help="Normalize output audio")
    parser.add_argument("--denoise", action="store_true", help="Denoise reference audio")
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL, help="VoxCPM server URL")
    parser.add_argument("--asr-only", action="store_true", help="Only run ASR on reference audio")
    args = parser.parse_args()

    with VoxCPMClient(base_url=args.base_url) as client:
        if args.asr_only:
            text = client.run_asr(args.ref_audio)
            print(f"\n📋 ASR Result:\n{text}")
            return

        out_path = client.generate(
            text=args.text,
            ref_audio_path=args.ref_audio,
            control_instruction=args.control,
            use_prompt_text=args.use_prompt_text,
            prompt_text=args.prompt_text,
            cfg=args.cfg,
            dit_steps=args.dit_steps,
            normalize=args.normalize,
            denoise=args.denoise,
        )

        if args.output:
            shutil.copy2(out_path, args.output)
            print(f"\n📁 Copied to: {args.output}")
        else:
            print(f"\n📁 Output: {out_path}")


if __name__ == "__main__":
    main()
