from __future__ import annotations

import asyncio
import base64
import json
import logging
from dataclasses import dataclass, field
from typing import Any

import aiosqlite

from focus.core.media import compress_image, image_format_var, mime_for
from focus.core.tracked_fields import attach_to_message
from focus.db.chats import persist_tool_calls
from focus.plugins import PatchOp, PluginAction, PluginFile, PluginResult, PluginSpec, ToolCall
from focus.plugins.actions import apply_patches, validate_patch
from focus.plugins.runner import build_envelope, run_plugin
from focus.plugins.tools import coerce_array_args, truncate, validate_tool_args

logger = logging.getLogger("focus.plugins.executor")


@dataclass
class ToolResult:
    call_id: str
    content: str
    is_error: bool = False
    extra_message: dict | None = None
    image_data_url: str | None = None


@dataclass
class PluginToolState:
    deferred_patches: list[PatchOp] = field(default_factory=list)
    deferred_patch_activate: bool = True
    preview_segments: list[dict] | None = None
    deferred_swipes: list[tuple[PluginAction, str | None]] = field(default_factory=list)
    deferred_files: list[PluginFile] = field(default_factory=list)
    stopped: bool = False


def extract_image_url(result) -> str | None:
    extra = getattr(result, "extra_message", None)
    if not extra:
        return None
    content = extra.get("content", [])
    if not isinstance(content, list):
        return None
    for part in content:
        if isinstance(part, dict) and part.get("type") == "image_url":
            url = part.get("image_url", {}).get("url")
            if url:
                return url
    return None


def _log_result(plugin_name: str, result: PluginResult) -> list[dict]:
    logs: list[dict] = []
    for log in result.logs:
        if log.level == "warning":
            logger.warning("plugin[%s] %s", plugin_name, log.message)
        elif log.level == "error":
            logger.error("plugin[%s] %s", plugin_name, log.message)
        else:
            logger.info("plugin[%s] %s: %s", plugin_name, log.level, log.message)
        logs.append({"level": log.level, "message": log.message})
    return logs


def _plugin_event(plugin_name: str, result: PluginResult, logs: list[dict]) -> dict:
    event = {
        "type": "plugin",
        "name": plugin_name,
        "invocation": "llm",
        "status": result.status,
        "error": result.error,
        "output": result.output,
        "logs": logs,
    }
    if result.stop:
        event["stop"] = True
    return event


async def _send_to_model_images(
    plugin_name: str, files: list[PluginFile]
) -> tuple[int, list[str], str | None, str | None]:
    """Convert send_to_model image files to the current format.

    Returns ``(count, converted_urls, first_raw_url, error)``. *first_raw_url*
    is the original data URL of the first image, kept for persistence so the
    asset is stored verbatim and compressed on read.
    """
    fmt = image_format_var.get()
    out_mime = mime_for(fmt)
    converted_urls: list[str] = []
    first_raw_url: str | None = None
    count = 0

    for f in files:
        if not f.send_to_model:
            continue
        if not f.mime.startswith("image/"):
            logger.warning(
                "plugin[%s] ignoring non-image send_to_model file %s (%s)",
                plugin_name, f.name, f.mime,
            )
            continue
        try:
            raw = base64.b64decode(f.data, validate=True)
        except Exception:
            return count, converted_urls, first_raw_url, f"invalid base64 in file {f.name}"
        try:
            converted = await asyncio.to_thread(compress_image, raw, fmt)
        except Exception as e:
            return count, converted_urls, first_raw_url, f"image could not be processed: {e}"
        converted_b64 = base64.b64encode(converted).decode("ascii")
        converted_urls.append(f"data:{out_mime};base64,{converted_b64}")
        if first_raw_url is None:
            raw_b64 = base64.b64encode(raw).decode("ascii")
            first_raw_url = f"data:{f.mime};base64,{raw_b64}"
        count += 1

    return count, converted_urls, first_raw_url, None


def _internal_image_message(plugin_name: str, urls: list[str]) -> dict:
    parts: list[dict[str, Any]] = [{"type": "text", "text": f"<{plugin_name}>"}]
    parts.extend({"type": "image_url", "image_url": {"url": url}} for url in urls)
    parts.append({"type": "text", "text": f"</{plugin_name}>"})
    return {"role": "user", "content": parts, "internal": True}


async def execute_tool_round(
    tool_calls_list: list[ToolCall],
    plugins_by_name: dict[str, PluginSpec],
    read_only: bool,
    *,
    chat_id: str,
    asst_msg_id: str,
    variant_id: str | None,
    db: aiosqlite.Connection | None,
    target: dict | None,
    transcript: list[dict] | None,
    tool_state: PluginToolState,
    disable_multimodal: bool = False,
) -> tuple[list[ToolResult], list[dict], bool]:
    results: list[ToolResult] = []
    plugin_events: list[dict] = []

    for call in tool_calls_list:
        plugin = plugins_by_name.get(call.name)
        if plugin is None:
            results.append(ToolResult(call.id, f"unknown tool: {call.name}", is_error=True))
            logger.warning("Tool call blocked: unknown tool %s", call.name)
            continue
        if read_only and plugin.tool is not None and plugin.tool.writes:
            results.append(
                ToolResult(call.id, "tool unavailable in read-only mode", is_error=True)
            )
            logger.warning("Tool call blocked: %s (read-only mode)", call.name)
            continue

        args = coerce_array_args(plugin, call.arguments or {})
        arg_error = validate_tool_args(plugin, args)
        if arg_error:
            results.append(ToolResult(call.id, f"error: {arg_error}", is_error=True))
            continue

        try:
            envelope, _, _ = await build_envelope(
                db,
                plugin,
                invocation="llm",
                chat_id=chat_id,
                message_id=asst_msg_id,
                target=target,
                transcript=transcript,
                args=args,
            )
            result = await run_plugin(plugin, envelope)
        except Exception as e:
            logger.exception("Plugin %s failed for chat_id=%s", plugin.name, chat_id)
            results.append(ToolResult(call.id, truncate(f"error: {e}"), is_error=True))
            continue

        logs = _log_result(plugin.name, result)
        if logs or result.status == "error":
            plugin_events.append(_plugin_event(plugin.name, result, logs))

        if result.stop:
            tool_state.stopped = True

        if result.status == "error":
            content = truncate(f"error: {result.error or 'plugin failed'}")
            results.append(ToolResult(call.id, content, is_error=True))
            continue

        output = result.output or ""
        count, converted_urls, first_raw_url, image_error = await _send_to_model_images(
            plugin.name, result.files
        )
        if image_error:
            results.append(ToolResult(call.id, truncate(f"error: {image_error}"), is_error=True))
            continue

        extra_message = None
        image_data_url = None
        if converted_urls:
            extra_message = _internal_image_message(plugin.name, converted_urls)
            if count == 1:
                image_data_url = first_raw_url

        if output:
            content = truncate(output)
        elif count:
            content = (
                f"SUCCESS: Tool '{plugin.name}' returned {count} image(s); "
                "appended as a user message."
            )
        else:
            content = truncate(output)

        is_error = False
        action = result.action
        if action is not None:
            if action.type == "create_swipe":
                tool_state.deferred_swipes.append((action, result.output))
            elif action.type == "patch":
                if tool_state.preview_segments is not None:
                    base_segments = tool_state.preview_segments
                else:
                    base_segments = (target or {}).get("segments") or []
                patch_error = validate_patch(base_segments, action.patches)
                if patch_error:
                    content = truncate(f"error: {patch_error}")
                    is_error = True
                else:
                    patched, _ = apply_patches(base_segments, action.patches)
                    tool_state.preview_segments = patched
                    tool_state.deferred_patches.extend(action.patches)
                    tool_state.deferred_patch_activate = action.activate

        for f in result.files:
            if f.attach:
                tool_state.deferred_files.append(f)

        results.append(
            ToolResult(
                call.id,
                content,
                is_error=is_error,
                extra_message=extra_message,
                image_data_url=image_data_url,
            )
        )

    if tool_calls_list:
        await persist_tool_calls(chat_id, asst_msg_id, variant_id, tool_calls_list, results, db=db)

    return results, plugin_events, tool_state.stopped


async def apply_tool_round(
    loop_messages: list,
    tool_calls_list: list[ToolCall],
    plugins_by_name: dict[str, PluginSpec],
    read_only: bool,
    chat_id: str,
    asst_msg_id: str,
    variant_id: str,
    iter_collected: list[str],
    iter_meta: dict[str, Any] | None = None,
    disable_multimodal: bool = False,
    db: aiosqlite.Connection | None = None,
    target: dict | None = None,
    transcript: list[dict] | None = None,
    tool_state: PluginToolState | None = None,
) -> tuple[list[ToolResult], list[dict], bool]:
    asst_text = "".join(iter_collected).strip()
    asst_msg: dict = {"role": "assistant", "content": asst_text or None}
    if iter_meta:
        attach_to_message(asst_msg, iter_meta)
    asst_msg["tool_calls"] = [
        {
            "id": tc.id,
            "type": "function",
            "function": {"name": tc.name, "arguments": json.dumps(tc.arguments)},
        }
        for tc in tool_calls_list
    ]
    loop_messages.append(asst_msg)

    if tool_state is None:
        tool_state = PluginToolState()

    results, plugin_events, stopped = await execute_tool_round(
        tool_calls_list,
        plugins_by_name,
        read_only,
        chat_id=chat_id,
        asst_msg_id=asst_msg_id,
        variant_id=variant_id,
        db=db,
        target=target,
        transcript=transcript,
        tool_state=tool_state,
        disable_multimodal=disable_multimodal,
    )

    for r in results:
        loop_messages.append({"role": "tool", "tool_call_id": r.call_id, "content": r.content})
        if r.extra_message is not None:
            em = r.extra_message
            if disable_multimodal:
                content = em.get("content", [])
                if isinstance(content, list):
                    content = [p for p in content if p.get("type") == "text"]
                    if len(content) == 1:
                        em = {"role": "user", "content": content[0].get("text", "")}
                    else:
                        em = {"role": "user", "content": content}
            loop_messages.append(em)

    return results, plugin_events, stopped
