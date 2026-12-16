import shutil
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel

import focus.crud as crud
import focus.db as db
from focus.core.database import get_db
from focus.core.paths import BLOCKS_DIR, PERSONAS_DIR
from focus.core.uploads import read_upload, validate_suffix

router = APIRouter()


class PersonaCreate(BaseModel):
    name: str
    description: str = ""


class PersonaUpdate(BaseModel):
    name: str | None = None
    description: str | None = None
    is_favorite: bool | None = None
    group_name: str | None = None


@router.get("/")
@router.get("")
async def list_personas(_db=Depends(get_db)):
    async with _db.execute("SELECT * FROM personas WHERE is_deleted = 0 ORDER BY name") as cur:
        return [dict(r) for r in await cur.fetchall()]


@router.get("/trash")
async def list_trashed_personas(_db=Depends(get_db)):
    async with _db.execute(
        "SELECT id, name, avatar_path, created_at FROM personas WHERE is_deleted = 1 ORDER BY name"
    ) as cur:
        return [dict(r) for r in await cur.fetchall()]


@router.post("/", status_code=201)
@router.post("", status_code=201)
async def create_persona(body: PersonaCreate, _db=Depends(get_db)):
    persona_id = await db.create_persona(_db, body.name, body.description)
    await _db.commit()
    return {"id": persona_id}


@router.get("/{persona_id}")
async def get_persona(persona_id: str, _db=Depends(get_db)):
    async with _db.execute("SELECT * FROM personas WHERE id = ? AND is_deleted = 0", (persona_id,)) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Persona not found")
    return dict(row)


@router.patch("/{persona_id}")
async def update_persona(
    persona_id: str,
    body: PersonaUpdate,
    _db=Depends(get_db),
):
    updates = body.model_dump(exclude_none=True)
    if "is_favorite" in updates:
        updates["is_favorite"] = int(updates["is_favorite"])
    if "group_name" in updates:
        updates["group_name"] = updates["group_name"] or ""
    if not updates:
        return {"ok": True}
    await db.update_persona(_db, persona_id, updates)
    await _db.commit()
    return {"ok": True}


@router.post("/{persona_id}/avatar", status_code=200)
async def upload_avatar(
    persona_id: str,
    file: UploadFile = File(...),
    _db=Depends(get_db),
):
    async with _db.execute("SELECT avatar_path FROM personas WHERE id = ?", (persona_id,)) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Persona not found")

    suffix = validate_suffix(file.filename, images_only=True)
    data = await read_upload(file)
    old_path = row["avatar_path"]

    persona_dir = PERSONAS_DIR / persona_id
    persona_dir.mkdir(parents=True, exist_ok=True)
    avatar_path = str(persona_dir / f"avatar{suffix}")
    try:
        Path(avatar_path).write_bytes(data)
    except OSError as e:
        raise HTTPException(500, f"Failed to save avatar: {e}")

    await db.update_persona_avatar(_db, persona_id, avatar_path)
    await _db.commit()
    if old_path and Path(old_path).resolve() != Path(avatar_path).resolve():
        Path(old_path).unlink(missing_ok=True)
    return {"avatar_path": avatar_path}


@router.delete("/{persona_id}", status_code=204)
async def delete_persona(
    persona_id: str,
    hard: bool = False,
    _db=Depends(get_db),
):
    if hard:
        avatar_path = await db.hard_delete_persona(_db, persona_id)
        await _db.commit()
        if avatar_path:
            Path(avatar_path).unlink(missing_ok=True)
        shutil.rmtree(PERSONAS_DIR / persona_id, ignore_errors=True)
    else:
        await db.delete_persona(_db, persona_id)
        await _db.commit()


@router.post("/{persona_id}/restore", status_code=200)
async def restore_persona(persona_id: str, _db=Depends(get_db)):
    async with _db.execute("SELECT id FROM personas WHERE id = ?", (persona_id,)) as cur:
        if not await cur.fetchone():
            raise HTTPException(404, "Persona not found")
    await db.restore_persona(_db, persona_id)
    await _db.commit()
    return {"ok": True}


@router.post("/{persona_id}/images", status_code=201)
async def add_persona_image(
    persona_id: str,
    file: UploadFile = File(...),
    _db=Depends(get_db),
):
    await crud.verify_entity_exists(_db, "personas", persona_id)
    data = await read_upload(file)
    try:
        result = await db.upload_block_image(
            _db,
            persona_id,
            "persona",
            data,
            file.filename,
            file.content_type,
            str(BLOCKS_DIR),
            images_only=False,
        )
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(500, f"Failed to save image: {str(e)}")
    await _db.commit()
    return result


@router.delete("/{persona_id}/images/{image_id}", status_code=204)
async def delete_persona_image(
    persona_id: str,
    image_id: str,
    _db=Depends(get_db),
):
    image_path = await db.delete_block_image(_db, image_id, persona_id)
    await _db.commit()
    if image_path:
        Path(image_path).unlink(missing_ok=True)
