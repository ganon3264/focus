from io import BytesIO

import aiosqlite
from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from fastapi.responses import StreamingResponse

from focus.core.database import get_db
from focus.core.models import ShareRequest
from focus.core.uploads import read_upload
from focus.exchange import import_data
from focus.share import export_share_pack, share_info

router = APIRouter()


@router.get("/info")
async def api_share_info(
    entity_type: str = Query(...),
    entity_id: str = Query(...),
    db: aiosqlite.Connection = Depends(get_db),
):
    try:
        return await share_info(db, entity_type, entity_id)
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/export")
async def api_share_export(
    body: ShareRequest,
    db: aiosqlite.Connection = Depends(get_db),
):
    try:
        filename, zip_bytes = await export_share_pack(
            db,
            body.entity_type,
            body.entity_id,
            include_theme=body.include_theme,
        )
    except LookupError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"Export failed: {e}")

    return StreamingResponse(
        BytesIO(zip_bytes),
        media_type="application/zip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/import", status_code=201)
async def api_share_import(
    file: UploadFile = File(...),
    db: aiosqlite.Connection = Depends(get_db),
):
    if not file.filename or not file.filename.lower().endswith(".zip"):
        raise HTTPException(400, "Only .zip share packs are accepted")

    zip_bytes = await read_upload(file)
    try:
        return await import_data(db, zip_bytes, require_pack=True)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(500, f"Import failed: {e}")
