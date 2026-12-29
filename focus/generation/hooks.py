"""Plugin hooks around a generation: deferred actions, generation_end, stream observers."""

import logging
from collections.abc import AsyncIterator

import anyio

from focus.core.retry import error_reason
from focus.generation.accumulator import GenAccumulator
from focus.generation.context import GenCtx
from focus.generation.provider import build_llm_target
from focus.plugins.actions import apply_patch_action, apply_swipe_action, attach_files
from focus.plugins.runner import project_transcript
from focus.plugins.stream import StreamPluginSession, start_stream_session
from focus.plugins.triggers import run_trigger_sync

logger = logging.getLogger("focus.generation.hooks")


async def apply_deferred_plugins(ctx: GenCtx, acc: GenAccumulator) -> list[dict]:
    state = ctx.tool_state
    events: list[dict] = []
    if ctx.db is None or not ctx.prompt.asst_msg_id:
        return events
    if not (state.deferred_patches or state.deferred_swipes or state.deferred_files):
        return events
    chat_id = ctx.body.chat_id
    asst_msg_id = ctx.prompt.asst_msg_id
    active_variant_id = acc.variant_id

    def error_event(error: str) -> dict:
        return {
            "type": "plugin",
            "name": "plugin",
            "invocation": "llm",
            "status": "error",
            "error": error,
            "output": None,
            "logs": [],
        }

    if state.deferred_patches:
        try:
            new_variant, err = await apply_patch_action(
                ctx.db,
                chat_id,
                asst_msg_id,
                state.deferred_patches,
                acc.build_segments(),
                activate=state.deferred_patch_activate,
            )
            if err:
                logger.warning("Deferred patch failed for message_id=%s: %s", asst_msg_id, err)
                events.append(error_event(err))
            elif state.deferred_patch_activate:
                active_variant_id = new_variant["variant_id"]
        except Exception as e:
            logger.exception("Deferred patch failed for message_id=%s", asst_msg_id)
            events.append(error_event(error_reason(e)))

    for action, output in state.deferred_swipes:
        try:
            new_variant = await apply_swipe_action(
                ctx.db, chat_id, asst_msg_id, action, output=output,
            )
            if action.activate:
                active_variant_id = new_variant["variant_id"]
        except Exception as e:
            logger.exception("Deferred swipe failed for message_id=%s", asst_msg_id)
            events.append(error_event(error_reason(e)))

    if state.deferred_files:
        try:
            _, _, invalid_files = await attach_files(
                ctx.db, chat_id, asst_msg_id, active_variant_id, state.deferred_files,
            )
            for name in invalid_files:
                events.append(error_event(f"invalid base64 in file {name}"))
        except Exception as e:
            logger.exception("Deferred file attach failed for message_id=%s", asst_msg_id)
            events.append(error_event(error_reason(e)))

    await ctx.db.commit()
    return events


async def generation_end_plugins(ctx: GenCtx) -> AsyncIterator[dict]:
    """Await generation_end triggers and yield one SSE event per plugin.

    Runs before ``done`` so the rewrite is the active variant by the time the
    client reloads it, and surfaces success/error as toasts.
    """
    if not ctx.prompt.asst_msg_id or ctx.db is None:
        return
    transcript = project_transcript(ctx.messages)
    try:
        summaries = await run_trigger_sync(
            ctx.db, ctx.body.chat_id, "generation_end", ctx.prompt.asst_msg_id,
            transcript=transcript,
        )
    except Exception as e:
        logger.exception("generation_end triggers failed for chat=%s", ctx.body.chat_id)
        summaries = [{
            "plugin": "plugin",
            "status": "error",
            "error": error_reason(e),
            "logs": [],
            "output": None,
        }]
    for s in summaries:
        yield {
            "type": "plugin",
            "name": s["plugin"],
            "invocation": "generation_end",
            "status": s["status"],
            "error": s["error"],
            "output": s["output"],
            "logs": s["logs"],
        }


class StreamPlugins:
    def __init__(self, ctx: GenCtx, variant_id: str) -> None:
        self._ctx = ctx
        self._variant_id = variant_id
        self._session: StreamPluginSession | None = None

    async def start(self) -> list[dict]:
        ctx = self._ctx
        if ctx.db is None or not ctx.prompt.asst_msg_id:
            return []
        target = await build_llm_target(
            ctx.db,
            ctx.body.chat_id,
            ctx.prompt.asst_msg_id,
            self._variant_id,
            None,
            ctx.prov_dict.get("model", ""),
        )
        self._session = await start_stream_session(
            ctx.db,
            chat_id=ctx.body.chat_id,
            target=target,
            transcript=project_transcript(ctx.messages),
        )
        return self.drain()

    def feed(self, text: str) -> None:
        if self._session is not None:
            self._session.feed_token(text)

    def drain(self) -> list[dict]:
        if self._session is None:
            return []
        return self._session.drain_now()

    async def finish(self, finish_reason: str | None) -> list[dict]:
        if self._session is None:
            return []
        await self._session.finish(
            message_id=self._ctx.prompt.asst_msg_id,
            variant_id=self._variant_id,
            finish_reason=finish_reason,
        )
        return self.drain()

    async def close(self) -> None:
        if self._session is None:
            return
        with anyio.CancelScope(shield=True):
            await self._session.close()
