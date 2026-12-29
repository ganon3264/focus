import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from dataclasses import dataclass, field
from itertools import count
from typing import Any

import aiosqlite
import anyio
import tiktoken
from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse, StreamingResponse

import focus.crud as crud
from focus.core.database import DB_PATH, get_db, open_db
from focus.core.logger import get_logger
from focus.core.macros import apply_macros, build_base_macros, with_macro_time
from focus.core.media import set_image_format
from focus.core.models import ItemizerRequest, StreamRequest
from focus.core.retry import RetryConfig, plan_retry
from focus.core.segments import build_segments
from focus.core.tracked_fields import TRACKED_FIELDS, build_full_meta, get_field, merge_delta
from focus.db.chats import (
    discard_variant,
    restore_variant,
    rollback_assistant,
    save_usage,
    upsert_variant,
)
from focus.db.providers import resolve_active_api_key
from focus.plugins import PluginSpec
from focus.plugins.actions import apply_patches, attach_files, create_swipe
from focus.plugins.executor import PluginToolState, apply_tool_round, extract_image_url
from focus.plugins.loader import get_all_plugins
from focus.plugins.stream import StreamPluginSession, start_stream_session
from focus.plugins.tools import (
    DEFAULT_MAX_TOOL_ITERATIONS,
    active_plugins,
    clamp_tool_iterations,
    to_provider_tools,
)
from focus.plugins.triggers import run_trigger_sync, schedule_trigger
from focus.providers import create_provider
from focus.routers.stream_utils import (
    AUDIO_TOKEN_ESTIMATE,
    PromptCtx,
    _image_dims_from_data_url,
    _last_active_role,
    estimate_image_tokens,
    get_prompt_context,
    prefill_reasoning,
    prepare_generation_messages,
)

router = APIRouter()
logger = get_logger("routers.stream")

# Mid-stream partial-save cadence. Wall-clock based (not token-count) so the
# write rate is independent of provider speed and reply length.
_CHECKPOINT_INTERVAL_SECS = 2.0

@dataclass
class _ActiveGeneration:
    """A registered in-flight generation.

    ``stop_event`` is the graceful-stop signal used by the stop endpoint.
    ``superseded`` marks a generation that a newer request has replaced: it
    must terminate without persisting anything that could clobber the new one.
    """

    chat_id: str
    stop_event: asyncio.Event
    provider_id: str | None = None
    superseded: bool = False


# Track active generations for graceful stop (message_id → record).
_active_generations: dict[str, _ActiveGeneration] = {}


def _register_generation(
    message_id: str,
    chat_id: str,
    stop_event: asyncio.Event,
    provider_id: str | None = None,
) -> _ActiveGeneration:
    """Register a generation, superseding any prior one in the same chat.

    A client that moves on (new send, regenerate, another tab) leaves the old
    request's server task alive. While it is sleeping in a retry backoff it
    won't notice the disconnect until its next write, so it would keep retrying
    on a stale provider/key. Superseding it here makes the old loop stop at its
    next checkpoint.
    """
    record = _ActiveGeneration(
        chat_id=chat_id, stop_event=stop_event, provider_id=provider_id
    )
    if not message_id:
        return record
    for existing_id, existing in list(_active_generations.items()):
        if existing.chat_id == chat_id:
            logger.warning(
                "Superseding generation for message_id=%s (chat=%s) with %s",
                existing_id, chat_id, message_id,
            )
            existing.superseded = True
            existing.stop_event.set()
    _active_generations[message_id] = record
    return record


def _unregister_generation(message_id: str, record: _ActiveGeneration) -> None:
    """Drop *record*, unless a newer generation already replaced it."""
    if _active_generations.get(message_id) is record:
        _active_generations.pop(message_id, None)


def stop_generations_for_provider(provider_id: str) -> int:
    """Gracefully stop active generations bound to *provider_id*.

    Called when a provider's request-affecting config changes (API key, base
    URL, model, params) or it is deleted, so an in-flight retry loop can't keep
    hammering the stale provider object. Partials are kept; this is a user-style
    stop, not a supersede.
    """
    stopped = 0
    for record in _active_generations.values():
        if record.provider_id == provider_id:
            record.stop_event.set()
            stopped += 1
    if stopped:
        logger.info(
            "Stopping %d active generation(s) for changed provider=%s",
            stopped, provider_id,
        )
    return stopped


@asynccontextmanager
async def _detached_conn(db: aiosqlite.Connection | None) -> AsyncIterator[aiosqlite.Connection]:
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


@dataclass
class _GenCtx:
    """Bundles all generation-scoped state so we don't thread 14 params."""
    body: StreamRequest
    prompt: PromptCtx
    messages: list[dict]
    gen_kwargs: dict
    provider: Any
    prov_dict: dict
    tools_enabled: bool
    tools_by_name: dict[str, PluginSpec]
    tool_read_only: bool
    disable_multimodal: bool
    stop_event: asyncio.Event | None
    db: aiosqlite.Connection | None
    max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS
    retry_config: RetryConfig = field(default_factory=RetryConfig)
    active_gen: _ActiveGeneration | None = None
    prior_variant: dict | None = None
    tool_state: PluginToolState = field(default_factory=PluginToolState)

    async def snapshot_prior_variant(self) -> None:
        if self.prior_variant is not None or not self.prompt.asst_msg_id or self.db is None:
            return
        async with self.db.execute(
            "SELECT mv.id, mv.variant_index, mv.content, mv.model_name, mv.variant_meta, mv.segments_json"
            " FROM messages m JOIN message_variants mv"
            " ON mv.message_id = m.id AND mv.variant_index = m.active_index"
            " WHERE m.id = ? AND m.chat_id = ?",
            (self.prompt.asst_msg_id, self.body.chat_id),
        ) as cur:
            row = await cur.fetchone()
        self.prior_variant = dict(row) if row else None

    async def resolve_variant_id(self) -> str:
        """Return the existing variant id for continue (update in-place),
        or a new UUID for new messages and regeneration swipes."""
        if self.body.regenerate and self.body.continue_text and self.prompt.asst_msg_id and self.db:
            async with self.db.execute(
                "SELECT mv.id FROM message_variants mv"
                " JOIN messages m ON mv.message_id = m.id AND mv.variant_index = m.active_index"
                " WHERE m.id = ?",
                (self.prompt.asst_msg_id,),
            ) as cur:
                row = await cur.fetchone()
                if row:
                    return row[0]
        return str(uuid.uuid4())


class _SaveFailedError(Exception):
    """Raised when the final variant save fails during a successful generation."""


async def _load_provider(
    db: aiosqlite.Connection, provider_id: str
) -> tuple:
    """Fetch provider row, resolve secrets, create provider instance.
    Returns (provider, prov_dict)."""
    async with db.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)) as cur:
        prov_row = await cur.fetchone()
    if not prov_row:
        raise HTTPException(404, "Provider not found")
    prov_dict = dict(prov_row)
    prov_dict["api_key"] = await resolve_active_api_key(db, prov_dict)
    provider = create_provider(prov_dict)
    return provider, prov_dict


def _log_outbound_payload(
    messages: list[dict],
    gen_kwargs: dict,
    prov_dict: dict,
) -> None:
    """Log the outbound payload. Messages are only summarized here — the
    provider layer logs the full raw payload, so this avoids duplication."""
    logger.debug("Provider: %s (%s)", prov_dict.get("name"), prov_dict.get("model"))
    logger.debug("Samplers:\n%s", json.dumps(gen_kwargs, indent=2))
    roles = [m.get("role", "?") for m in messages]
    attachments = sum(
        1
        for m in messages
        if isinstance(m.get("content"), list)
        for part in m["content"]
        if part.get("type") in ("image_url", "input_audio")
    )
    summary = f"{len(messages)} msgs ({', '.join(roles)})"
    if attachments:
        summary += f" + {attachments} attachment{'s' if attachments > 1 else ''}"
    logger.debug("Messages: %s", summary)


def _format_error(e: Exception) -> str:
    """Return a non-empty string representation of an exception."""
    msg = str(e)
    if not msg or msg == "()":
        msg = repr(e)
    return msg


def _error_reason(e: Exception) -> str:
    """Best human-readable line for a provider error.

    SDK exceptions expose ``.message``; Google's is far cleaner than its
    ``str()``, which appends the raw JSON body. Fall back to ``_format_error``
    when the attribute is missing or empty.
    """
    msg = getattr(e, "message", None)
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    return _format_error(e)


def _retry_event(plan, attempt: int, retry_config: RetryConfig, exc: Exception) -> dict:
    cls = plan.classification
    return {
        "type": "retry",
        "attempt": attempt + 1,
        "max": retry_config.max_retries,
        "delay": round(plan.delay, 2),
        "kind": cls.kind,
        "status": cls.status,
        "reason": _error_reason(exc),
    }


async def _sleep_or_stop(delay: float, stop_event: asyncio.Event | None) -> bool:
    """Sleep for *delay*, returning True if a stop was requested instead."""
    if stop_event is None:
        await asyncio.sleep(delay)
        return False
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
        return True
    except TimeoutError:
        return False


async def buffered_completion_with_retry(
    provider,
    messages: list[dict],
    gen_kwargs: dict,
    retry_config: RetryConfig,
    stop_event: asyncio.Event | None = None,
    attempt_timeout: float | None = None,
) -> AsyncIterator[dict]:
    """Buffered completion with the shared retry policy.

    Yields zero or more ``retry`` events while backing off, then exactly one
    terminal event: ``{"type": "text", ...}`` on success, ``{"type": "error",
    ...}`` on failure, or ``{"type": "error", "stopped": True}`` when stopped.
    Used by paths that need a final string rather than a live token stream
    (summarization). Because nothing is shown to the client before completion,
    a failed attempt is always safe to replay — unlike live streaming, there
    is no partial output to duplicate.
    """
    attempt = 0
    waited_total = 0.0

    async def _collect() -> str:
        parts: list[str] = []
        async for event in provider.stream_complete(messages, **gen_kwargs):
            etype = event.get("type")
            if etype == "token":
                parts.append(event.get("text") or "")
            elif etype == "error":
                raise RuntimeError(event.get("error") or "Provider error")
        return "".join(parts).strip()

    while True:
        if stop_event is not None and stop_event.is_set():
            yield {"type": "error", "error": "Stopped", "stopped": True}
            return
        try:
            pending = (
                asyncio.wait_for(_collect(), timeout=attempt_timeout)
                if attempt_timeout is not None
                else _collect()
            )
            text, stopped = await _await_or_stop(pending, stop_event)
        except Exception as e:
            plan = plan_retry(e, attempt, retry_config, waited_total)
            if plan.retry:
                logger.warning(
                    "Buffered completion attempt %d/%d failed (%s); retrying in %.1fs: %s",
                    attempt + 1, retry_config.max_retries, plan.classification.kind, plan.delay,
                    _format_error(e),
                )
                yield _retry_event(plan, attempt, retry_config, e)
                if await _sleep_or_stop(plan.delay, stop_event):
                    yield {"type": "error", "error": "Stopped", "stopped": True}
                    return
                waited_total += plan.delay
                attempt += 1
                continue
            logger.exception("Buffered completion failed")
            yield {"type": "error", "error": _error_reason(e)}
            return

        if stopped:
            yield {"type": "error", "error": "Stopped", "stopped": True}
            return
        if not text:
            yield {"type": "error", "error": _empty_response_error(None)}
            return
        yield {"type": "text", "text": text}
        return


async def _await_or_stop(awaitable, stop_event: asyncio.Event | None):
    """Await *awaitable*, cancelling it when *stop_event* fires first.

    Returns ``(result, False)`` or ``(None, True)`` on cancellation. A buffered
    upstream call is one long await, so a stop must cut the request instead of
    waiting for it to finish or time out.
    """
    task = asyncio.ensure_future(awaitable)
    if stop_event is None:
        return await task, False
    stop_task = asyncio.ensure_future(stop_event.wait())
    try:
        await asyncio.wait({task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result(), False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        return None, True
    finally:
        stop_task.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, stop_task, return_exceptions=True)


def _stop_terminal_event(active: _ActiveGeneration | None) -> dict:
    """Terminal event for a stop: a superseded run discards, a user stop keeps."""
    if active is not None and active.superseded:
        return {"type": "superseded"}
    return {"type": "done"}


_SAFETY_FINISH_HINTS = (
    "safety", "recitation", "block", "prohibited", "spii", "content_filter", "image_safety",
)


def _finish_reason(raw: str | None) -> str | None:
    """One word for the client: providers spell the token limit differently."""
    reason = (raw or "").strip().lower()
    if not reason:
        return None
    if "length" in reason or "max_tokens" in reason:
        return "length"
    return reason


def _empty_response_error(finish_reason: str | None) -> str:
    """Explain a generation that produced no text, reasoning, or tool calls."""
    reason = (finish_reason or "").lower()
    if any(hint in reason for hint in _SAFETY_FINISH_HINTS):
        return (
            "The provider returned no content — the response was likely blocked by its "
            f"safety filter (finish_reason={finish_reason})."
        )
    if "length" in reason or "max_tokens" in reason:
        return (
            "The provider returned no content before hitting the token limit "
            f"(finish_reason={finish_reason})."
        )
    if reason:
        return f"The provider returned an empty response (finish_reason={finish_reason})."
    return "The provider returned an empty response."


async def _build_llm_target(
    db: aiosqlite.Connection,
    chat_id: str,
    asst_msg_id: str,
    variant_id: str,
    acc: "_GenAccumulator",
    model_name: str,
) -> dict:
    position = 0
    created_at = None
    async with db.execute(
        "SELECT position, created_at FROM messages WHERE id = ?", (asst_msg_id,)
    ) as cur:
        row = await cur.fetchone()
    if row:
        position = row["position"]
        created_at = row["created_at"]

    raw_content = acc.full_text()
    content = raw_content
    try:
        async with db.execute(
            "SELECT character_id, persona_id, created_at FROM chats WHERE id = ?", (chat_id,)
        ) as cur:
            chat_row = await cur.fetchone()
        if chat_row:
            char = await crud.get_character(db, chat_row["character_id"])
            persona = await crud.get_persona(db, chat_row["persona_id"])
            macros = build_base_macros(
                (char or {}).get("card") or {},
                persona,
                model_name,
                at=chat_row["created_at"],
            )
            macros["_chat_id"] = chat_id
            content = apply_macros(raw_content, with_macro_time(macros, created_at))
    except Exception:
        logger.exception("Failed to resolve macros for llm target chat_id=%s", chat_id)
        content = raw_content

    return {
        "message_id": asst_msg_id,
        "variant_id": variant_id,
        "role": "assistant",
        "position": position,
        "content": content,
        "raw_content": raw_content,
        "segments": acc.build_segments(snapshot=True),
        "reasoning": acc.get_meta("reasoning"),
        "attachments": [],
        "tool_calls": [],
        "model_name": model_name,
        "created_at": created_at,
    }


async def _run_generation(
    provider,
    messages: list[dict],
    gen_kwargs: dict,
    tools_enabled: bool,
    tools_by_name: dict[str, PluginSpec],
    tool_read_only: bool,
    disable_multimodal: bool = False,
    chat_id: str = "",
    asst_msg_id: str = "",
    variant_id: str = "",
    active_gen: _ActiveGeneration | None = None,
    db: aiosqlite.Connection | None = None,
    max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS,
    retry_config: RetryConfig | None = None,
    acc: "_GenAccumulator | None" = None,
    tool_state: PluginToolState | None = None,
    model_name: str = "",
) -> AsyncIterator[dict]:
    """Run the tool-calling iteration loop.

    Yields structured event dicts:
      {"type": "token",       "text": str}
      {"type": "reasoning",   "text": str}
      {"type": "tool_calls",  "calls": [ToolCall, ...]}
      {"type": "tool_result", "call_id": str, "name": str,
                               "result": str, "is_error": bool}
      {"type": "plugin",      "name": str, "invocation": "llm", ...}
      {"type": "usage",       "usage": dict}
      {"type": "retry",       "attempt": int, "max": int,
                              "delay": float, "kind": str,
                              "status": int | None, "reason": str}
      {"type": "done"}
      {"type": "superseded"}
      {"type": "error",       "error": str}

    ``superseded`` is emitted instead of ``done`` when a newer request for the
    same chat replaced this one; the caller must not persist anything.

    GeneratorExit and CancelledError are deliberately not caught here;
    the caller (``_stream_generate`` or ``_non_stream_generate``) is
    responsible for cancellation cleanup since ``GeneratorExit`` is
    thrown at the outer generator's yield points.
    """
    loop_messages: list = list(messages)
    stop_event = active_gen.stop_event if active_gen else None
    if tool_state is None:
        tool_state = PluginToolState()

    # A budget of 0 means unlimited; otherwise the loop stops after that many
    # tool rounds. n.b. ``count()`` is infinite — the only exits are the model
    # declining to call tools, a stop request, or a provider/generation error.
    gen_had_content = False
    any_tool_calls = False
    last_finish_reason: str | None = None
    waited_total = 0.0

    iteration_budget = max_tool_iterations if tools_enabled else 1
    iterations = count() if iteration_budget == 0 else range(iteration_budget)
    for _iteration in iterations:
        if stop_event and stop_event.is_set():
            yield _stop_terminal_event(active_gen)
            return
        # Strip internal metadata before sending to the provider
        for msg in loop_messages:
            msg.pop("internal", None)
        iter_collected: list[str] = []
        iter_meta: dict[str, Any] = {}  # merged per-field values for this iteration
        tool_calls_list: list | None = None

        # Auto-retry: a fresh attempt budget per tool iteration. Only failures
        # that produced no client-visible event are retried; once a token (or
        # reasoning/meta) has been streamed the client has rendered it and a
        # replay would duplicate output.
        attempt = 0
        while True:
            attempt_emitted = False
            stream_finished = False
            try:
                async with aclosing(provider.stream_complete(loop_messages, **gen_kwargs)) as stream:
                    while True:
                        if stop_event and stop_event.is_set():
                            yield _stop_terminal_event(active_gen)
                            return
                        try:
                            event, stopped = await _await_or_stop(anext(stream), stop_event)
                        except StopAsyncIteration:
                            break
                        if stopped or (stop_event and stop_event.is_set()):
                            yield _stop_terminal_event(active_gen)
                            return
                        if event["type"] == "token":
                            attempt_emitted = True
                            gen_had_content = True
                            iter_collected.append(event["text"])
                            yield {"type": "token", "text": event["text"]}
                        elif event["type"] == "meta":
                            attempt_emitted = True
                            gen_had_content = True
                            name = event["field"]
                            cfg = TRACKED_FIELDS.get(name)
                            if cfg:
                                if cfg["merge"] == "append":
                                    merge_delta(iter_meta.setdefault(name, []), name, event["value"])
                                elif cfg["merge"] == "index":
                                    merge_delta(iter_meta.setdefault(name, {}), name, event["value"])
                            yield event  # let _handle_event accumulate + forward to SSE
                        elif event["type"] == "usage":
                            yield {"type": "usage", "usage": event["usage"]}
                        elif event["type"] == "tool_calls":
                            attempt_emitted = True
                            any_tool_calls = True
                            tool_calls_list = event["calls"]
                            break
                        elif event["type"] == "debug":
                            yield event
                        elif event["type"] == "done":
                            last_finish_reason = event.get("finish_reason")
                            break
                stream_finished = True
            except Exception as e:
                plan = plan_retry(
                    e, attempt, retry_config, waited_total, blocked=attempt_emitted,
                )
                if plan.retry:
                    logger.warning(
                        "Provider error for chat_id=%s (attempt %d/%d, %s); retrying in %.1fs: %s",
                        chat_id, attempt + 1, retry_config.max_retries, plan.classification.kind,
                        plan.delay, _format_error(e),
                    )
                    yield _retry_event(plan, attempt, retry_config, e)
                    if await _sleep_or_stop(plan.delay, stop_event):
                        yield _stop_terminal_event(active_gen)
                        return
                    waited_total += plan.delay
                    attempt += 1
                    continue
                logger.exception("Completion failed for chat_id=%s", chat_id)
                yield {"type": "error", "error": _error_reason(e)}
                return
            if stream_finished:
                break

        if not tool_calls_list:
            if not gen_had_content and not any_tool_calls:
                logger.warning(
                    "Empty response for chat_id=%s (finish_reason=%s)",
                    chat_id, last_finish_reason,
                )
                yield {"type": "error", "error": _empty_response_error(last_finish_reason)}
                return
            yield {"type": "done"}
            return

        tool_calls_list = list(tool_calls_list)
        yield {"type": "tool_calls", "calls": tool_calls_list}

        logger.debug("Tool round (%d calls) for chat_id=%s", len(tool_calls_list), chat_id)

        transcript = [
            {"role": m.get("role"), "content": m.get("content")} for m in loop_messages
        ]
        target = None
        if acc is not None and db is not None:
            target = await _build_llm_target(
                db, chat_id, asst_msg_id, variant_id, acc, model_name,
            )

        try:
            results, plugin_events, stopped = await apply_tool_round(
                loop_messages, tool_calls_list, tools_by_name, tool_read_only,
                chat_id, asst_msg_id, variant_id, iter_collected, iter_meta,
                disable_multimodal=disable_multimodal, db=db,
                target=target, transcript=transcript, tool_state=tool_state,
            )
        except Exception as e:
            logger.exception("Tool round failed for chat_id=%s", chat_id)
            yield {"type": "error", "error": _error_reason(e)}
            return
        for plugin_event in plugin_events:
            yield plugin_event
        for r in results:
            yield {
                "type": "tool_result",
                "call_id": r.call_id,
                "name": next((tc.name for tc in tool_calls_list if tc.id == r.call_id), ""),
                "result": r.content,
                "is_error": r.is_error,
                "image_url": extract_image_url(r) or None,
            }
        if stopped:
            yield {"type": "done", "finish_reason": "plugin_stop"}
            return

    # Only reachable when the model kept requesting tools through the final
    # permitted iteration. Emit done anyway so the caller finalizes; otherwise
    # the last mid-stream checkpoint is all that is persisted and its stale
    # segment list silently drops every tool call from the rendered message.
    logger.warning(
        "Tool iteration cap (%d) reached for chat_id=%s; finalizing without a closing response",
        iteration_budget, chat_id,
    )
    yield {"type": "done"}


@dataclass
class _GenAccumulator:
    """Mutable state shared by both stream and non-stream generation paths.

    Tracks accumulated text, meta fields (reasoning, reasoning_details, etc.),
    slice boundaries at tool iterations, and tool-call groups so that
    ``build_segments()`` can reconstruct the iteration-by-iteration rendering.

    When *variant_id* is ``None`` a new UUID is generated automatically.
    Pass an existing variant_id (e.g. during regeneration) so that tool_calls
    and usage records are stored under the same id as the message_variants row.
    """
    text: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    last_checkpoint: float = 0.0
    text_slices: list[int] = field(default_factory=list)
    reasoning_slices: list[int] = field(default_factory=list)
    tool_groups: list[list[dict]] = field(default_factory=list)
    variant_id: str | None = None
    finalized: bool = False

    def __post_init__(self) -> None:
        if self.variant_id is None:
            self.variant_id = str(uuid.uuid4())

    def add_text(self, chunk: str) -> None:
        self.text.append(chunk)

    def add_meta(self, name: str, value: Any) -> None:
        cfg = TRACKED_FIELDS.get(name)
        if cfg is None:
            return
        if cfg["merge"] == "append":
            merge_delta(self.meta.setdefault(name, []), name, value)
        elif cfg["merge"] == "index":
            merge_delta(self.meta.setdefault(name, {}), name, value)

    def get_meta(self, name: str):
        return get_field(self.meta.get(name), name)

    def begin_tool_iteration(self, tool_calls: list) -> list[dict]:
        self.text_slices.append(len(self.text))
        reasoning_list = self.meta.get("reasoning", [])
        self.reasoning_slices.append(len(reasoning_list))
        group = [
            {
                'id': tc.id,
                'type': 'function',
                'function': {'name': tc.name, 'arguments': json.dumps(tc.arguments)},
            }
            for tc in tool_calls
        ]
        self.tool_groups.append(group)
        return group

    def update_tool_result(
        self, call_id: str, result: str, is_error: bool, image_url: str | None = None,
    ) -> None:
        if self.tool_groups:
            for tc in self.tool_groups[-1]:
                if tc['id'] == call_id:
                    tc['result'] = result
                    tc['is_error'] = is_error
                    tc['image_url'] = image_url or None
                    break

    def close_iteration(self) -> None:
        self.text_slices.append(len(self.text))
        reasoning_list = self.meta.get("reasoning", [])
        self.reasoning_slices.append(len(reasoning_list))

    def build_segments(self, snapshot: bool = False) -> list[dict]:
        reasoning_list = self.meta.get("reasoning", [])
        text_slices = self.text_slices
        reasoning_slices = self.reasoning_slices
        if snapshot and self.tool_groups:
            # Mid-stream snapshots have no trailing close slice yet (only
            # _finalize_gen calls close_iteration). Synthesize one at the
            # current position so the most recent tool group renders as a
            # boundary instead of being dropped.
            text_slices = text_slices + [len(self.text)]
            reasoning_slices = reasoning_slices + [len(reasoning_list)]
        return build_segments(
            text_slices, reasoning_slices,
            self.text, reasoning_list,
            tool_call_groups=self.tool_groups if self.tool_groups else None,
        )

    def full_text(self) -> str:
        return "".join(self.text)

    def full_variant_meta(self) -> dict:
        return build_full_meta(self.meta)

    @property
    def has_content(self) -> bool:
        return bool(self.full_text() or self.get_meta("reasoning"))


async def _run_generation_with_prefill(
    ctx: _GenCtx, variant_id: str, acc: _GenAccumulator
) -> AsyncIterator[dict]:
    """Emit prefill events if provider doesn't echo them, then delegate to ``_run_generation``."""
    if not ctx.provider.echoes_prefill:
        pref_r = prefill_reasoning(ctx.body, ctx.messages)
        if pref_r:
            yield {"type": "meta", "field": "reasoning", "value": pref_r}
        if ctx.body.continue_text:
            yield {"type": "token", "text": ctx.body.continue_text}

    async for event in _run_generation(
        ctx.provider, ctx.messages, ctx.gen_kwargs, ctx.tools_enabled,
        ctx.tools_by_name, ctx.tool_read_only, ctx.disable_multimodal,
        ctx.body.chat_id, ctx.prompt.asst_msg_id, variant_id,
        active_gen=ctx.active_gen, db=ctx.db,
        max_tool_iterations=ctx.max_tool_iterations,
        retry_config=ctx.retry_config,
        acc=acc, tool_state=ctx.tool_state, model_name=ctx.prov_dict.get("model", ""),
    ):
        yield event


async def _finalize_gen(
    ctx: _GenCtx,
    acc: _GenAccumulator,
    *,
    success: bool = False,
    conn: aiosqlite.Connection | None = None,
) -> None:
    """Idempotent final save. Persists variant or rolls back the empty assistant slot.

    *conn* overrides the request-scoped connection (see ``_finalize_detached``).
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
            raise _SaveFailedError(e) from e


async def _finalize_detached(ctx: _GenCtx, acc: _GenAccumulator) -> None:
    """Finalize after the client hung up mid-generation.

    A disconnect is delivered as a pending cancellation from Starlette's cancel
    scope, so the first await inside the handler would abort immediately and the
    partial (or the rollback) would be silently lost, stranding an empty
    assistant row. Shielding lets the write finish, and it runs on a connection
    of its own because the request's connection is being torn down alongside
    the response.
    """
    with anyio.CancelScope(shield=True):
        async with _detached_conn(ctx.db) as conn:
            await _finalize_gen(ctx, acc, conn=conn)


async def _checkpoint_variant(ctx: _GenCtx, acc: _GenAccumulator) -> None:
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
    except _SaveFailedError:
        raise
    except Exception:
        logger.exception(
            "Mid-stream checkpoint failed for message_id=%s", ctx.prompt.asst_msg_id,
        )


async def _maybe_checkpoint(ctx: _GenCtx, acc: _GenAccumulator) -> None:
    """Persist partials at most once per ``_CHECKPOINT_INTERVAL_SECS``."""
    now = asyncio.get_running_loop().time()
    if now - acc.last_checkpoint < _CHECKPOINT_INTERVAL_SECS:
        return
    acc.last_checkpoint = now
    await _checkpoint_variant(ctx, acc)


async def _discard_on_supersede(ctx: _GenCtx, acc: _GenAccumulator) -> None:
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


async def _handle_event(
    acc: _GenAccumulator, event: dict, ctx: _GenCtx
) -> dict | None:
    """Reduce one event from ``_run_generation``.

    Accumulates into *acc*, checkpoints to DB, returns the SSE payload
    the transport should send (``None`` for internal-only events like usage).
    """
    t = event["type"]

    if t == "token":
        acc.add_text(event["text"])
        await _maybe_checkpoint(ctx, acc)
        return {"type": "token", "text": event["text"]}

    if t == "meta":
        acc.add_meta(event["field"], event["value"])
        cfg = TRACKED_FIELDS.get(event["field"])
        if cfg and cfg["merge"] == "append":
            await _maybe_checkpoint(ctx, acc)
        if cfg and cfg.get("stream_to_sse"):
            return {"type": "meta", "field": event["field"], "text": event["value"]}
        return None

    if t == "tool_calls":
        acc.begin_tool_iteration(event["calls"])
        await _checkpoint_variant(ctx, acc)
        return {
            "type": "tool_calls",
            "calls": [
                {"id": c.id, "name": c.name, "arguments": c.arguments}
                for c in event["calls"]
            ],
        }

    if t == "tool_result":
        acc.update_tool_result(
            event["call_id"], event["result"],
            event["is_error"], event.get("image_url"),
        )
        return {
            "type": "tool_result",
            "call_id": event["call_id"],
            "name": event["name"],
            "result": event["result"],
            "is_error": event["is_error"],
            "image_url": event.get("image_url") or None,
        }

    if t == "plugin":
        return event

    if t == "retry":
        return event

    if t == "debug":
        return event

    if t == "superseded":
        await _discard_on_supersede(ctx, acc)
        return None

    if t == "usage":
        await save_usage(
            ctx.body.chat_id, ctx.prompt.asst_msg_id, acc.variant_id,
            ctx.prov_dict.get("id"), ctx.prov_dict.get("type"),
            ctx.prov_dict.get("model", ""),
            event["usage"],
            tool_iteration=len(acc.tool_groups), db=ctx.db,
        )
        return None

    if t == "done":
        await _finalize_gen(ctx, acc, success=True)
        out = {
            "type": "done",
            "message_id": ctx.prompt.asst_msg_id,
            "variant_index": ctx.prompt.next_variant_index,
        }
        reason = _finish_reason(event.get("finish_reason"))
        if reason:
            out["finish_reason"] = reason
        return out

    if t == "error":
        await _finalize_gen(ctx, acc)
        return {"type": "error", "error": event["error"]}

    return None


async def _apply_deferred_plugins(ctx: _GenCtx, acc: _GenAccumulator) -> list[dict]:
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
            final_segments = acc.build_segments()
            patched, err = apply_patches(final_segments, state.deferred_patches)
            if err:
                logger.warning("Deferred patch failed for message_id=%s: %s", asst_msg_id, err)
                events.append(error_event(err))
            else:
                new_variant = await create_swipe(
                    ctx.db, chat_id, asst_msg_id,
                    segments=patched, activate=state.deferred_patch_activate,
                )
                if state.deferred_patch_activate:
                    active_variant_id = new_variant["variant_id"]
        except Exception as e:
            logger.exception("Deferred patch failed for message_id=%s", asst_msg_id)
            events.append(error_event(_error_reason(e)))

    for action, output in state.deferred_swipes:
        try:
            content = action.content if action.content is not None else (output or "")
            new_variant = await create_swipe(
                ctx.db, chat_id, asst_msg_id,
                content=content,
                reasoning=action.reasoning,
                segments=action.segments,
                activate=action.activate,
            )
            if action.activate:
                active_variant_id = new_variant["variant_id"]
        except Exception as e:
            logger.exception("Deferred swipe failed for message_id=%s", asst_msg_id)
            events.append(error_event(_error_reason(e)))

    if state.deferred_files:
        try:
            await attach_files(
                ctx.db, chat_id, asst_msg_id, active_variant_id, state.deferred_files,
            )
        except Exception as e:
            logger.exception("Deferred file attach failed for message_id=%s", asst_msg_id)
            events.append(error_event(_error_reason(e)))

    await ctx.db.commit()
    return events


async def _generation_end_plugins(ctx: _GenCtx) -> AsyncIterator[dict]:
    """Await generation_end triggers and yield one SSE event per plugin.

    Runs before ``done`` so the rewrite is the active variant by the time the
    client reloads it, and surfaces success/error as toasts.
    """
    if not ctx.prompt.asst_msg_id or ctx.db is None:
        return
    transcript = [
        {"role": m.get("role"), "content": m.get("content")} for m in ctx.messages
    ]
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
            "error": _error_reason(e),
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


async def _start_stream_plugins(
    ctx: _GenCtx, acc: _GenAccumulator, variant_id: str,
) -> StreamPluginSession | None:
    if ctx.db is None or not ctx.prompt.asst_msg_id:
        return None
    target = await _build_llm_target(
        ctx.db, ctx.body.chat_id, ctx.prompt.asst_msg_id, variant_id, acc,
        ctx.prov_dict.get("model", ""),
    )
    transcript = [
        {"role": m.get("role"), "content": m.get("content")} for m in ctx.messages
    ]
    return await start_stream_session(
        ctx.db, chat_id=ctx.body.chat_id, target=target, transcript=transcript,
    )


async def _stream_generate(ctx: _GenCtx) -> AsyncIterator[str]:
    """Async generator that yields SSE-encoded lines for a streaming response."""
    variant_id = await ctx.resolve_variant_id()
    acc = _GenAccumulator(variant_id=variant_id)
    stream_session: StreamPluginSession | None = None

    active = _register_generation(
        ctx.prompt.asst_msg_id, ctx.body.chat_id,
        ctx.stop_event or asyncio.Event(), ctx.prov_dict.get("id"),
    )
    ctx.active_gen = active

    try:
        await ctx.snapshot_prior_variant()
        yield f"data: {json.dumps({'type': 'start', 'message_id': ctx.prompt.asst_msg_id, 'user_message_id': None if ctx.body.regenerate else ctx.prompt.user_msg_id})}\n\n"
        stream_session = await _start_stream_plugins(ctx, acc, variant_id)
        if stream_session is not None:
            for plugin_event in stream_session.drain_now():
                yield f"data: {json.dumps(plugin_event)}\n\n"
        async for event in _run_generation_with_prefill(ctx, variant_id, acc):
            if stream_session is not None and event["type"] == "token":
                stream_session.feed_token(event["text"])
            payload = await _handle_event(acc, event, ctx)
            if event["type"] == "done":
                if stream_session is not None:
                    reason = event.get("finish_reason") or (payload or {}).get("finish_reason")
                    await stream_session.finish(
                        message_id=ctx.prompt.asst_msg_id,
                        variant_id=acc.variant_id,
                        finish_reason=reason,
                    )
                    for plugin_event in stream_session.drain_now():
                        yield f"data: {json.dumps(plugin_event)}\n\n"
                for deferred_event in await _apply_deferred_plugins(ctx, acc):
                    yield f"data: {json.dumps(deferred_event)}\n\n"
                # Wait for generation_end rewrites so the reply finalizes as the
                # rewritten swipe, and emit their result for client toasts.
                async for ext_event in _generation_end_plugins(ctx):
                    yield f"data: {json.dumps(ext_event)}\n\n"
                if payload is not None:
                    yield f"data: {json.dumps(payload)}\n\n"
                return
            if event["type"] == "superseded":
                if stream_session is not None:
                    await stream_session.close()
                return
            if payload is not None:
                yield f"data: {json.dumps(payload)}\n\n"
            if stream_session is not None:
                for plugin_event in stream_session.drain_now():
                    yield f"data: {json.dumps(plugin_event)}\n\n"
            if event["type"] == "error":
                if stream_session is not None:
                    await stream_session.close()
                return
    except _SaveFailedError as e:
        yield f"data: {json.dumps({'type': 'error', 'error': f'Generation succeeded but save failed: {_error_reason(e)}'})}\n\n"
    except GeneratorExit:
        await _finalize_detached(ctx, acc)
    except asyncio.CancelledError:
        await _finalize_detached(ctx, acc)
        raise
    finally:
        if stream_session is not None:
            with anyio.CancelScope(shield=True):
                await stream_session.close()
        _unregister_generation(ctx.prompt.asst_msg_id, active)



async def _non_stream_generate(ctx: _GenCtx) -> AsyncIterator[str]:
    """Buffered generation over an SSE transport.

    The provider response is accumulated server-side exactly as before — nothing
    partial is ever rendered, which matters for providers whose safety filtering
    differs between streaming and buffered calls (e.g. Google). The transport is
    still SSE so live retry feedback reaches the client; the finished text is
    replayed as a single token just before ``done``.
    """
    variant_id = await ctx.resolve_variant_id()
    acc = _GenAccumulator(variant_id=variant_id)

    active = _register_generation(
        ctx.prompt.asst_msg_id, ctx.body.chat_id,
        ctx.stop_event or asyncio.Event(), ctx.prov_dict.get("id"),
    )
    ctx.active_gen = active

    try:
        await ctx.snapshot_prior_variant()
        yield f"data: {json.dumps({'type': 'start', 'message_id': ctx.prompt.asst_msg_id, 'user_message_id': None if ctx.body.regenerate else ctx.prompt.user_msg_id})}\n\n"
        async for event in _run_generation_with_prefill(ctx, variant_id, acc):
            payload = await _handle_event(acc, event, ctx)
            if event["type"] == "plugin":
                if payload is not None:
                    yield f"data: {json.dumps(payload)}\n\n"
                continue
            if event["type"] == "retry":
                if payload is not None:
                    yield f"data: {json.dumps(payload)}\n\n"
                continue
            if event["type"] == "superseded":
                # Replaced by a newer request; close silently (accumulator was
                # finalized as a discard by _handle_event).
                return
            if event["type"] == "error":
                if payload is not None:
                    yield f"data: {json.dumps(payload)}\n\n"
                return
            if event["type"] == "done":
                for deferred_event in await _apply_deferred_plugins(ctx, acc):
                    yield f"data: {json.dumps(deferred_event)}\n\n"
                if ctx.db is not None and ctx.prompt.asst_msg_id:
                    empty_acc = _GenAccumulator(variant_id=variant_id)
                    target = await _build_llm_target(
                        ctx.db, ctx.body.chat_id, ctx.prompt.asst_msg_id,
                        variant_id, empty_acc, ctx.prov_dict.get("model", ""),
                    )
                    transcript = [
                        {"role": m.get("role"), "content": m.get("content")}
                        for m in ctx.messages
                    ]
                    session = await start_stream_session(
                        ctx.db, chat_id=ctx.body.chat_id,
                        target=target, transcript=transcript,
                    )
                    if session is not None:
                        try:
                            session.feed_token(acc.full_text())
                            reason = event.get("finish_reason") or (payload or {}).get("finish_reason")
                            await session.finish(
                                message_id=ctx.prompt.asst_msg_id,
                                variant_id=acc.variant_id,
                                finish_reason=reason,
                            )
                            for plugin_event in session.drain_now():
                                yield f"data: {json.dumps(plugin_event)}\n\n"
                        finally:
                            with anyio.CancelScope(shield=True):
                                await session.close()
                # generation_end stays fire-and-forget in buffered mode.
                if ctx.prompt.asst_msg_id and ctx.db is not None:
                    await schedule_trigger(ctx.db, ctx.body.chat_id, "generation_end", ctx.prompt.asst_msg_id)
                text = acc.full_text()
                if text:
                    yield f"data: {json.dumps({'type': 'token', 'text': text})}\n\n"
                if payload is not None:
                    yield f"data: {json.dumps(payload)}\n\n"
                return
    except _SaveFailedError as e:
        yield f"data: {json.dumps({'type': 'error', 'error': f'Generation succeeded but save failed: {_error_reason(e)}'})}\n\n"
    except GeneratorExit:
        await _finalize_detached(ctx, acc)
    except asyncio.CancelledError:
        await _finalize_detached(ctx, acc)
        raise
    finally:
        _unregister_generation(ctx.prompt.asst_msg_id, active)


@router.post("/stream")
async def stream(body: StreamRequest, db: aiosqlite.Connection = Depends(get_db)):
    """Generate a streaming completion from the selected provider.

    Loads the provider config, resolves secrets, builds the prompt context,
    streams tokens via SSE, and persists the result as a message variant.
    Supports an iterative tool-calling loop when tools_enabled=True.
    """
    provider, prov_dict = await _load_provider(db, body.provider_id)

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

    # Generation-scoped event; registration is handled by _stream_generate / _non_stream_generate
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
            "SELECT name FROM plugin_states WHERE chat_id = ? AND enabled = 1", (body.chat_id,)
        ) as cur:
            enabled_plugins = {row["name"] for row in await cur.fetchall()}
        async with db.execute(
            "SELECT max_tool_iterations FROM chats WHERE id = ?", (body.chat_id,)
        ) as cur:
            chat_row = await cur.fetchone()
        if chat_row and chat_row["max_tool_iterations"] is not None:
            max_tool_iterations = clamp_tool_iterations(chat_row["max_tool_iterations"])
        cur_plugins = active_plugins(
            get_all_plugins(), tool_read_only,
            disable_multimodal=disable_multimodal,
            enabled_names=enabled_plugins,
        )
        tools_payload = to_provider_tools(cur_plugins)
        tools_by_name = {p.name: p for p in cur_plugins}
        if tools_payload:
            gen_kwargs["tools"] = tools_payload
            gen_kwargs["tool_choice"] = "auto"

    # Debug log
    if logger.isEnabledFor(logging.DEBUG):
        _log_outbound_payload(messages, gen_kwargs, prov_dict)

    gctx = _GenCtx(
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
    generator = _stream_generate(gctx) if use_stream else _non_stream_generate(gctx)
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
    record = _active_generations.get(message_id)
    if not record:
        logger.warning("Stop requested for unknown message_id=%s", message_id)
        raise HTTPException(404, "No active generation found")
    record.stop_event.set()
    logger.info("Graceful stop requested for message_id=%s", message_id)
    return {"ok": True}


_token_encoding: tiktoken.Encoding | None = None


def _token_encoding_get() -> tiktoken.Encoding:
    global _token_encoding
    if _token_encoding is None:
        _token_encoding = tiktoken.get_encoding("o200k_base")
    return _token_encoding


def _itemize_sync(messages: list[dict[str, Any]]) -> dict[str, Any]:
    enc = _token_encoding_get()
    total_tokens = 0
    clean_messages = []

    for msg in messages:
        role = msg["role"]
        content = msg["content"]
        tokens = 0
        clean_parts = []

        if isinstance(content, str):
            tokens = len(enc.encode(content))
            clean_parts.append({"type": "text", "text": content})
        else:
            for part in content:
                if part["type"] == "text":
                    t_count = len(enc.encode(part["text"]))
                    tokens += t_count
                    clean_parts.append({"type": "text", "text": part["text"], "tokens": t_count})
                elif part["type"] == "image_url":
                    dims = _image_dims_from_data_url(part["image_url"]["url"])
                    img_tokens = estimate_image_tokens(*dims) if dims else 250
                    tokens += img_tokens
                    clean_parts.append({"type": "image", "text": "[IMAGE ATTACHMENT]", "tokens": img_tokens})
                elif part["type"] == "input_audio":
                    tokens += AUDIO_TOKEN_ESTIMATE
                    clean_parts.append(
                        {
                            "type": "audio",
                            "text": "[AUDIO ATTACHMENT]",
                            "tokens": AUDIO_TOKEN_ESTIMATE,
                        }
                    )

        if msg.get("reasoning"):
            r_tokens = len(enc.encode(msg["reasoning"]))
            tokens += r_tokens
            clean_parts.append({"type": "reasoning", "text": msg["reasoning"], "tokens": r_tokens})

        if msg.get("internal") and clean_messages:
            clean_messages[-1]["parts"].extend(clean_parts)
            clean_messages[-1]["tokens"] += tokens
        else:
            clean_messages.append({"role": role, "parts": clean_parts, "tokens": tokens})
        total_tokens += tokens

    return {"total_tokens": total_tokens, "messages": clean_messages}


@router.post("/itemize")
async def itemize_prompt(body: ItemizerRequest, db: aiosqlite.Connection = Depends(get_db)):
    ctx = await get_prompt_context(
        db, body.chat_id, body.regenerate, body.user_message, body.attachment_ids, persist=False
    )
    return JSONResponse(await asyncio.to_thread(_itemize_sync, ctx.messages))
