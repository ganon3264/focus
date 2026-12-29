from __future__ import annotations

import base64
import ipaddress
import mimetypes
import os
import socket
import subprocess
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import HTTPRedirectHandler, Request, build_opener

from focus.plugins import PluginSpec, PluginTool, ToolArg
from focus.plugins.tools import TOOL_OUTPUT_TRUNCATE_CHARS

_UA = "Focus/1.0"
_URL_FETCH_TIMEOUT = 30
_MAX_URL_FETCH_BYTES = 8 * 1024 * 1024
_MAX_SHELL_TIMEOUT = 60


def execute_shell(command: str, timeout_s: int = 10) -> str:
    timeout = min(max(int(timeout_s or 10), 1), _MAX_SHELL_TIMEOUT)
    result = subprocess.run(
        ["/bin/sh", "-c", command],
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    output = result.stdout or ""
    if result.stderr:
        output += f"\n[stderr]\n{result.stderr}"
    if result.returncode != 0:
        note = f"(exit code {result.returncode})"
        output = f"{output}\n{note}" if output else note
    return output


def read_file(path: str, lines: int | None = None) -> str:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    if not p.is_file():
        raise ValueError(f"Not a file: {path}")
    max_lines = int(lines) if lines is not None else None
    if max_lines is not None and max_lines < 0:
        raise ValueError("lines must be >= 0")
    chunks: list[str] = []
    size = 0
    line_count = 0
    with p.open(encoding="utf-8", errors="replace") as f:
        while True:
            chunk = f.read(8192)
            if not chunk:
                break
            if max_lines is not None:
                newlines = chunk.count("\n")
                if line_count + newlines >= max_lines:
                    need = max_lines - line_count
                    idx = -1
                    for _ in range(need):
                        idx = chunk.index("\n", idx + 1)
                    chunks.append(chunk[: idx + 1])
                    break
                line_count += newlines
            remaining = TOOL_OUTPUT_TRUNCATE_CHARS - size
            if len(chunk) > remaining:
                chunks.append(chunk[:remaining])
                break
            chunks.append(chunk)
            size += len(chunk)
            if size >= TOOL_OUTPUT_TRUNCATE_CHARS:
                break
    return "".join(chunks)


def list_dir(path: str) -> str:
    entries = os.listdir(path)
    lines = []
    for name in sorted(entries):
        full = os.path.join(path, name)
        kind = "dir" if os.path.isdir(full) else "file"
        lines.append(f"{name}\t{kind}")
    return "\n".join(lines) if lines else "(empty directory)"


def _mime_for(path: str, content_type: str | None = None) -> str:
    if content_type and content_type.startswith("image/"):
        return content_type.split(";")[0].strip()
    guessed, _ = mimetypes.guess_type(path)
    if guessed and guessed.startswith("image/"):
        return guessed
    return "image/png"


def _read_image_local(path: str) -> dict:
    p = Path(path)
    if not p.exists():
        raise FileNotFoundError(f"File not found: {path}")
    with p.open("rb") as f:
        data = f.read(_MAX_URL_FETCH_BYTES + 1)
    if len(data) > _MAX_URL_FETCH_BYTES:
        raise RuntimeError("Image file too large")
    mime = _mime_for(path)
    b64 = base64.b64encode(data).decode("ascii")
    return {"image": {"base64": b64, "mime": mime, "path": path}}


def _check_url_safe(url: str) -> None:
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https"):
        raise RuntimeError(f"Blocked URL scheme: {parsed.scheme}")
    host = parsed.hostname
    if not host:
        raise RuntimeError("URL has no host")
    try:
        infos = socket.getaddrinfo(host, None)
    except OSError:
        raise RuntimeError(f"Could not resolve host: {host}")
    for info in infos:
        ip_str = info[4][0].split("%")[0]
        try:
            ip = ipaddress.ip_address(ip_str)
        except ValueError:
            raise RuntimeError(f"Unparsable address: {ip_str}")
        if not ip.is_global:
            raise RuntimeError(f"Blocked non-global address: {ip_str}")


class _SafeRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None:
            _check_url_safe(newurl)
        return new_req


def _read_image_url(url: str) -> dict:
    try:
        _check_url_safe(url)
        opener = build_opener(_SafeRedirectHandler())
        with opener.open(Request(url, headers={"User-Agent": _UA}), timeout=_URL_FETCH_TIMEOUT) as resp:
            data = resp.read(_MAX_URL_FETCH_BYTES + 1)
            content_type = resp.headers.get("Content-Type")
    except Exception as e:
        raise RuntimeError(f"Failed to fetch image URL: {e}")
    if len(data) > _MAX_URL_FETCH_BYTES:
        raise RuntimeError("Image URL response too large")

    mime = _mime_for(url, content_type)
    b64 = base64.b64encode(data).decode("ascii")
    return {"image": {"base64": b64, "mime": mime, "path": url}}


def read_image(path: str) -> dict:
    stripped = path.strip()
    if stripped.lower().startswith(("http://", "https://")):
        return _read_image_url(stripped)
    return _read_image_local(path)


def _image_file_name(path: str, mime: str) -> str:
    parsed = urlparse(path)
    candidate = Path(parsed.path).name if parsed.scheme else Path(path).name
    if candidate:
        return candidate
    return f"image{mimetypes.guess_extension(mime) or '.png'}"


def _read_file_handler(envelope: dict) -> str:
    args = envelope.get("args") or {}
    return read_file(args.get("path", ""), args.get("lines"))


def _list_dir_handler(envelope: dict) -> str:
    args = envelope.get("args") or {}
    return list_dir(args.get("path", ""))


def _read_image_handler(envelope: dict) -> dict:
    args = envelope.get("args") or {}
    path = str(args.get("path", ""))
    info = read_image(path)["image"]
    return {
        "output": f"Image: {info['path']} ({info['mime']})",
        "files": [
            {
                "name": _image_file_name(path, info["mime"]),
                "data": info["base64"],
                "mime": info["mime"],
                "send_to_model": True,
                "attach": False,
            }
        ],
    }


def _execute_shell_handler(envelope: dict) -> str:
    args = envelope.get("args") or {}
    return execute_shell(args.get("command", ""), args.get("timeout_s", 10))


_READ_FILE_DESC = (
    f"Read the contents of a text file from the local filesystem. "
    f"Truncated if longer than {TOOL_OUTPUT_TRUNCATE_CHARS} chars. "
    f"Optionally read only the first N lines."
)
_LIST_DIR_DESC = "List files and directories at a given path. Returns names with a type indicator (file/dir)."
_READ_IMAGE_DESC = (
    "Read an image file (local path) or fetch an image from a URL and return it as a "
    "base64-encoded data URI for the model to view."
)
_EXECUTE_SHELL_DESC = "Execute an arbitrary shell command and return its output."


BUILTIN_PLUGINS: list[PluginSpec] = [
    PluginSpec(
        name="read_file",
        description=_READ_FILE_DESC,
        category="Built-in",
        triggers=[],
        needs=[],
        roles=["assistant"],
        handler=_read_file_handler,
        tool=PluginTool(
            description=_READ_FILE_DESC,
            args=[
                ToolArg(name="path", type="string", description="Absolute path to the file to read"),
                ToolArg(
                    name="lines",
                    type="integer",
                    description="Number of lines to read from the start of the file (optional)",
                    required=False,
                ),
            ],
        ),
    ),
    PluginSpec(
        name="list_dir",
        description=_LIST_DIR_DESC,
        category="Built-in",
        triggers=[],
        needs=[],
        roles=["assistant"],
        handler=_list_dir_handler,
        tool=PluginTool(
            description=_LIST_DIR_DESC,
            args=[ToolArg(name="path", type="string", description="Path to the directory to list.")],
        ),
    ),
    PluginSpec(
        name="read_image",
        description=_READ_IMAGE_DESC,
        category="Built-in",
        triggers=[],
        needs=[],
        roles=["assistant"],
        handler=_read_image_handler,
        tool=PluginTool(
            description=_READ_IMAGE_DESC,
            multimodal=True,
            args=[
                ToolArg(
                    name="path",
                    type="string",
                    description="Path to an image file, or an http(s) URL pointing to an image",
                ),
            ],
        ),
    ),
    PluginSpec(
        name="execute_shell",
        description=_EXECUTE_SHELL_DESC,
        category="Built-in",
        triggers=[],
        needs=[],
        roles=["assistant"],
        handler=_execute_shell_handler,
        tool=PluginTool(
            description=_EXECUTE_SHELL_DESC,
            writes=True,
            args=[
                ToolArg(name="command", type="string", description="Shell command to execute"),
                ToolArg(
                    name="timeout_s",
                    type="integer",
                    description="Timeout in seconds",
                    required=False,
                ),
            ],
        ),
    ),
]


def get_builtin_plugins() -> list[PluginSpec]:
    return list(BUILTIN_PLUGINS)
