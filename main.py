import hashlib
import mimetypes
import stat
import time
from contextlib import asynccontextmanager
from email.utils import formatdate
from urllib.parse import urlparse

import anyio
import starlette.middleware.gzip as gzip_middleware
from fastapi import Depends, FastAPI, Request
from fastapi.responses import FileResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers

from focus.core.database import get_db, init_db, init_directories
from focus.core.logger import get_logger
from focus.core.paths import ASSETS_DIR, CACHE_STATIC
from focus.core.progress_stream import progress_stream
from focus.core.uploads import SUFFIX_MIME_MAP
from focus.db.cleanup import clean_database as db_cleanup
from focus.providers.base import close_shared_client
from focus.routers import (
    backup,
    characters,
    chats,
    exchange,
    extensions,
    pages,
    personas,
    presets,
    providers,
    regex_scripts,
    settings,
    share,
    stream,
    themes,
    tools,
)


class RevalidatedStaticFiles(StaticFiles):
    def __init__(self, *args, cache_assets: bool = False, **kwargs):
        super().__init__(*args, **kwargs)
        self._cache_control = (
            "public, max-age=31536000, immutable" if cache_assets else "public, no-cache"
        )

    async def get_response(self, path: str, scope):
        request_headers = Headers(scope=scope)
        if_none_match = request_headers.get("if-none-match")
        if_modified_since = request_headers.get("if-modified-since")
        versioned = b"v=" in scope.get("query_string", b"")
        if versioned and self._cache_control != "public, max-age=31536000, immutable":
            cache_control = "public, max-age=31536000, immutable"
        else:
            cache_control = self._cache_control

        if if_none_match or if_modified_since:
            try:
                full_path, stat_result = await anyio.to_thread.run_sync(self.lookup_path, path)
                if stat_result and stat.S_ISREG(stat_result.st_mode):
                    etag_base = str(stat_result.st_mtime) + "-" + str(stat_result.st_size)
                    etag = f'"{hashlib.md5(etag_base.encode(), usedforsecurity=False).hexdigest()}"'
                    last_modified = formatdate(stat_result.st_mtime, usegmt=True)

                    if (if_none_match and if_none_match == etag) or \
                       (if_modified_since and if_modified_since == last_modified):
                        return Response(
                            status_code=304,
                            headers={
                                "Cache-Control": cache_control,
                                "ETag": etag,
                                "Last-Modified": last_modified,
                            }
                        )
            except Exception:
                pass

        response = await super().get_response(path, scope)
        response.headers["Cache-Control"] = cache_control
        return response


init_directories()

logger = get_logger("main")


@asynccontextmanager
async def lifespan(app: FastAPI):
    logger.info("Initializing database...")
    started = time.perf_counter()
    await init_db()
    logger.info(
        "Database initialized in %.0f ms. Focus is ready.",
        (time.perf_counter() - started) * 1000,
    )
    yield
    await close_shared_client()
    logger.info("Focus shutting down.")


app = FastAPI(title="Focus", version="0.1.0", lifespan=lifespan, redirect_slashes=False)

# Gzip dynamic text/JS/CSS. Already-compressed payloads are excluded so we don't
# burn CPU (assets/ is hundreds of MB of PNG/WebP/JPG) for zero transfer gain.
# Starlette only skips text/event-stream by default, so extend its exclusion list
# (read at request time by IdentityResponder) and keep SSE token streaming raw.
gzip_middleware.DEFAULT_EXCLUDED_CONTENT_TYPES = (
    "text/event-stream",
    "image/png",
    "image/jpeg",
    "image/gif",
    "image/webp",
    "image/avif",
    "image/bmp",
    "image/tiff",
    "image/x-icon",
    "image/vnd.microsoft.icon",
    "audio/",
    "video/",
    "font/",
    "application/zip",
    "application/gzip",
    "application/x-gzip",
    "application/octet-stream",
    "application/pdf",
)
app.add_middleware(gzip_middleware.GZipMiddleware, minimum_size=1024, compresslevel=1)

for _suffix, _type in SUFFIX_MIME_MAP.items():
    mimetypes.add_type(_type, _suffix)
mimetypes.add_type("font/woff2", ".woff2")


@app.middleware("http")
async def log_requests(request: Request, call_next):
    start_time = time.time()
    response = await call_next(request)
    process_time = time.time() - start_time
    status = response.status_code
    color = "\x1b[32m" if status < 300 else "\x1b[36m" if status < 400 else "\x1b[33m" if status < 500 else "\x1b[31m"
    msg = "%s %s - Status: %s%d\x1b[0m - %.4fs"
    if status >= 500:
        logger.error(msg, request.method, request.url.path, color, status, process_time)
    elif status >= 400:
        logger.warning(msg, request.method, request.url.path, color, status, process_time)
    else:
        logger.debug(msg, request.method, request.url.path, color, status, process_time)
    return response


@app.middleware("http")
async def check_origin(request: Request, call_next):
    if request.method in ("POST", "PUT", "PATCH", "DELETE"):
        origin = request.headers.get("origin")
        if origin:
            host = request.headers.get("host", "")
            if urlparse(origin).netloc != host:
                logger.warning(
                    "Blocked cross-origin %s %s (origin=%s)",
                    request.method, request.url.path, origin,
                )
                return Response(status_code=403, content="Cross-origin request blocked")
    return await call_next(request)


def _relativize_location(location: str, host: str) -> str:
    """Rewrite a same-host absolute redirect Location to a relative path.

    Absolute URLs built from the request scope (e.g. Starlette's trailing-slash
    redirects) use the backend's internal scheme/host, which is wrong behind a
    reverse proxy and gets blocked by browsers as mixed content. Foreign hosts
    are left untouched.
    """
    parsed = urlparse(location)
    if parsed.netloc and parsed.netloc == host:
        prefix = f"{parsed.scheme}://{parsed.netloc}"
        return location[len(prefix):] or "/"
    return location


@app.middleware("http")
async def relative_redirects(request: Request, call_next):
    response = await call_next(request)
    if 300 <= response.status_code < 400:
        location = response.headers.get("location")
        if location:
            response.headers["location"] = _relativize_location(
                location, request.headers.get("host", "")
            )
    return response


app.include_router(characters.router, prefix="/api/characters", tags=["characters"])
app.include_router(chats.router, prefix="/api/chats", tags=["chats"])
app.include_router(presets.router, prefix="/api/presets", tags=["presets"])
app.include_router(providers.router, prefix="/api/providers", tags=["providers"])
app.include_router(personas.router, prefix="/api/personas", tags=["personas"])
app.include_router(stream.router, prefix="/api", tags=["stream"])
app.include_router(pages.router)
app.include_router(backup.router, prefix="/api/backups", tags=["backups"])
app.include_router(settings.router, prefix="/api/settings", tags=["settings"])
app.include_router(themes.router, prefix="/api/themes", tags=["themes"])
app.include_router(tools.router, prefix="/api", tags=["tools"])
app.include_router(exchange.router, prefix="/api", tags=["import-export"])
app.include_router(share.router, prefix="/api/share", tags=["share"])
app.include_router(extensions.router, prefix="/api", tags=["extensions"])
app.include_router(regex_scripts.router, prefix="/api", tags=["regex-scripts"])

# check_dir stays off: init_directories() creates this tree during the
# lifespan, after the mount is built (FOCUS_ASSETS_DIR may not exist yet).
app.mount(
    "/assets",
    RevalidatedStaticFiles(directory=str(ASSETS_DIR), check_dir=False, cache_assets=CACHE_STATIC),
    name="assets",
)
app.mount("/static", RevalidatedStaticFiles(directory="static", cache_assets=CACHE_STATIC), name="static")


@app.get("/", include_in_schema=False)
async def root():
    return RedirectResponse(url="/chat")


@app.get("/api/health", include_in_schema=False)
async def health():
    return {"ok": True}


@app.get("/favicon.ico", include_in_schema=False)
async def favicon():
    return FileResponse("static/favicon.svg")


@app.post("/api/db/clean")
async def clean_database_endpoint(_db=Depends(get_db)):
    return progress_stream(lambda progress: db_cleanup(_db, progress=progress))


if __name__ == "__main__":
    import argparse

    import uvicorn

    from focus.core.logger import UvicornFormatter

    uvicorn.config.LOGGING_CONFIG["formatters"]["default"]["()"] = UvicornFormatter

    parser = argparse.ArgumentParser(description="Focus")
    parser.add_argument("--host", default="127.0.0.1", help="Bind address")
    parser.add_argument("--port", type=int, default=8000, help="Bind port")
    args = parser.parse_args()
    uvicorn.run("main:app", host=args.host, port=args.port, access_log=False)
