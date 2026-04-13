from pathlib import Path


def test_ad_hoc_asr_scripts_do_not_embed_live_api_keys() -> None:
    for rel_path in ("test_asr.py", "test_empty_audio.py"):
        p = Path(rel_path)
        if not p.exists():
            continue
        text = p.read_text(encoding="utf-8")
        assert "sk-" not in text, f"{rel_path} still contains a hard-coded API key"
        assert "SIL ক্যামেরAFlow_API_KEY" in text or "SILICONFLOW_API_KEY" in text, f"{rel_path} should load its key from the environment"


def test_env_example_contains_core_runtime_keys() -> None:
    text = Path(".env.example").read_text(encoding="utf-8")
    for key in (
        "ACTIVE_PROVIDER=",
        "PORT=",
        "CORTEX_API_KEY=",
        "CORTEX_PUBLIC_BASE_URL=",
        "MIMOSA_ENABLE_DEBUG_ROUTES=",
        "UTILITY_PROVIDER=",
        "UTILITY_MODEL=",
        "WEBHOOK_SECRET=",
        "NOTIFY_WEBHOOK_URL=",
    ):
        assert key in text, f".env.example is missing {key}"
