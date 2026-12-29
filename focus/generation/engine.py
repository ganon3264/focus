"""The tool-calling generation loop and event reducer."""

import logging
from collections.abc import AsyncIterator
from contextlib import aclosing
from itertools import count
from typing import Any

import aiosqlite

from focus.core.models import StreamRequest
from focus.core.retry import (
    RetryConfig,
    await_or_stop,
    empty_response_error,
    error_reason,
    format_error,
    plan_retry,
    retry_event,
    sleep_or_stop,
)
from focus.core.tracked_fields import TRACKED_FIELDS, merge_delta
from focus.db.chats import save_usage
from focus.generation.accumulator import GenAccumulator
from focus.generation.context import GenCtx
from focus.generation.persistence import (
    checkpoint_variant,
    discard_on_supersede,
    finalize_gen,
    maybe_checkpoint,
)
from focus.generation.provider import build_llm_target
from focus.generation.registry import ActiveGeneration, stop_terminal_event
from focus.plugins import PluginSpec
from focus.plugins.executor import PluginToolState, apply_tool_round, extract_image_url
from focus.plugins.runner import project_transcript
from focus.plugins.tools import DEFAULT_MAX_TOOL_ITERATIONS

logger = logging.getLogger("focus.generation.engine")

def finish_reason(raw: str | None) -> str | None:
    """One word for the client: providers spell the token limit differently."""
    reason = (raw or "").strip().lower()
    if not reason:
        return None
    if "length" in reason or "max_tokens" in reason:
        return "length"
    return reason


def prefill_reasoning(body: StreamRequest, messages: list[dict]) -> str | None:
    """Return the prefill reasoning text that the provider won't echo back.

    Checks body.continue_reasoning first (explicit continue/regenerate),
    then falls back to the last message if it's an assistant thinking-only
    block (reasoning with empty content).  Returns None if no such text.
    """
    if body.continue_reasoning:
        return body.continue_reasoning
    if messages and messages[-1].get("role") == "assistant" and messages[-1].get("reasoning"):
        return messages[-1]["reasoning"]
    return None


async def run_generation(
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
    active_gen: ActiveGeneration | None = None,
    db: aiosqlite.Connection | None = None,
    max_tool_iterations: int = DEFAULT_MAX_TOOL_ITERATIONS,
    retry_config: RetryConfig | None = None,
    acc: GenAccumulator | None = None,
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
    the caller (``stream_generate`` or ``non_stream_generate``) is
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
            yield stop_terminal_event(active_gen)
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
                            yield stop_terminal_event(active_gen)
                            return
                        try:
                            event, stopped = await await_or_stop(anext(stream), stop_event)
                        except StopAsyncIteration:
                            break
                        if stopped or (stop_event and stop_event.is_set()):
                            yield stop_terminal_event(active_gen)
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
                            yield event  # let handle_event accumulate + forward to SSE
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
                        plan.delay, format_error(e),
                    )
                    yield retry_event(plan, attempt, retry_config, e)
                    if await sleep_or_stop(plan.delay, stop_event):
                        yield stop_terminal_event(active_gen)
                        return
                    waited_total += plan.delay
                    attempt += 1
                    continue
                logger.exception("Completion failed for chat_id=%s", chat_id)
                yield {"type": "error", "error": error_reason(e)}
                return
            if stream_finished:
                break

        if not tool_calls_list:
            if not gen_had_content and not any_tool_calls:
                logger.warning(
                    "Empty response for chat_id=%s (finish_reason=%s)",
                    chat_id, last_finish_reason,
                )
                yield {"type": "error", "error": empty_response_error(last_finish_reason)}
                return
            yield {"type": "done"}
            return

        tool_calls_list = list(tool_calls_list)
        yield {"type": "tool_calls", "calls": tool_calls_list}

        logger.debug("Tool round (%d calls) for chat_id=%s", len(tool_calls_list), chat_id)

        transcript = project_transcript(loop_messages)
        target = None
        if acc is not None and db is not None:
            target = await build_llm_target(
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
            yield {"type": "error", "error": error_reason(e)}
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


async def run_generation_with_prefill(
    ctx: GenCtx, variant_id: str, acc: GenAccumulator
) -> AsyncIterator[dict]:
    """Emit prefill events if provider doesn't echo them, then delegate to ``run_generation``."""
    if not ctx.provider.echoes_prefill:
        pref_r = prefill_reasoning(ctx.body, ctx.messages)
        if pref_r:
            yield {"type": "meta", "field": "reasoning", "value": pref_r}
        if ctx.body.continue_text:
            yield {"type": "token", "text": ctx.body.continue_text}

    async for event in run_generation(
        ctx.provider, ctx.messages, ctx.gen_kwargs, ctx.tools_enabled,
        ctx.tools_by_name, ctx.tool_read_only, ctx.disable_multimodal,
        ctx.body.chat_id, ctx.prompt.asst_msg_id, variant_id,
        active_gen=ctx.active_gen, db=ctx.db,
        max_tool_iterations=ctx.max_tool_iterations,
        retry_config=ctx.retry_config,
        acc=acc, tool_state=ctx.tool_state, model_name=ctx.prov_dict.get("model", ""),
    ):
        yield event


async def handle_event(acc: GenAccumulator, event: dict, ctx: GenCtx) -> dict | None:
    """Reduce one event from ``run_generation``.

    Accumulates into *acc*, checkpoints to DB, returns the SSE payload
    the transport should send (``None`` for internal-only events like usage).
    """
    t = event["type"]

    if t == "token":
        acc.add_text(event["text"])
        await maybe_checkpoint(ctx, acc)
        return {"type": "token", "text": event["text"]}

    if t == "meta":
        acc.add_meta(event["field"], event["value"])
        cfg = TRACKED_FIELDS.get(event["field"])
        if cfg and cfg["merge"] == "append":
            await maybe_checkpoint(ctx, acc)
        if cfg and cfg.get("stream_to_sse"):
            return {"type": "meta", "field": event["field"], "text": event["value"]}
        return None

    if t == "tool_calls":
        acc.begin_tool_iteration(event["calls"])
        await checkpoint_variant(ctx, acc)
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
        await discard_on_supersede(ctx, acc)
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
        await finalize_gen(ctx, acc, success=True)
        out = {
            "type": "done",
            "message_id": ctx.prompt.asst_msg_id,
            "variant_index": ctx.prompt.next_variant_index,
        }
        reason = finish_reason(event.get("finish_reason"))
        if reason:
            out["finish_reason"] = reason
        return out

    if t == "error":
        await finalize_gen(ctx, acc)
        return {"type": "error", "error": event["error"]}

    return None
