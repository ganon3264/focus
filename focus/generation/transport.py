"""SSE transports: live streaming and buffered completion."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from focus.core.retry import error_reason
from focus.generation.accumulator import GenAccumulator
from focus.generation.context import GenCtx
from focus.generation.engine import handle_event, run_generation_with_prefill
from focus.generation.hooks import (
    StreamPlugins,
    apply_deferred_plugins,
    generation_end_plugins,
)
from focus.generation.persistence import SaveFailedError, finalize_detached
from focus.generation.registry import register_generation, unregister_generation
from focus.plugins.triggers import schedule_trigger


def _sse(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"


@asynccontextmanager
async def _generation_session(ctx: GenCtx) -> AsyncIterator[tuple[str, GenAccumulator]]:
    variant_id = await ctx.resolve_variant_id()
    acc = GenAccumulator(variant_id=variant_id)
    active = register_generation(
        ctx.prompt.asst_msg_id, ctx.body.chat_id,
        ctx.stop_event or asyncio.Event(), ctx.prov_dict.get("id"),
    )
    ctx.active_gen = active
    try:
        await ctx.snapshot_prior_variant()
        yield variant_id, acc
    finally:
        unregister_generation(ctx.prompt.asst_msg_id, active)


def _start_event(ctx: GenCtx) -> str:
    return _sse({
        "type": "start",
        "message_id": ctx.prompt.asst_msg_id,
        "user_message_id": None if ctx.body.regenerate else ctx.prompt.user_msg_id,
    })


def _save_failed_event(e: SaveFailedError) -> str:
    return _sse({
        "type": "error",
        "error": f"Generation succeeded but save failed: {error_reason(e)}",
    })


async def stream_generate(ctx: GenCtx) -> AsyncIterator[str]:
    """Async generator that yields SSE-encoded lines for a streaming response."""
    async with _generation_session(ctx) as (variant_id, acc):
        stream_plugins = StreamPlugins(ctx, variant_id)
        try:
            yield _start_event(ctx)
            for plugin_event in await stream_plugins.start():
                yield _sse(plugin_event)
            async for event in run_generation_with_prefill(ctx, variant_id, acc):
                if event["type"] == "token":
                    stream_plugins.feed(event["text"])
                payload = await handle_event(acc, event, ctx)
                if event["type"] == "done":
                    reason = event.get("finish_reason") or (payload or {}).get("finish_reason")
                    for plugin_event in await stream_plugins.finish(reason):
                        yield _sse(plugin_event)
                    for deferred_event in await apply_deferred_plugins(ctx, acc):
                        yield _sse(deferred_event)
                    # Wait for generation_end rewrites so the reply finalizes as the
                    # rewritten swipe, and emit their result for client toasts.
                    async for ext_event in generation_end_plugins(ctx):
                        yield _sse(ext_event)
                    if payload is not None:
                        yield _sse(payload)
                    return
                if event["type"] == "superseded":
                    await stream_plugins.close()
                    return
                if payload is not None:
                    yield _sse(payload)
                for plugin_event in stream_plugins.drain():
                    yield _sse(plugin_event)
                if event["type"] == "error":
                    await stream_plugins.close()
                    return
        except SaveFailedError as e:
            yield _save_failed_event(e)
        except GeneratorExit:
            await finalize_detached(ctx, acc)
        except asyncio.CancelledError:
            await finalize_detached(ctx, acc)
            raise
        finally:
            await stream_plugins.close()


async def non_stream_generate(ctx: GenCtx) -> AsyncIterator[str]:
    """Buffered generation over an SSE transport.

    The provider response is accumulated server-side exactly as before — nothing
    partial is ever rendered, which matters for providers whose safety filtering
    differs between streaming and buffered calls (e.g. Google). The transport is
    still SSE so live retry feedback reaches the client; the finished text is
    replayed as a single token just before ``done``.
    """
    async with _generation_session(ctx) as (variant_id, acc):
        try:
            yield _start_event(ctx)
            async for event in run_generation_with_prefill(ctx, variant_id, acc):
                payload = await handle_event(acc, event, ctx)
                if event["type"] in ("plugin", "retry"):
                    if payload is not None:
                        yield _sse(payload)
                    continue
                if event["type"] == "superseded":
                    # Replaced by a newer request; close silently (accumulator was
                    # finalized as a discard by handle_event).
                    return
                if event["type"] == "error":
                    if payload is not None:
                        yield _sse(payload)
                    return
                if event["type"] == "done":
                    for deferred_event in await apply_deferred_plugins(ctx, acc):
                        yield _sse(deferred_event)
                    stream_plugins = StreamPlugins(ctx, variant_id)
                    try:
                        for plugin_event in await stream_plugins.start():
                            yield _sse(plugin_event)
                        stream_plugins.feed(acc.full_text())
                        reason = event.get("finish_reason") or (payload or {}).get("finish_reason")
                        for plugin_event in await stream_plugins.finish(reason):
                            yield _sse(plugin_event)
                    finally:
                        await stream_plugins.close()
                    # generation_end stays fire-and-forget in buffered mode.
                    if ctx.prompt.asst_msg_id and ctx.db is not None:
                        await schedule_trigger(
                            ctx.db, ctx.body.chat_id, "generation_end", ctx.prompt.asst_msg_id,
                        )
                    text = acc.full_text()
                    if text:
                        yield _sse({"type": "token", "text": text})
                    if payload is not None:
                        yield _sse(payload)
                    return
        except SaveFailedError as e:
            yield _save_failed_event(e)
        except GeneratorExit:
            await finalize_detached(ctx, acc)
        except asyncio.CancelledError:
            await finalize_detached(ctx, acc)
            raise
