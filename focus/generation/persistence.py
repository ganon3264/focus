"""Variant persistence: finalize, detached finalize, checkpoints, supersede discard."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

import aiosqlite
import anyio

from focus.core.database import DB_PATH, open_db
from focus.db.chats import (
    discard_variant,
    restore_variant,
    rollback_assistant,
    upsert_variant,
)
from focus.generation.accumulator import GenAccumulator
from focus.generation.context import GenCtx

logger = logging.getLogger("focus.generation.persistence")

# Mid-stream partial-save cadence. Wall-clock based (not token-count) so the
# write rate is independent of provider speed and reply length.
CHECKPOINT_INTERVAL_SECS = 2.0


class SaveFailedError(Exception):
    """Raised when the final variant save fails during a successful generation."""


@asynccontextmanager
async def detached_conn(db: aiosqlite.Connection | None) -> AsyncIterator[aiosqlite.Connection]:
    """Open a standalone connection to the same database file as *db*.

    Post-disconnect writes need a connection that survives the response, but
    they must not silently retarget ``DB_PATH`` — the file is read back from
    *db* so injected/overridden connections keep working.
    """
    path = str(DB_PATH)
    if db is not None:
        try:
            async with db.execute("PRAGMA database_list") as cur:
                row = await cur.fetchone()
            if row and row[2]:
                path = row[2]
        except Exception:
            logger.debug("Could not resolve database file from request connection; "
                         "falling back to DB_PATH")
    async with open_db(path) as conn:
        conn.row_factory = aiosqlite.Row
        yield conn


async def finalize_gen(
    ctx: GenCtx,
    acc: GenAccumulator,
    *,
    success: bool = False,
    conn: aiosqlite.Connection | None = None,
) -> None:
    """Idempotent final save. Persists variant or rolls back the empty assistant slot.

    *conn* overrides the request-scoped connection (see ``finalize_detached``).
    ``acc.finalized`` is set only once the write actually completed: a save cut
    short by cancellation must stay retryable, otherwise the assistant row is
    stranded without a variant — invisible to history and to the message list.
    """
    if acc.finalized:
        return
    db = conn if conn is not None else ctx.db
    acc.close_iteration()
    segments = acc.build_segments()
    # Tool-call-only rounds carry no text/reasoning but must still persist their
    # segments; anything else without content is an empty run (stop/supersede
    # before the first token) that must not create a blank variant.
    has_persistable = acc.has_content or bool(acc.tool_groups)

    if not has_persistable:
        if not ctx.body.regenerate:
            await rollback_assistant(ctx.prompt.asst_msg_id, db=db)
        acc.finalized = True
        return

    try:
        variant_meta_json = json.dumps(acc.full_variant_meta()) if acc.full_variant_meta() else None
        await upsert_variant(
            ctx.body.chat_id, ctx.prompt.asst_msg_id, ctx.prompt.next_variant_index,
            acc.full_text(), ctx.body.regenerate, ctx.prov_dict.get("model", ""),
            variant_id=acc.variant_id, variant_meta=variant_meta_json,
            segments_json=json.dumps(segments) if segments else None,
            db=db,
        )
        acc.finalized = True
    except Exception as e:
        logger.exception("Failed to save variant for message_id=%s", ctx.prompt.asst_msg_id)
        if not ctx.body.regenerate:
            await rollback_assistant(ctx.prompt.asst_msg_id, db=db)
        acc.finalized = True
        if success:
            raise SaveFailedError(e) from e


async def finalize_detached(ctx: GenCtx, acc: GenAccumulator) -> None:
    """Finalize after the client hung up mid-generation.

    A disconnect is delivered as a pending cancellation from Starlette's cancel
    scope, so the first await inside the handler would abort immediately and the
    partial (or the rollback) would be silently lost, stranding an empty
    assistant row. Shielding lets the write finish, and it runs on a connection
    of its own because the request's connection is being torn down alongside
    the response.
    """
    with anyio.CancelScope(shield=True):
        async with detached_conn(ctx.db) as conn:
            await finalize_gen(ctx, acc, conn=conn)


async def checkpoint_variant(ctx: GenCtx, acc: GenAccumulator) -> None:
    """Mid-stream partial save. Cadence decided by callers (timed / forced).

    Segments must be written even on a partial save: ``upsert_variant``'s
    UPDATE assigns every column, so omitting them would null out the segment
    structure and drop tool-call boundaries from a mid-stream re-render.
    """
    vm = json.dumps(acc.full_variant_meta()) if acc.full_variant_meta() else None
    segments = acc.build_segments(snapshot=True)
    try:
        await upsert_variant(
            ctx.body.chat_id, ctx.prompt.asst_msg_id, ctx.prompt.next_variant_index,
            acc.full_text(), ctx.body.regenerate, ctx.prov_dict.get("model", ""),
            variant_id=acc.variant_id, variant_meta=vm,
            segments_json=json.dumps(segments) if segments else None,
            db=ctx.db,
        )
    except SaveFailedError:
        raise
    except Exception:
        logger.exception(
            "Mid-stream checkpoint failed for message_id=%s", ctx.prompt.asst_msg_id,
        )


async def maybe_checkpoint(ctx: GenCtx, acc: GenAccumulator) -> None:
    """Persist partials at most once per ``CHECKPOINT_INTERVAL_SECS``."""
    now = asyncio.get_running_loop().time()
    if now - acc.last_checkpoint < CHECKPOINT_INTERVAL_SECS:
        return
    acc.last_checkpoint = now
    await checkpoint_variant(ctx, acc)


async def discard_on_supersede(ctx: GenCtx, acc: GenAccumulator) -> None:
    prior = ctx.prior_variant
    if ctx.db is None or not ctx.prompt.asst_msg_id:
        acc.finalized = True
        return
    if prior is not None and prior["id"] == acc.variant_id:
        await restore_variant(
            acc.variant_id,
            content=prior["content"],
            model_name=prior["model_name"],
            variant_meta=prior["variant_meta"],
            segments_json=prior["segments_json"],
            db=ctx.db,
        )
    else:
        await discard_variant(
            ctx.body.chat_id,
            ctx.prompt.asst_msg_id,
            acc.variant_id,
            restore_active_index=prior["variant_index"] if prior is not None else None,
            db=ctx.db,
        )
        if prior is None:
            await rollback_assistant(ctx.prompt.asst_msg_id, db=ctx.db)
    acc.finalized = True
