"""
Raw OpenAI-compatible vision benchmark — no tools, no agent, no system prompt.

Use this to compare the **same** API route/model against the full Cortex agent:
if this baseline is good but the agent is not, the gap is architecture (tools,
system prompt, compaction, etc.), not the model endpoint.

Loads `.env` from the repo root (same as server). Model and credentials follow
`cortex.extensions.providers`: `ACTIVE_PROVIDER`, `{PROVIDER}_API_BASE`, `{PROVIDER}_API_KEY`,
`{PROVIDER}_MODELS`, etc.

CLI examples::

    uv run python tests/benchmark_kimi_raw.py --text "请描述图片内容" --image ./shot.png

    BENCHMARK_RAW_MODEL=silicon_Pro/moonshotai/Kimi-K2.5 \\
        uv run python tests/benchmark_kimi_raw.py -t "图中文字是什么" -i a.jpg

    # Text-only (no vision), still uses the same provider/model
    uv run python tests/benchmark_kimi_raw.py -t "Say hello in one sentence."

Environment overrides::

    BENCHMARK_RAW_MODEL   Model uid (e.g. silicon_Pro/moonshotai/Kimi-K2.5) or raw id
    BENCHMARK_TEMPERATURE  Default 0.2
"""

from __future__ import annotations

import argparse
import base64
import mimetypes
import os
import sys
from pathlib import Path

# Repo root: tests/benchmark_kimi_raw.py -> parents[1]
_REPO_ROOT = Path(__file__).resolve().parents[1]


def _load_env() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv(_REPO_ROOT / ".env")


def _guess_mime(path: Path) -> str:
    mime, _ = mimetypes.guess_type(str(path))
    if mime and mime.startswith("image/"):
        return mime
    suf = path.suffix.lower()
    if suf == ".png":
        return "image/png"
    if suf in (".jpg", ".jpeg"):
        return "image/jpeg"
    if suf == ".gif":
        return "image/gif"
    if suf == ".webp":
        return "image/webp"
    return "image/png"


def _image_part(path: Path) -> dict:
    raw = path.read_bytes()
    b64 = base64.standard_b64encode(raw).decode("ascii")
    mime = _guess_mime(path)
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{mime};base64,{b64}"},
    }


def resolve_benchmark_client() -> tuple[str, str, str]:
    """
    Return (api_base, api_key, raw_model_id) using the same logic as the server.

    Model selection:
      1. BENCHMARK_RAW_MODEL if set (uid like silicon_Pro/moonshotai/Kimi-K2.5 or raw name)
      2. First registered model whose id/name contains 'kimi' (case-insensitive)
      3. Active provider's default model
    """
    _load_env()
    os.chdir(_REPO_ROOT)

    from cortex.extensions.providers import init_providers, resolve_model_selection

    (
        _provider_cfgs,
        provider_cfg_map,
        _active_provider_cfg,
        model_options,
        _default_base,
        _default_key,
    ) = init_providers()

    if not model_options:
        raise RuntimeError(
            "No models in .env — set e.g. SILICON_API_KEY and SILICON_MODELS "
            "(see .env.example)."
        )

    explicit = (os.environ.get("BENCHMARK_RAW_MODEL") or "").strip()
    chosen_id = explicit
    if not chosen_id:
        for m in model_options:
            mid = (m.get("id") or "") + " " + (m.get("raw_model") or "")
            if "kimi" in mid.lower():
                chosen_id = m["id"]
                break
    if not chosen_id:
        for m in model_options:
            if m.get("is_recommended"):
                chosen_id = m["id"]
                break
    if not chosen_id:
        chosen_id = model_options[0]["id"]

    resolved = resolve_model_selection(
        chosen_id,
        provider_cfg_map=provider_cfg_map,
        provider_cfgs=_provider_cfgs,
        active_provider_cfg=_active_provider_cfg,
        model_options=model_options,
    )
    base = (resolved.get("api_base") or "").strip().rstrip("/") + "/"
    key = (resolved.get("api_key") or "").strip()
    raw = (resolved.get("raw_model") or "").strip()
    if not key:
        raise RuntimeError(
            "API key missing for resolved provider — check *_API_KEY in .env "
            f"(model uid tried: {chosen_id!r})."
        )
    if not raw:
        raise RuntimeError(f"Could not resolve raw model id from {chosen_id!r}.")
    return base, key, raw


def run_raw_completion(
    text: str,
    image_paths: list[Path] | None = None,
    *,
    temperature: float | None = None,
    max_tokens: int = 4096,
) -> str:
    """
    Single chat.completions call: one user message (optional vision parts), no tools.
    """
    base, key, model = resolve_benchmark_client()
    temp = temperature
    if temp is None:
        temp = float(os.environ.get("BENCHMARK_TEMPERATURE", "0.2"))

    from openai import OpenAI

    client = OpenAI(api_key=key, base_url=base)

    parts: list[dict] = []
    if text.strip():
        parts.append({"type": "text", "text": text.strip()})
    for p in image_paths or []:
        if not p.is_file():
            raise FileNotFoundError(f"Image not found: {p}")
        parts.append(_image_part(p))

    if not parts:
        raise ValueError("Need non-empty --text and/or at least one --image")

    content: str | list = parts if len(parts) > 1 or any(p.get("type") == "image_url" for p in parts) else text.strip()

    messages = [{"role": "user", "content": content}]

    resp = client.chat.completions.create(
        model=model,
        messages=messages,
        temperature=temp,
        max_tokens=max_tokens,
        stream=False,
    )
    choice = resp.choices[0]
    msg = choice.message
    out = (msg.content or "").strip()
    rc = getattr(msg, "reasoning_content", None)
    if rc and isinstance(rc, str) and rc.strip():
        # Some providers put chain-of-thought separately; surface both for fair comparison
        out = f"[reasoning_content]\n{rc.strip()}\n\n[content]\n{out}"
    return out


def _main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(
        description="Minimal OpenAI-compatible vision/text call (benchmark baseline).",
    )
    parser.add_argument(
        "-t",
        "--text",
        default="",
        help="User text (optional if --image is set; default empty uses a short vision prompt).",
    )
    parser.add_argument(
        "-i",
        "--image",
        action="append",
        dest="images",
        metavar="PATH",
        help="Image file (repeat for multiple).",
    )
    parser.add_argument(
        "--temperature",
        type=float,
        default=None,
        help="Override temperature (default: BENCHMARK_TEMPERATURE or 0.2).",
    )
    args = parser.parse_args(argv)

    paths = [Path(p).expanduser().resolve() for p in (args.images or [])]
    text = args.text
    if not text.strip() and paths:
        text = "请简要描述图片中的主要内容。"

    try:
        print("--- resolved via .env (same as server providers) ---", file=sys.stderr)
        b, k, m = resolve_benchmark_client()
        print(f"  base_url: {b}", file=sys.stderr)
        print(f"  model:    {m}", file=sys.stderr)
        print(f"  key:      {'*' * 8}…{k[-4:] if len(k) > 4 else '(short)'}", file=sys.stderr)
        print("--- response ---", file=sys.stderr)
        result = run_raw_completion(text, paths, temperature=args.temperature)
    except Exception as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    print(result)
    return 0


# --- pytest (optional smoke; does not run real API unless credentials exist) ---


def test_resolve_benchmark_client_imports():
    """Ensures provider wiring imports; may skip if .env has no models."""
    _load_env()
    os.chdir(_REPO_ROOT)
    try:
        base, key, model = resolve_benchmark_client()
    except RuntimeError as e:
        if "No models" in str(e) or "API key" in str(e):
            import pytest

            pytest.skip(str(e))
        raise
    assert base.startswith("http")
    assert key
    assert model


def test_raw_completion_smoke():
    """
    One real API call when credentials are valid.

    Default: skipped (does not burn quota in full ``pytest`` runs).
    Enable: ``BENCHMARK_RUN_INTEGRATION=1 pytest tests/benchmark_kimi_raw.py::test_raw_completion_smoke -v``
    """
    import pytest

    if os.environ.get("BENCHMARK_RUN_INTEGRATION", "").strip().lower() not in (
        "1",
        "true",
        "yes",
    ):
        pytest.skip("Set BENCHMARK_RUN_INTEGRATION=1 to run live API smoke test")

    _load_env()
    os.chdir(_REPO_ROOT)
    try:
        resolve_benchmark_client()
    except RuntimeError as e:
        pytest.skip(str(e))

    out = run_raw_completion(
        "用不超过十个字回复：基准测试已连通。",
        image_paths=None,
        temperature=0.0,
        max_tokens=128,
    )
    assert len(out.strip()) > 0


if __name__ == "__main__":
    raise SystemExit(_main(sys.argv[1:]))
