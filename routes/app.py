import json
import logging
import re
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, FileResponse

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1/app", tags=["app"])


def _get_cortex_dir():
    from server import CORTEX_DIR
    return CORTEX_DIR


def _get_project_root() -> Path:
    """Repository root (same as server.py directory), not process cwd."""
    from server import BASE_DIR
    return BASE_DIR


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


@router.get("/check_update")
async def check_update():
    """Check for the latest available App version over the local API.

    When a release APK exists under app/build/..., we report versionCode from
    Gradle's output-metadata.json so the advertised build matches the file
    served by /download. Otherwise bumping pubspec without rebuilding the APK
    would make clients loop on "update available" forever.

    Changelog is read from .cortex/app_version.json when present (updated by
    ./deploy_app.sh). If no APK artifact exists, fall back to pubspec.yaml then
    app_version.json.
    """
    project_root = _get_project_root()
    cortex_dir = _get_cortex_dir()
    version_file = cortex_dir / "app_version.json"

    changelog = "No changelog provided."
    if version_file.exists():
        try:
            data = json.loads(version_file.read_text("utf-8"))
            changelog = data.get("changelog", changelog)
        except Exception as e:
            logger.error("Failed to read app_version.json: %s", e)

    pub = _parse_pubspec_version(project_root)
    apk_meta = _parse_release_apk_metadata(project_root)

    if apk_meta is not None:
        version_str, build_num = apk_meta
        if pub is not None and pub[1] > build_num:
            logger.warning(
                "pubspec build %s is newer than built APK (%s). "
                "Run `flutter build apk --release` or ./deploy_app.sh so OTA matches.",
                pub[1],
                build_num,
            )
        return {
            "version": version_str,
            "build_number": build_num,
            "changelog": changelog,
        }

    if pub:
        version_str, build_num = pub
        return {
            "version": version_str,
            "build_number": build_num,
            "changelog": changelog,
        }

    if version_file.exists():
        try:
            data = json.loads(version_file.read_text("utf-8"))
            return {
                "version": data.get("version", "1.0.0"),
                "build_number": data.get("build_number", 1),
                "changelog": data.get("changelog", changelog),
            }
        except Exception as e:
            logger.error("Failed to read app_version.json: %s", e)
            return JSONResponse({"error": "Failed to check update"}, status_code=500)

    return {
        "version": "1.0.0",
        "build_number": 1,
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
