import asyncio
import json
import logging

import aiosqlite
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from focus.core.database import get_db
from focus.core.logger import get_logger
from focus.core.media import set_image_format
from focus.core.models import StreamRequest
from focus.core.retry import RetryConfig
from focus.db.plugins import get_enabled_plugins
from focus.generation.context import GenCtx
from focus.generation.provider import load_provider, log_outbound_payload
from focus.generation.registry import request_stop
from focus.generation.transport import non_stream_generate, stream_generate
from focus.plugins import PluginSpec
from focus.plugins.tools import (
    DEFAULT_MAX_TOOL_ITERATIONS,
    active_plugins,
    clamp_tool_iterations,
    to_provider_tools,
)
from focus.plugins.triggers import schedule_trigger
from focus.routers.stream_utils import (
    _last_active_role,
    get_prompt_context,
    prepare_generation_messages,
)

router = APIRouter()
logger = get_logger("routers.stream")


@router.post("/stream")
async def stream(body: StreamRequest, db: aiosqlite.Connection = Depends(get_db)):
    """Generate a streaming completion from the selected provider.

    Loads the provider config, resolves secrets, builds the prompt context,
    streams tokens via SSE, and persists the result as a message variant.
    Supports an iterative tool-calling loop when tools_enabled=True.
    """
    provider, prov_dict = await load_provider(db, body.provider_id)

    try:
        prov_config = json.loads(prov_dict.get("config_json") or "{}")
    except json.JSONDecodeError:
        prov_config = {}
    retry_config = RetryConfig.from_config(prov_config)

    fmt = (body.samplers or {}).get("image_format", "webp")
    set_image_format(fmt)

    logger.debug(
        "stream: chat_id=%s provider=%s model=%s regenerate=%s user_message=%r attachment_ids=%s",
        body.chat_id, prov_dict["name"], prov_dict.get("model", "?"),
        body.regenerate, body.user_message, body.attachment_ids,
    )

    # Server owns the send-vs-regenerate decision. A client whose DOM drifted
    # (e.g. a stop whose partial save landed after the post-abort refresh) must
    # not be able to turn a typed message into a swipe on the previous reply.
    if body.regenerate:
        if body.user_message.strip() or body.attachment_ids:
            logger.warning(
                "Ignoring regenerate=True for chat=%s: user message/attachments present",
                body.chat_id,
            )
            body.regenerate = False
        elif (
            body.continue_text is None
            and not body.continue_reasoning
            and await _last_active_role(db, body.chat_id) == "user"
        ):
            logger.warning(
                "Ignoring regenerate=True for chat=%s: last turn is a user message",
                body.chat_id,
            )
            body.regenerate = False

    prompt_ctx = await get_prompt_context(
        db, body.chat_id, body.regenerate, body.user_message, body.attachment_ids, persist=True
    )

    # Generation-scoped event; registration is handled by stream_generate / non_stream_generate
    stop_event = asyncio.Event()

    logger.debug(
        "stream: ctx returned asst_msg_id=%s user_msg_id=%s next_variant_index=%d messages=%d",
        prompt_ctx.asst_msg_id, prompt_ctx.user_msg_id, prompt_ctx.next_variant_index, len(prompt_ctx.messages),
    )

    # Fire-and-forget: auto-run plugins subscribed to generation_start.
    # Fresh sends target the user message; regenerates target the assistant slot.
    gen_start_target = prompt_ctx.user_msg_id or prompt_ctx.asst_msg_id
    if gen_start_target:
        await schedule_trigger(db, body.chat_id, "generation_start", gen_start_target)

    # Continue: update the current variant in-place instead of creating a new swipe
    if body.continue_text and body.regenerate and prompt_ctx.asst_msg_id:
        async with db.execute("SELECT active_index FROM messages WHERE id = ?", (prompt_ctx.asst_msg_id,)) as cur:
            row = await cur.fetchone()
        if row is not None:
            prompt_ctx.next_variant_index = row[0]

    messages, gen_kwargs = await prepare_generation_messages(
        prov_dict, body, prompt_ctx.messages, provider, body.chat_id,
    )

    # `stream_enabled` selects both the provider API mode and the transport:
    # true -> live streaming, false -> a buffered provider call (SSE still).
    use_stream = bool(gen_kwargs.pop("stream_enabled", True))
    gen_kwargs["stream"] = use_stream

    # Tool calling setup
    tools_enabled = body.tools_enabled
    tool_read_only = body.tool_read_only
    disable_multimodal = (body.samplers or {}).get("disable_multimodal", False)

    if tools_enabled and not provider.supports_tools:
        tools_enabled = False
        logger.debug("Tools disabled: provider %s does not support tool calling", prov_dict.get("type"))

    tools_by_name: dict[str, PluginSpec] = {}
    max_tool_iterations = DEFAULT_MAX_TOOL_ITERATIONS
    if tools_enabled:
        async with db.execute(
            "SELECT max_tool_iterations FROM chats WHERE id = ?", (body.chat_id,)
        ) as cur:
            chat_row = await cur.fetchone()
        if chat_row and chat_row["max_tool_iterations"] is not None:
            max_tool_iterations = clamp_tool_iterations(chat_row["max_tool_iterations"])
        cur_plugins = active_plugins(
            await get_enabled_plugins(db, body.chat_id),
            tool_read_only,
            disable_multimodal=disable_multimodal,
        )
        tools_payload = to_provider_tools(cur_plugins)
        tools_by_name = {p.name: p for p in cur_plugins}
        if tools_payload:
            gen_kwargs["tools"] = tools_payload
            gen_kwargs["tool_choice"] = "auto"

    # Debug log
    if logger.isEnabledFor(logging.DEBUG):
        log_outbound_payload(messages, gen_kwargs, prov_dict)

    gctx = GenCtx(
        body=body, prompt=prompt_ctx,
        messages=messages, gen_kwargs=gen_kwargs,
        provider=provider, prov_dict=prov_dict,
        tools_enabled=tools_enabled,
        tools_by_name=tools_by_name, tool_read_only=tool_read_only,
        disable_multimodal=disable_multimodal, stop_event=stop_event, db=db,
        max_tool_iterations=max_tool_iterations, retry_config=retry_config,
    )

    # Dispatch — both modes use an SSE transport; buffered mode just doesn't
    # forward tokens until the response is complete.
    generator = stream_generate(gctx) if use_stream else non_stream_generate(gctx)
    return StreamingResponse(
        generator,
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/stop-generation/{message_id}")
async def stop_generation(message_id: str):
    """Set the stop event for an active generation.

    The SSE generator checks this event between tokens and drains gracefully,
    sending a ``done`` event so the frontend's read loop completes normally.
    """
    if not request_stop(message_id):
        raise HTTPException(404, "No active generation found")
    return {"ok": True}
