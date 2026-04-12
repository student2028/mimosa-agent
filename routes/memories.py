"""
Memory management routes — CRUD, search, import, file management.
"""

import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

router = APIRouter(prefix="/v1/memories", tags=["memories"])


def _get_mm(request: Request):
    """Get global MemoryManager or raise."""
    mm = getattr(request.app.state, "memory_manager", None)
    if not mm:
        raise Exception("MemoryManager not initialized")
    return mm


@router.get("")
async def list_memories(request: Request, limit: int = 100, offset: int = 0):
    """List all memories with pagination."""
    try:
        mm = _get_mm(request)
        all_mems = mm.get_all_memories(limit=limit + offset)
        page = all_mems[offset:offset + limit]
        return {
            "data": [m.to_dict() for m in page],
            "total": len(all_mems),
            "limit": limit,
            "offset": offset,
        }
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)



@router.post("")
async def create_memory(request: Request):
    """Create a new memory. Body: {content, tags?, always_on?}"""
    try:
        mm = _get_mm(request)
        body = await request.json()
        content = body.get("content", "").strip()
        if not content:
            return JSONResponse({"error": "content is required"}, status_code=400)
        tags = body.get("tags", [])
        always_on = body.get("always_on", False)

        from cortex.memory.types import MemorySource, MemoryTrigger
        trigger = MemoryTrigger.ALWAYS_ON if always_on else MemoryTrigger.MODEL_DECISION

        memory = mm.create_memory(
            content=content,
            source=MemorySource.USER,
            trigger=trigger,
            tags=tags,
        )
        return {"data": memory.to_dict()}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.get("/search")
async def search_memories(
    request: Request,
    q: str = "",
    limit: int = 10,
    conversation_id: str | None = None,
    include_manual: bool = True,
):
    """Hybrid search (vector + FTS + LIKE fallback)."""
    try:
        mm = _get_mm(request)
        if not q.strip():
            return {"data": [], "query": q}
        active_files = request.query_params.getlist("active_files")
        if not active_files:
            active_files = request.query_params.getlist("active_file")
        results = mm.search_memories(
            q.strip(),
            limit=limit,
            conversation_id=conversation_id,
            active_files=active_files or None,
            include_manual=include_manual,
        )
        return {
            "data": [m.to_dict() for m in results],
            "query": q,
            "count": len(results),
        }
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.get("/status")
async def memory_status(request: Request):
    """Memory system status (counts, features, embedding info)."""
    try:
        mm = _get_mm(request)
        return mm.status()
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.get("/files")
async def list_memory_files(request: Request):
    """List all imported files with chunk counts."""
    try:
        mm = _get_mm(request)
        return {"data": mm.list_files()}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.delete("/files")
async def delete_memory_file(request: Request):
    """Delete a file and ALL its associated memory chunks. Body: {"path": "..."}"""
    try:
        mm = _get_mm(request)
        body = await request.json()
        file_path = body.get("path", "")
        if not file_path:
            return JSONResponse({"error": "Missing 'path'"}, status_code=400)
        result = mm.delete_file(file_path)
        if "error" in result:
            return JSONResponse(result, status_code=400)
        return result
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.get("/{memory_id}")
async def get_memory(request: Request, memory_id: str):
    """Get a single memory by ID."""
    try:
        mm = _get_mm(request)
        mem = mm.get_memory(memory_id)
        if not mem:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return {"data": mem.to_dict()}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.put("/{memory_id}")
async def update_memory(request: Request, memory_id: str):
    """Update a memory's content and/or tags."""
    try:
        mm = _get_mm(request)
        body = await request.json()
        content = body.get("content")
        tags = body.get("tags")
        mem = mm.update_memory(memory_id, content=content, tags=tags)
        if not mem:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return {"data": mem.to_dict()}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.delete("/{memory_id}")
async def delete_memory(request: Request, memory_id: str):
    """Delete a memory and its FTS/vec indexes."""
    try:
        mm = _get_mm(request)
        ok = mm.delete_memory(memory_id)
        if not ok:
            return JSONResponse({"error": "Not found"}, status_code=404)
        return {"deleted": memory_id}
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)


@router.post("/import")
async def import_memory_file(request: Request):
    """Import a file into memory. Accepts multipart upload or JSON {path:...}."""
    try:
        mm = _get_mm(request)
        content_type = request.headers.get("content-type", "")

        if "multipart" in content_type:
            form = await request.form()
            uploaded = form.get("file")
            if not uploaded:
                return JSONResponse({"error": "No file uploaded"}, status_code=400)
            tags_raw = form.get("tags", "")
            tags = [t.strip() for t in str(tags_raw).split(",") if t.strip()] if tags_raw else []

            import tempfile
            suffix = os.path.splitext(uploaded.filename)[1] or ".md"
            with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
                content = await uploaded.read()
                tmp.write(content)
                tmp_path = tmp.name
            try:
                result = mm.import_file(tmp_path, tags=tags)
            finally:
                os.unlink(tmp_path)
            return result
        else:
            body = await request.json()
            file_path = body.get("path", "")
            tags = body.get("tags", [])
            if not file_path:
                return JSONResponse({"error": "Missing 'path'"}, status_code=400)
            result = mm.import_file(file_path, tags=tags)
            if "error" in result:
                return JSONResponse(result, status_code=400)
            return result
    except Exception as e:
        return JSONResponse({"error": str(e)}, status_code=500)
