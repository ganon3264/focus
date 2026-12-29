from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import aiosqlite

from focus.db.plugins import get_chat_states
from focus.plugins import PluginSpec, StreamEvent
from focus.plugins.loader import get_all_plugins
from focus.plugins.runner import build_envelope

logger = logging.getLogger("focus.plugins.stream")


def _line(payload: dict[str, Any]) -> bytes:
    return (json.dumps(payload, ensure_ascii=False) + "\n").encode("utf-8")


def _error_event(plugin_name: str, error: str) -> dict:
    return {
        "type": "plugin",
        "name": plugin_name,
        "invocation": "stream",
        "status": "error",
        "error": error,
        "output": None,
        "logs": [],
        "files": [],
    }


def _stream_event(plugin_name: str, ev: StreamEvent) -> dict | None:
    files_out: list[dict] = []
    for f in ev.files:
        try:
            length = len(base64.b64decode(f.data, validate=True))
        except Exception:
            logger.error("stream plugin[%s] invalid base64 in file %s", plugin_name, f.name)
            continue
        files_out.append({"name": f.name, "mime": f.mime, "data": f.data, "length": length})
    logs = [log.model_dump() for log in ev.logs]
    if not (logs or files_out or ev.output or ev.error):
        return None
    return {
        "type": "plugin",
        "name": plugin_name,
        "invocation": "stream",
        "status": "error" if ev.error else "done",
        "error": ev.error,
        "output": ev.output,
        "logs": logs,
        "files": files_out,
    }


def _parse_line(plugin_name: str, raw: bytes) -> dict | None:
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return None
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("stream plugin[%s] non-JSON stdout: %s", plugin_name, text[:200])
        return None
    if not isinstance(data, dict):
        logger.warning("stream plugin[%s] stdout must be a JSON object", plugin_name)
        return None
    try:
        event = StreamEvent.model_validate(data)
    except Exception as e:
        logger.warning("stream plugin[%s] invalid output: %s", plugin_name, e)
        return None
    return _stream_event(plugin_name, event)


def _stream_specs(states: dict[str, bool], target_role: str) -> list[PluginSpec]:
    specs: list[PluginSpec] = []
    for spec in get_all_plugins():
        if not states.get(spec.name, False) or "stream" not in spec.triggers:
            continue
        if target_role not in spec.roles:
            continue
        if spec.handler is not None or not spec.command:
            logger.warning("Skipping non-subprocess stream plugin %s", spec.name)
            continue
        specs.append(spec)
    return specs


@dataclass
class _Running:
    spec: PluginSpec
    proc: asyncio.subprocess.Process
    writer_queue: asyncio.Queue = field(default_factory=asyncio.Queue)
    writer_task: asyncio.Task | None = None
    reader_task: asyncio.Task | None = None
    stderr_task: asyncio.Task | None = None
    closing: bool = False
    terminated: bool = False
    stderr_tail: str = ""


class StreamPluginSession:
    def __init__(self) -> None:
        self._plugins: list[_Running] = []
        self._events: asyncio.Queue = asyncio.Queue()
        self._closed = False

    def _emit(self, event: dict) -> None:
        self._events.put_nowait(event)

    def feed_token(self, text: str) -> None:
        if not text:
            return
        line = _line({"type": "token", "text": text})
        for p in self._plugins:
            if not p.closing:
                p.writer_queue.put_nowait(line)

    async def finish(
        self,
        *,
        message_id: str | None,
        variant_id: str | None,
        finish_reason: str | None = None,
    ) -> None:
        if self._closed:
            return
        done_line = _line({
            "type": "done",
            "message_id": message_id,
            "variant_id": variant_id,
            "finish_reason": finish_reason,
        })
        for p in self._plugins:
            if p.closing:
                continue
            p.closing = True
            p.writer_queue.put_nowait(done_line)
            p.writer_queue.put_nowait(None)
        await asyncio.gather(
            *(self._wait_plugin(p) for p in self._plugins), return_exceptions=True,
        )
        self._closed = True

    async def _wait_plugin(self, p: _Running) -> None:
        timeout = max(1, p.spec.timeout)
        try:
            await asyncio.wait_for(p.proc.wait(), timeout=timeout)
        except TimeoutError:
            self._emit(_error_event(
                p.spec.name, f"stream plugin timed out flushing after {timeout}s",
            ))
            await self._terminate(p)
        if p.reader_task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(p.reader_task), timeout=2)
            except TimeoutError:
                p.reader_task.cancel()
            except Exception:
                pass
        for task in (p.writer_task, p.stderr_task):
            if task is not None and not task.done():
                task.cancel()
        await asyncio.gather(
            *(t for t in (p.reader_task, p.writer_task, p.stderr_task) if t is not None),
            return_exceptions=True,
        )

    async def _terminate(self, p: _Running) -> None:
        p.terminated = True
        if p.proc.returncode is not None:
            return
        try:
            p.proc.terminate()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(p.proc.wait(), timeout=1.0)
            return
        except TimeoutError:
            pass
        try:
            p.proc.kill()
        except ProcessLookupError:
            return
        try:
            await asyncio.wait_for(p.proc.wait(), timeout=1.0)
        except TimeoutError:
            pass

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        for p in self._plugins:
            p.closing = True
            await self._terminate(p)
        tasks = [
            t for p in self._plugins
            for t in (p.reader_task, p.writer_task, p.stderr_task) if t is not None
        ]
        for task in tasks:
            if not task.done():
                task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def drain_now(self) -> list[dict]:
        out: list[dict] = []
        while True:
            try:
                out.append(self._events.get_nowait())
            except asyncio.QueueEmpty:
                break
        return out

    async def _write_stdin(self, p: _Running) -> None:
        try:
            while True:
                data = await p.writer_queue.get()
                if data is None:
                    break
                p.proc.stdin.write(data)
                await p.proc.stdin.drain()
        except asyncio.CancelledError:
            raise
        except Exception as e:
            logger.debug("stream plugin[%s] stdin closed: %s", p.spec.name, e)
        finally:
            try:
                if p.proc.stdin is not None and not p.proc.stdin.is_closing():
                    p.proc.stdin.close()
                    await p.proc.stdin.wait_closed()
            except Exception:
                pass

    async def _read_stdout(self, p: _Running) -> None:
        try:
            while True:
                raw = await p.proc.stdout.readline()
                if not raw:
                    break
                event = _parse_line(p.spec.name, raw)
                if event is not None:
                    self._emit(event)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("stream plugin[%s] stdout failed", p.spec.name)
        try:
            rc = await p.proc.wait()
        except Exception:
            rc = None
        if rc not in (0, None) and not p.terminated:
            self._emit(_error_event(
                p.spec.name, p.stderr_tail.strip() or f"stream plugin exited with code {rc}",
            ))

    async def _read_stderr(self, p: _Running) -> None:
        try:
            while True:
                raw = await p.proc.stderr.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", "replace").rstrip()
                if text:
                    logger.warning("stream plugin[%s] stderr: %s", p.spec.name, text)
                    p.stderr_tail = (p.stderr_tail + "\n" + text)[-2000:]
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("stream plugin[%s] stderr failed", p.spec.name)


async def start_stream_session(
    db: aiosqlite.Connection,
    *,
    chat_id: str,
    target: dict,
    transcript: list[dict],
) -> StreamPluginSession | None:
    states = await get_chat_states(db, chat_id)
    role = target.get("role") or "assistant"
    specs = _stream_specs(states, role)
    if not specs:
        return None

    session = StreamPluginSession()
    for spec in specs:
        try:
            envelope, _, _ = await build_envelope(
                db,
                spec,
                invocation="stream",
                chat_id=chat_id,
                message_id=target.get("message_id"),
                target=target,
                transcript=transcript,
            )
        except Exception as e:
            logger.exception("Failed to build stream envelope for %s", spec.name)
            session._emit(_error_event(spec.name, str(e)))
            continue

        start_line = _line({"type": "start", **envelope})
        try:
            proc = await asyncio.create_subprocess_exec(
                *spec.command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                cwd=str(spec.directory) if spec.directory else None,
            )
        except Exception as e:
            logger.exception("Failed to start stream plugin %s", spec.name)
            session._emit(_error_event(spec.name, str(e)))
            continue

        running = _Running(spec=spec, proc=proc)
        running.writer_queue.put_nowait(start_line)
        session._plugins.append(running)
        running.writer_task = asyncio.create_task(session._write_stdin(running))
        running.reader_task = asyncio.create_task(session._read_stdout(running))
        running.stderr_task = asyncio.create_task(session._read_stderr(running))

    if not session._plugins and session._events.empty():
        return None
    return session
