#!/usr/bin/env python3
"""
Test SiliconFlow ASR (SenseVoiceSmall) — standalone script.

Usage:
    python scripts/test_silicon_asr.py <audio_file> [--model MODEL]

Requires SILICON_API_KEY env var.
"""

import argparse
import json
import os
import sys
import time

import httpx


DEFAULT_ASR_MODEL = "FunAudioLLM/SenseVoiceSmall"
ASR_ENDPOINT = "https://api.siliconflow.cn/v1/audio/transcriptions"


def transcribe(audio_path: str, *, model: str = DEFAULT_ASR_MODEL) -> dict:
    """Send an audio file to SiliconFlow ASR and return the result."""
    api_key = os.environ.get("SILICON_API_KEY", "")
    if not api_key:
        raise RuntimeError("SILICON_API_KEY env var is required")

    if not os.path.isfile(audio_path):
        raise FileNotFoundError(f"Audio file not found: {audio_path}")

    file_size = os.path.getsize(audio_path)
    print(f"📤 Uploading {audio_path} ({file_size / 1024:.1f} KB)")
    print(f"   Model: {model}")

    start = time.time()
    with httpx.Client(timeout=60.0) as client:
        with open(audio_path, "rb") as f:
            # Guess MIME type
            ext = os.path.splitext(audio_path)[1].lower()
            mime_map = {
                ".wav": "audio/wav",
                ".mp3": "audio/mpeg",
                ".m4a": "audio/mp4",
                ".ogg": "audio/ogg",
                ".webm": "audio/webm",
                ".flac": "audio/flac",
            }
            mime = mime_map.get(ext, "audio/wav")

            files = {"file": (os.path.basename(audio_path), f, mime)}
            data = {"model": model, "response_format": "json"}
            headers = {"Authorization": f"Bearer {api_key}"}

            resp = client.post(ASR_ENDPOINT, headers=headers, files=files, data=data)

    elapsed = time.time() - start

    if resp.status_code != 200:
        print(f"❌ ASR API error {resp.status_code}: {resp.text[:500]}")
        return {"error": resp.text, "status_code": resp.status_code}

    result = resp.json()
    text = result.get("text", "")
    print(f"✅ Transcription ({elapsed:.2f}s):")
    print(f"   {text}")
    return result


def main():
    parser = argparse.ArgumentParser(description="Test SiliconFlow ASR")
    parser.add_argument("audio_file", help="Path to audio file")
    parser.add_argument("--model", default=DEFAULT_ASR_MODEL, help="ASR model name")
    args = parser.parse_args()

    result = transcribe(args.audio_file, model=args.model)
    print(f"\n📋 Full response:\n{json.dumps(result, ensure_ascii=False, indent=2)}")


if __name__ == "__main__":
    main()
