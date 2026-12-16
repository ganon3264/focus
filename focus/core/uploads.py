from pathlib import Path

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
_UPLOAD_CHUNK_SIZE = 1024 * 1024


def validate_suffix(filename: str | None, *, images_only: bool = False) -> str:
    suffix = Path(filename).suffix.lower() if filename else ".png"
    suffix = suffix or ".png"
    allowed = SUFFIX_MIME_MAP_IMAGES_ONLY if images_only else SUFFIX_MIME_MAP
    if suffix not in allowed:
        raise HTTPException(400, f"Unsupported file type: {suffix}")
    return suffix


async def read_upload(file: UploadFile) -> bytes:
    """Read an UploadFile, raising 413 Payload Too Large if it exceeds MAX_UPLOAD_SIZE."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_UPLOAD_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > MAX_UPLOAD_SIZE:
            raise HTTPException(413, f"File too large. Maximum is {MAX_UPLOAD_SIZE} bytes.")
        chunks.append(chunk)
    return b"".join(chunks)


async def write_avatar(dir_path: Path, file: UploadFile) -> str:
    suffix = validate_suffix(file.filename, images_only=True)
    data = await read_upload(file)
    dir_path.mkdir(parents=True, exist_ok=True)
    avatar_path = str(dir_path / f"avatar{suffix}")
    try:
        Path(avatar_path).write_bytes(data)
    except OSError as e:
        raise HTTPException(500, f"Failed to save avatar: {e}")
    return avatar_path
