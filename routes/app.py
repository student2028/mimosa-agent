import json
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, FileResponse

logger = logging.getLogger(__name__)

from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/app", tags=["app"])


def _get_cortex_dir():
    return get_mimosa_state().cortex_dir


def _get_project_root() -> Path:
    return get_mimosa_state().base_dir


def _parse_pubspec_version(project_root: Path) -> tuple[str, int] | None:
    """Read version + build number from app/pubspec.yaml (Flutter source of truth)."""
    pubspec = project_root / "app" / "pubspec.yaml"
    if not pubspec.is_file():
        return None
    try:
        text = pubspec.read_text("utf-8")
    except OSError as e:
        logger.warning("Could not read pubspec.yaml: %s", e)
        return None
    m = re.search(r"^version:\s*([\d.]+)\+(\d+)\s*$", text, re.MULTILINE)
    if not m:
        return None
    return m.group(1), int(m.group(2))


def _resolve_release_apk(project_root: Path) -> Path | None:
    """Flutter may emit either flutter-apk/ or apk/release/ depending on toolchain."""
    out = project_root / "app" / "build" / "app" / "outputs"
    candidates = [
        out / "flutter-apk" / "app-release.apk",
        out / "apk" / "release" / "app-release.apk",
    ]
    for p in candidates:
        if p.is_file():
            return p
    return None


def _parse_release_apk_metadata(project_root: Path) -> tuple[str, int] | None:
    """Read versionName/versionCode from Gradle output-metadata.json (matches installed APK)."""
    out = project_root / "app" / "build" / "app" / "outputs"
    candidates = [
        out / "apk" / "release" / "output-metadata.json",
        out / "flutter-apk" / "output-metadata.json",
    ]
    for meta_path in candidates:
        if not meta_path.is_file():
            continue
        try:
            data = json.loads(meta_path.read_text("utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.warning("Could not read %s: %s", meta_path, e)
            continue
        elements = data.get("elements") or []
        if not elements:
            continue
        first = elements[0]
        vc = first.get("versionCode")
        if vc is None:
            continue
        vn = first.get("versionName") or "1.0.0"
        return str(vn), int(vc)
    return None


def _configured_build_number(
    project_root: Path,
    version_file_data: dict | None,
) -> int | None:
    """Highest build declared in pubspec and/or app_version.json (may exceed built APK)."""
    candidates: list[int] = []
    pub = _parse_pubspec_version(project_root)
    if pub is not None:
        candidates.append(pub[1])
    if version_file_data is not None:
        raw = version_file_data.get("build_number")
        try:
            if raw is not None:
                candidates.append(int(raw))
        except (TypeError, ValueError):
            pass
    return max(candidates) if candidates else None


@router.get("/check_update")
async def check_update():
    """Check for the latest available App version over the local API.

    ``build_number`` is the versionCode of the APK served by /download (when present).
    ``configured_build_number`` is the max of pubspec + app_version.json so clients
    can tell when the server repo was bumped but ``flutter build apk`` was not run.

    Changelog is read from .cortex/app_version.json when present (updated by
    ./scripts/deploy_app.sh).
    """
    project_root = _get_project_root()
    cortex_dir = _get_cortex_dir()
    version_file = cortex_dir / "app_version.json"

    changelog = "No changelog provided."
    version_file_data: dict | None = None
    if version_file.exists():
        try:
            version_file_data = json.loads(version_file.read_text("utf-8"))
            changelog = version_file_data.get("changelog", changelog)
        except Exception as e:
            logger.error("Failed to read app_version.json: %s", e)

    pub = _parse_pubspec_version(project_root)
    apk_meta = _parse_release_apk_metadata(project_root)
    apk_available = _resolve_release_apk(project_root) is not None
    configured = _configured_build_number(project_root, version_file_data)

    if apk_meta is not None:
        version_str, apk_build = apk_meta
        if pub is not None and pub[1] > apk_build:
            logger.warning(
                "pubspec build %s is newer than built APK (%s). "
                "Run `flutter build apk --release` or ./scripts/deploy_app.sh so OTA matches.",
                pub[1],
                apk_build,
            )
        configured_build = configured if configured is not None else apk_build
        return {
            "version": version_str,
            "build_number": apk_build,
            "configured_build_number": max(configured_build, apk_build),
            "apk_available": apk_available,
            "changelog": changelog,
        }

    if pub:
        version_str, build_num = pub
        configured_build = configured if configured is not None else build_num
        return {
            "version": version_str,
            "build_number": build_num,
            "configured_build_number": configured_build,
            "apk_available": apk_available,
            "changelog": changelog,
        }

    if version_file_data is not None:
        try:
            build_num = int(version_file_data.get("build_number", 1))
            return {
                "version": version_file_data.get("version", "1.0.0"),
                "build_number": build_num,
                "configured_build_number": build_num,
                "apk_available": apk_available,
                "changelog": version_file_data.get("changelog", changelog),
            }
        except (TypeError, ValueError) as e:
            logger.error("Invalid build_number in app_version.json: %s", e)
            return JSONResponse({"error": "Failed to check update"}, status_code=500)

    return {
        "version": "1.0.0",
        "build_number": 1,
        "configured_build_number": 1,
        "apk_available": apk_available,
        "changelog": "Initial Release.",
    }


@router.get("/download")
async def download_apk():
    """Serve the compiled Flutter release APK from the build outputs folder."""
    project_root = _get_project_root()
    apk_path = _resolve_release_apk(project_root)

    if apk_path is None:
        logger.error(
            "APK not found under %s (tried flutter-apk and apk/release)",
            project_root / "app" / "build" / "app" / "outputs",
        )
        return JSONResponse({"error": "APK not found"}, status_code=404)

    return FileResponse(
        path=str(apk_path),
        filename="mimosa-app-release.apk",
        media_type="application/vnd.android.package-archive",
    )


def _load_app_config() -> dict:
    """Load app configuration for mobile clients."""
    import os

    cortex_dir = _get_cortex_dir()
    config_file = cortex_dir / "app_config.json"
    defaults = {
        "min_version": "1.0.0",
        "latest_version": "1.0.0",
        "update_url": "",
        "announcement": "",
        "server_url": os.environ.get("CORTEX_PUBLIC_BASE_URL", "").strip().rstrip("/"),
        "features": {
            "tts_enabled": True,
            "schedule_enabled": True,
        },
    }
    if config_file.exists():
        try:
            saved = json.loads(config_file.read_text("utf-8"))
            defaults.update(saved)
        except (OSError, json.JSONDecodeError):
            pass
    return defaults


@router.get("/config", tags=["config"])
async def get_app_config():
    """Return mobile client configuration (no auth required)."""
    return _load_app_config()


@router.put("/config", tags=["config"])
async def update_app_config(request: Request):
    """Update mobile client configuration."""
    body = await request.json()
    config = _load_app_config()
    config.update(body)
    cortex_dir = _get_cortex_dir()
    cortex_dir.mkdir(parents=True, exist_ok=True)
    (cortex_dir / "app_config.json").write_text(
        json.dumps(config, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return config
