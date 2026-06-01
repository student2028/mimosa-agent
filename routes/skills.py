"""
Skills routes — discover, read, create, delete agent skills.
"""

import shutil
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from host.app_state import get_mimosa_state

router = APIRouter(prefix="/v1/skills", tags=["skills"])

from cortex.config.env import get_real_home
USER_SKILLS_DIR = get_real_home() / ".agents" / "skills"


def _get_project_skills_dir():
    return get_mimosa_state().skills_dir


def _validate_skill_name(name: str) -> str | None:
    """Return sanitized name or None if invalid (path traversal, etc.)."""
    name = name.strip()
    if not name or ".." in name or "/" in name or "\\" in name or name.startswith("."):
        return None
    return name


@router.get("")
async def list_skills():
    """List skills from user-level (~/.agents/skills/) and project-level (.cortex/skills/)."""
    from cortex.extensions.skills import discover_skills
    skills = []
    for s in discover_skills(USER_SKILLS_DIR):
        skills.append({
            "name": s.name,
            "description": s.description,
            "path": s.path,
            "source": "user",
        })
    for s in discover_skills(_get_project_skills_dir()):
        skills.append({
            "name": s.name,
            "description": s.description,
            "path": s.path,
            "source": "project",
        })
    return skills


@router.get("/{name}")
async def get_skill(name: str):
    """Read full skill content by name."""
    safe = _validate_skill_name(name)
    if not safe:
        return JSONResponse({"error": "invalid skill name"}, status_code=400)
    for base in [USER_SKILLS_DIR, _get_project_skills_dir()]:
        skill_md = base / safe / "SKILL.md"
        if skill_md.exists():
            return {"name": safe, "content": skill_md.read_text("utf-8"), "path": str(skill_md)}
    return JSONResponse({"error": f"Skill '{safe}' not found"}, status_code=404)


@router.post("")
async def save_skill(request: Request):
    body = await request.json()
    name = _validate_skill_name(body.get("name", ""))
    content = body.get("content", "")
    if not name:
        return JSONResponse({"error": "valid name required"}, status_code=400)
    skill_dir = USER_SKILLS_DIR / name
    skill_dir.mkdir(parents=True, exist_ok=True)
    (skill_dir / "SKILL.md").write_text(content, encoding="utf-8")
    return {"ok": True}


@router.delete("/{name}")
async def delete_skill(name: str):
    safe = _validate_skill_name(name)
    if not safe:
        return JSONResponse({"error": "invalid skill name"}, status_code=400)
    for base in [USER_SKILLS_DIR, _get_project_skills_dir()]:
        skill_dir = base / safe
        if skill_dir.exists():
            shutil.rmtree(skill_dir)
    return {"ok": True}
