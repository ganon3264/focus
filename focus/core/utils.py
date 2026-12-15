import asyncio
import base64
import json
import logging
import time
from datetime import UTC, datetime
from io import BytesIO

import aiosqlite
from fastapi import HTTPException, UploadFile
from PIL import Image

logger = logging.getLogger("focus.utils")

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

DEFAULT_OPENAI_COMPAT_BASE_URL = "http://localhost:8080/v1"

DEFAULT_MAX_TOKENS = 8192
DEFAULT_TEMPERATURE = 1.0
OPENAI_HTTP_TIMEOUT = 120.0
GOOGLE_VERTEX_HTTP_TIMEOUT = 300.0
GOOGLE_VERTEX_HTTP_RETRIES = 3
MODEL_FETCH_HTTP_TIMEOUT = 10.0

MODEL_CACHE_TTL = 6 * 60 * 60 # 6 hours

MAX_UPLOAD_SIZE = 50 * 1024 * 1024  # 50 MB


async def read_upload(file: UploadFile) -> bytes:
    """Read an UploadFile, raising 413 Payload Too Large if it exceeds MAX_UPLOAD_SIZE."""
    data = await file.read()
    if len(data) > MAX_UPLOAD_SIZE:
        raise HTTPException(413, f"File too large ({len(data)} bytes). Maximum is {MAX_UPLOAD_SIZE} bytes.")
    return data


def clean_greetings_list(greetings: list | None) -> list[str]:
    """Keep only non-empty string greetings, preserving order."""
    if not greetings:
        return []
    return [g for g in greetings if isinstance(g, str) and g.strip()]


def parse_greetings_json(raw: str | None) -> list[str] | None:
    """Parse a greeting-list JSON payload. Returns None when absent (caller
    falls back to stored state); an empty list on malformed input.

    Entries are kept verbatim (empty/whitespace slots for in-progress variants
    must survive navigation and save) — whitespace filtering happens only when
    the list is persisted or rebuilt from a card."""
    if raw is None:
        return None
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        value = []
    if not isinstance(value, list):
        value = []
    return [g for g in value if isinstance(g, str)]


def merge_greeting_into_list(greetings: list[str], idx: int, value: str) -> list[str]:
    """Merge an edited greeting value back into the working list. Typing into
    an empty list seeds it with the typed value."""
    if value and not greetings:
        return [value]
    if greetings and 0 <= idx < len(greetings):
        greetings[idx] = value
    return greetings


def greetings_from_card(card: dict | None) -> list[str]:
    """Combined first_mes + alternate_greetings list, whitespace-filtered."""
    if not card:
        return []
    first = card.get("first_mes") or ""
    alts = card.get("alternate_greetings") or []
    raw = ([first] if first else []) + list(alts)
    return clean_greetings_list(raw)


class TTLCache:
    """Async-safe TTL cache with dict semantics.

    Access patterns:
      get(key) / set(key, value)  — standard read-through (returns None on miss/expiry)
      get_or_refresh(key, factory) — wait for a fresh value; one in-flight fetch per key
      refresh(key, factory) — bypass TTL and replace the cached value
      get_stale_while_refresh(key, factory) — the previous value once it has gone
                                     stale, with one fetch running behind it
    """

    def __init__(self, ttl: int = MODEL_CACHE_TTL):
        self._data: dict[str, object] = {}
        self._times: dict[str, float] = {}
        self._lock = asyncio.Lock()
        self._inflight: dict[str, asyncio.Task] = {}
        self._ttl = ttl

    async def get(self, key: str):
        """Return cached value if fresh, else None."""
        async with self._lock:
            ts = self._times.get(key, 0.0)
            if key in self._data and time.monotonic() - ts < self._ttl:
                return self._data[key]
            return None

    async def set(self, key: str, value):
        """Store value with current timestamp."""
        async with self._lock:
            self._data[key] = value
            self._times[key] = time.monotonic()

    async def get_or_refresh(self, key: str, factory):
        """Return fresh value or wait for one shared factory() fetch."""
        cached = await self.get(key)
        if cached is not None:
            return cached
        task = await self._start_fetch(key, factory, background=False)
        return await asyncio.shield(task)

    async def refresh(self, key: str, factory):
        """Fetch a fresh value even if the cached entry is still fresh."""
        task = await self._start_fetch(key, factory, background=False)
        return await asyncio.shield(task)

    async def get_stale_while_refresh(self, key: str, factory, *, swallow_errors: bool = False):
        """Fresh value, else the stale one with the fetch running behind it.

        For callers that cannot wait on network IO — a model catalogue lookup
        inside a generation, where an expired entry used to cost seconds. The
        only call that waits is one for a key that was never filled.

        ``swallow_errors`` decides what a failed first fill means: raise (the
        caller needs the data) or ``None`` (the data only refines a decision).
        """
        cached = await self.get(key)
        if cached is not None:
            return cached
        async with self._lock:
            stale = self._data.get(key)
        if stale is None:
            try:
                task = await self._start_fetch(key, factory, background=False)
                return await asyncio.shield(task)
            except Exception as e:
                if not swallow_errors:
                    raise
                logger.warning("Background refresh of %r failed: %s", key, e)
                return None
        await self._start_fetch(key, factory, background=True)
        return stale

    async def _start_fetch(self, key: str, factory, *, background: bool) -> asyncio.Task:
        async with self._lock:
            task = self._inflight.get(key)
            if task is None:
                task = asyncio.create_task(self._run_fetch(key, factory))
                self._inflight[key] = task

                def _finished(done, task_key=key, is_background=background):
                    if self._inflight.get(task_key) is done:
                        self._inflight.pop(task_key, None)
                    if not done.cancelled():
                        exc = done.exception()
                        if exc is not None and is_background:
                            logger.warning("Background refresh of %r failed: %s", task_key, exc)

                task.add_done_callback(_finished)
            return task

    async def _run_fetch(self, key: str, factory):
        value = await factory()
        if value is not None:
            await self.set(key, value)
        return value


AUDIO_TOKEN_ESTIMATE = 100


def _image_dims_from_data_url(url: str) -> tuple[int, int] | None:
    """Extract (width, height) from a data: URL using Pillow."""
    try:
        _, encoded = url.split(",", 1)
        data = base64.b64decode(encoded)
        with Image.open(BytesIO(data)) as img:
            return img.width, img.height
    except Exception:
        return None


def estimate_image_tokens(width: int, height: int) -> int:
    """Area-based image token estimate with downscaling for very large images.

    If the longest edge exceeds 2000px, the image is proportionally scaled
    down so the longest edge fits within 2000px first.  This mirrors what
    providers do — they don't process images at full resolution.

    tokens = clamp(scaled_area / 900, 250, 1600)
    """
    longest = max(width, height)
    if longest > 2000:
        scale = 2000 / longest
        width = int(width * scale)
        height = int(height * scale)

    raw = width * height // 900
    return max(250, min(raw, 1600))


MACRO_MAX_PASSES = 10


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


async def resolve_secret_key(db: aiosqlite.Connection, api_key: str) -> str:
    if not api_key or not api_key.startswith("SECRET:"):
        return api_key
    secret_name = api_key[7:]
    try:
        async with db.execute("SELECT value FROM secrets WHERE name = ?", (secret_name,)) as cur:
            row = await cur.fetchone()
    except Exception as e:
        logger.warning("Failed to resolve secret %s: %s", secret_name, e)
        return ""
    return row["value"] if row else ""


def variable_group_name(block_name: str) -> str:
    return block_name.split(":")[0] if ":" in block_name else block_name


def secret_preview(value: str) -> str:
    return f"{value[:4]}...{value[-4:]}" if len(value) > 16 else "***"
