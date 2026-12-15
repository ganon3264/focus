from fastapi import HTTPException, UploadFile

SUFFIX_MIME_MAP = {
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
}

SUFFIX_MIME_MAP_IMAGES_ONLY = {k: v for k, v in SUFFIX_MIME_MAP.items() if v.startswith("image/")}

MAX_UPLOAD_SIZE = 50 * 1024 * 1024  # 50 MB


async def read_upload(file: UploadFile) -> bytes:
    """Read an UploadFile, raising 413 Payload Too Large if it exceeds MAX_UPLOAD_SIZE."""
    data = await file.read()
    if len(data) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, f"File too large ({len(data)} bytes). Maximum is {MAX_UPLOAD_SIZE} bytes.")
    return data
