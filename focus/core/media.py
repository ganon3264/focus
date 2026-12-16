from __future__ import annotations

import asyncio
import base64
import contextvars
import hashlib
import logging
import re
import uuid
from io import BytesIO
from pathlib import Path

from PIL import Image

from focus.core.paths import ASSETS_DIR, COMPRESSED_DIR, TOOL_ASSETS_DIR
from focus.core.uploads import SUFFIX_MIME_MAP_IMAGES_ONLY

logger = logging.getLogger("focus.media")

MAX_IMAGE_B64 = int(3.5 * 1024 * 1024)
MAX_IMAGE_DIMENSION = 2048
MAX_TOOL_IMAGE_BYTES = 10 * 1024 * 1024

image_format_var = contextvars.ContextVar("image_format", default="webp")


def set_image_format(fmt: str) -> None:
    image_format_var.set(fmt)


def mime_for(fmt: str) -> str:
    if fmt == "png":
        return "image/png"
    if fmt == "jpeg":
        return "image/jpeg"
    return "image/webp"


def ext_for(fmt: str) -> str:
    if fmt == "png":
        return "png"
    if fmt == "jpeg":
        return "jpg"
    return "webp"


def _flatten_alpha(img: Image.Image) -> Image.Image:
    """Composite alpha onto white so alpha-capable modes can be saved as JPEG."""
    if img.mode == "RGB":
        return img
    if img.mode == "RGBA" or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        bg = Image.new("RGB", rgba.size, (255, 255, 255))
        bg.paste(rgba, mask=rgba.getchannel("A"))
        return bg
    return img.convert("RGB")


def compress_image(data: bytes, target_format: str) -> bytes:
    """Compress image bytes in memory to *target_format* (png/jpeg/webp).

    Detects the source format from content, caps the longest edge at
    MAX_IMAGE_DIMENSION, and degrades quality/scale until the base64 payload
    fits MAX_IMAGE_B64. Alpha is flattened (on white) for JPEG. Pure function:
    no disk I/O, no caching.
    """
    fmt = target_format if target_format in ("png", "jpeg", "webp") else "webp"

    img = Image.open(BytesIO(data))

    longest = max(img.width, img.height)
    if longest > MAX_IMAGE_DIMENSION:
        scale = MAX_IMAGE_DIMENSION / longest
        w = max(1, int(img.width * scale))
        h = max(1, int(img.height * scale))
        img = img.resize((w, h), Image.LANCZOS)

    if fmt == "png":
        buf = BytesIO()
        img.save(buf, format="PNG", optimize=True)
        if len(base64.b64encode(buf.getvalue()).decode()) <= MAX_IMAGE_B64:
            return buf.getvalue()
        scale = 1.0
        while scale > 0.05:
            scale *= 0.75
            w = max(1, int(img.width * scale))
            h = max(1, int(img.height * scale))
            resized = img.resize((w, h), Image.LANCZOS)
            buf = BytesIO()
            resized.save(buf, format="PNG", optimize=True)
            if len(base64.b64encode(buf.getvalue()).decode()) <= MAX_IMAGE_B64:
                return buf.getvalue()
        return buf.getvalue()

    if fmt == "jpeg":
        img = _flatten_alpha(img)

    for quality in (85, 80, 65, 50, 35, 20):
        scale = 1.0
        while True:
            w = max(1, int(img.width * scale))
            h = max(1, int(img.height * scale))
            resized = img if scale >= 1.0 else img.resize((w, h), Image.LANCZOS)
            buf = BytesIO()
            if fmt == "jpeg":
                resized.save(buf, format="JPEG", quality=quality)
            else:
                resized.save(buf, format="WEBP", quality=quality)
            if len(base64.b64encode(buf.getvalue()).decode()) <= MAX_IMAGE_B64:
                return buf.getvalue()
            if scale <= 0.05:
                break
            scale *= 0.75

    return buf.getvalue()


_IMAGE_MIME_SUFFIX = {v: k for k, v in SUFFIX_MIME_MAP_IMAGES_ONLY.items()}


def persist_tool_image(data_url: str) -> str | None:
    """Store the raw image bytes from a ``data:`` URL under ``assets/tool/``
    and return the ASSETS_DIR-relative path (e.g. ``tool/<uuid>.png``).

    The original bytes are kept verbatim — conversion happens on read via
    ``get_compressed_image``. Returns ``None`` if *data_url* is missing,
    malformed, not an image, or oversized.
    """
    if not isinstance(data_url, str) or not data_url.startswith("data:"):
        return None
    header, sep, b64_data = data_url.partition(",")
    if not sep:
        return None
    parts = header[len("data:"):].split(";")
    source_mime = parts[0].strip().lower()
    if "base64" not in {part.strip().lower() for part in parts[1:]}:
        return None
    suffix = _IMAGE_MIME_SUFFIX.get(source_mime)
    if suffix is None:
        return None
    b64_data = "".join(b64_data.split())
    if len(b64_data) > (MAX_TOOL_IMAGE_BYTES + 2) // 3 * 4:
        return None
    try:
        raw = base64.b64decode(b64_data, validate=True)
    except ValueError:
        return None
    if not raw or len(raw) > MAX_TOOL_IMAGE_BYTES:
        return None

    file_name = f"{uuid.uuid4()}{suffix}"
    rel_path = f"tool/{file_name}"
    TOOL_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    (TOOL_ASSETS_DIR / file_name).write_bytes(raw)
    return rel_path


def asset_url(stored: str) -> str:
    """Public URL for a stored asset path — the only place that mapping lives.

    DB rows hold filesystem paths (``assets/...`` relative to the cwd for
    legacy rows, or wherever ``FOCUS_ASSETS_DIR`` points), while everything
    under ASSETS_DIR is served at ``/assets``. Templates, API payloads and the
    client helper (``assetUrl`` in ``ui/media-utils.js``) all go through this.
    """
    if not stored:
        return ""
    if re.match(r"^(?:[a-z][a-z0-9+.-]*:|//)", stored):
        return stored  # already a URL (http, data, blob, protocol-relative)
    path = Path(stored)
    try:
        rel = path.absolute().relative_to(ASSETS_DIR.absolute())
        return f"/assets/{rel.as_posix()}"
    except ValueError:
        pass
    # Rows written before ASSETS_DIR was configurable (or restored on another
    # machine): the path still names its place inside the tree. Same rule as
    # `assetUrl` in static/js/ui/media-utils.js.
    posix = path.as_posix()
    match = re.search(r"(?:^|/)assets/(.*)$", posix)
    return "/assets/" + (match.group(1) if match else posix.lstrip("/"))


def _resolve_orig(rel_path: str) -> Path | None:
    """Resolve a stored path inside ASSETS_DIR: DB rows use cwd-relative
    ``assets/...`` paths (attachments, avatars, blocks) or ASSETS_DIR-relative
    ``tool/...`` paths. Paths escaping ASSETS_DIR are rejected."""
    p = Path(rel_path)
    candidates: list[Path] = [p]
    if not p.is_absolute():
        if rel_path.startswith("assets/"):
            candidates.append(ASSETS_DIR / rel_path[len("assets/"):])
        candidates.append(ASSETS_DIR / rel_path)
    assets_root = ASSETS_DIR.resolve()
    fallback: Path | None = None
    for cand in candidates:
        try:
            resolved = cand.resolve()
        except (OSError, RuntimeError):
            continue
        if not resolved.is_relative_to(assets_root):
            continue
        if resolved.exists():
            return resolved
        if fallback is None:
            fallback = resolved
    return fallback


def _compressed_path_for(rel_path: str, target_format: str) -> Path:
    """Map an original asset to its compressed cache file, mirroring the
    ASSETS_DIR-relative path under COMPRESSED_DIR with the target ext."""
    orig = _resolve_orig(rel_path)
    mirror = None
    if orig is not None:
        try:
            mirror = orig.relative_to(ASSETS_DIR.resolve())
        except ValueError:
            mirror = None
    if mirror is None:
        digest = hashlib.sha1(rel_path.encode("utf-8")).hexdigest()[:16]
        mirror = Path(digest)
    return COMPRESSED_DIR / mirror.with_suffix(f".{ext_for(target_format)}")


def get_compressed_image(rel_path: str, target_format: str) -> tuple[bytes, str] | None:
    """Return (bytes, mime) for the asset at *rel_path* compressed to
    *target_format*, from a disk cache under ``assets/compressed/``.

    The cache key includes the target ext, so a format change simply produces
    a different cache file and the original is recompressed. The cache entry
    is regenerated when it is older than the original (avatars are replaced
    in place). Returns ``None`` if the original is missing.
    """
    orig = _resolve_orig(rel_path)
    if orig is None or not orig.exists():
        logger.warning("Image not found: %s", rel_path)
        return None

    out_mime = mime_for(target_format)
    cache_path = _compressed_path_for(rel_path, target_format)

    try:
        if cache_path.exists() and cache_path.stat().st_mtime >= orig.stat().st_mtime:
            return cache_path.read_bytes(), out_mime
    except OSError:
        pass

    converted = compress_image(orig.read_bytes(), target_format)
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        cache_path.write_bytes(converted)
    except OSError as e:
        logger.warning("Failed to write compressed cache %s: %s", cache_path, e)
    return converted, out_mime


async def get_compressed_image_async(
    rel_path: str, target_format: str | None = None,
) -> tuple[bytes, str] | None:
    """Executor-wrapped ``get_compressed_image`` (keeps image work off the loop)."""
    if target_format is None:
        target_format = image_format_var.get()
    loop = asyncio.get_running_loop()
    return await loop.run_in_executor(None, get_compressed_image, rel_path, target_format)


async def tool_image_data_url(rel_path: str) -> str | None:
    """Data: URL of a tool-result image compressed to the current format,
    for use in API payloads. Returns ``None`` if the file is missing."""
    result = await get_compressed_image_async(rel_path)
    if result is None:
        return None
    data, mime = result
    return f"data:{mime};base64,{base64.b64encode(data).decode('ascii')}"


def tool_image_url(rel_path: str) -> str:
    """Return the ``/assets/...`` URL for frontend consumption."""
    return f"/assets/{rel_path}"


async def load_media(media_row: dict) -> dict | None:
    """Read a media file from disk and return an OpenAI-format block.

    Already-built blocks (``image_url``/``input_audio`` parts) pass through
    unchanged, so callers like the summary transcript can interleave media they
    resolved earlier without round-tripping through files.
    """
    if media_row.get("type") in ("image_url", "input_audio"):
        return media_row

    path = media_row.get("image_path") or media_row.get("file_path")
    if not path:
        logger.warning("load_media: no path in media_row %r", media_row.get("id"))
        return None
    orig = _resolve_orig(path)
    if orig is None or not orig.exists():
        logger.warning("load_media: file not found %s", path)
        return None

    mime = media_row.get("mime_type", "image/png")

    if mime.startswith("audio/"):
        try:
            data = orig.read_bytes()
        except OSError as e:
            logger.warning("load_media: cannot read %s: %s", path, e)
            return None
        fmt = mime.split("/")[-1].replace("mpeg", "mp3")
        return {
            "type": "input_audio",
            "input_audio": {"data": base64.b64encode(data).decode(), "format": fmt},
        }

    try:
        result = await get_compressed_image_async(str(orig))
    except OSError as e:
        logger.warning("load_media: compression failed for %s: %s", path, e)
        return None
    if result is None:
        return None

    data, out_mime = result
    return {
        "type": "image_url",
        "image_url": {"url": f"data:{out_mime};base64,{base64.b64encode(data).decode()}"},
    }
