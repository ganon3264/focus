from __future__ import annotations

import asyncio
import logging

import aiosqlite

from focus.core.database import open_db
from focus.core.paths import DB_PATH
from focus.db.plugins import get_chat_states
from focus.plugins.actions import apply_result
from focus.plugins.loader import select_enabled_plugins
from focus.plugins.runner import build_envelope, run_plugin

logger = logging.getLogger("focus.plugins.triggers")

_background_tasks: set[asyncio.Task] = set()


async def _db_path(db: aiosqlite.Connection) -> str:
    try:
        async with db.execute("PRAGMA database_list") as cur:
            row = await cur.fetchone()
        if row and row[2]:
            return row[2]
    except Exception:
        logger.debug("Could not resolve DB path from connection; falling back to DB_PATH")
    return str(DB_PATH)


async def _run_specs(
    db: aiosqlite.Connection,
    chat_id: str,
    event: str,
    message_id: str,
    transcript: list[dict] | None = None,
) -> list[dict]:
    specs = select_enabled_plugins(
        await get_chat_states(db, chat_id), trigger=event,
    )
    summaries: list[dict] = []
    for spec in specs:
        try:
            envelope, target, chat = await build_envelope(
                db,
                spec,
                invocation=event,
                chat_id=chat_id,
                message_id=message_id,
                transcript=transcript,
            )
            if target.get("role") not in spec.roles:
                continue
            result = await run_plugin(spec, envelope)
            summary = await apply_result(db, spec, result, chat, target)
            await db.commit()
            summary["plugin"] = spec.name
            logger.info(
                "trigger[%s] %s -> %s (status=%s)",
                event, spec.name, message_id, summary["status"],
            )
            summaries.append(summary)
        except Exception as e:
            logger.exception("trigger[%s] %s on %s failed", event, spec.name, message_id)
            summaries.append({
                "plugin": spec.name,
                "status": "error",
                "error": str(e),
                "output": None,
                "logs": [],
            })
    return summaries


async def _run_trigger(
    path: str,
    chat_id: str,
    event: str,
    message_id: str,
    transcript: list[dict] | None = None,
) -> None:
    try:
        async with open_db(path) as conn:
            conn.row_factory = aiosqlite.Row
            await _run_specs(conn, chat_id, event, message_id, transcript)
    except Exception:
        logger.exception("trigger[%s] failed for chat=%s msg=%s", event, chat_id, message_id)


async def schedule_trigger(
    db: aiosqlite.Connection,
    chat_id: str,
    event: str,
    message_id: str,
    transcript: list[dict] | None = None,
) -> None:
    path = await _db_path(db)
    task = asyncio.get_running_loop().create_task(
        _run_trigger(path, chat_id, event, message_id, transcript)
    )
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def run_trigger_sync(
    db: aiosqlite.Connection,
    chat_id: str,
    event: str,
    message_id: str,
    transcript: list[dict] | None = None,
) -> list[dict]:
    return await _run_specs(db, chat_id, event, message_id, transcript)
