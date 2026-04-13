from __future__ import annotations

import subprocess
from pathlib import Path


REPO_ROOT = Path(__file__).resolve().parents[1]
HELPER = REPO_ROOT / "scripts" / "channel_env.sh"


def _run_helper(command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            "bash",
            "-lc",
            f'source "{HELPER}"; {command}',
        ],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
    )


def test_feishu_env_example_exists() -> None:
    example = REPO_ROOT / "feishu" / ".env.example"
    assert example.is_file()
    assert "CORTEX_API_BASE=http://127.0.0.1:8000" in example.read_text("utf-8")


def test_channel_env_bootstrap_copies_example(tmp_path: Path) -> None:
    channel_dir = tmp_path / "wechat"
    channel_dir.mkdir()
    (channel_dir / ".env.example").write_text(
        "CORTEX_API_BASE=http://127.0.0.1:8000\nEXTRA_FLAG=1\n",
        encoding="utf-8",
    )

    result = _run_helper(f'ensure_channel_env "{channel_dir}"')

    assert result.returncode == 0, result.stderr or result.stdout
    assert (channel_dir / ".env").read_text("utf-8") == (
        channel_dir / ".env.example"
    ).read_text("utf-8")


def test_channel_env_bootstrap_writes_default_when_example_missing(
    tmp_path: Path,
) -> None:
    channel_dir = tmp_path / "feishu"
    channel_dir.mkdir()

    result = _run_helper(f'ensure_channel_env "{channel_dir}"')

    assert result.returncode == 0, result.stderr or result.stdout
    assert (channel_dir / ".env").read_text("utf-8") == (
        "CORTEX_API_BASE=http://127.0.0.1:8000\n"
    )


def test_channel_dependencies_ready_fails_without_node_modules(
    tmp_path: Path,
) -> None:
    channel_dir = tmp_path / "wechat"
    channel_dir.mkdir()

    result = _run_helper(f'channel_dependencies_ready "{channel_dir}"')

    assert result.returncode != 0


def test_channel_dependencies_ready_passes_with_dotenv_installed(
    tmp_path: Path,
) -> None:
    channel_dir = tmp_path / "wechat"
    dotenv_dir = channel_dir / "node_modules" / "dotenv"
    dotenv_dir.mkdir(parents=True)
    (dotenv_dir / "package.json").write_text('{"name":"dotenv"}', encoding="utf-8")

    result = _run_helper(f'channel_dependencies_ready "{channel_dir}"')

    assert result.returncode == 0, result.stderr or result.stdout
