import asyncio
import base64
import html
import json
import logging
import weakref
from dataclasses import dataclass
from io import BytesIO
from typing import Any

import aiosqlite
from fastapi import HTTPException
from PIL import Image

import focus.crud as crud
import focus.db.regex_scripts as regex_db
from focus.core.card_parser import safe_load_card
from focus.core.clock import now_iso
from focus.core.macros import apply_macros, build_base_macros, with_macro_time
from focus.core.media import tool_image_data_url
from focus.core.models import StreamRequest
from focus.core.summary import (
    DEFAULT_SUMMARY_ROLE,
    SUMMARY_MACROS,
    summary_config,
)
from focus.core.tracked_fields import attach_to_message
from focus.db.chats import (
    bind_attachments_to_message,
    create_message,
    create_message_with_variant,
    get_chat_summary_chain,
)
from focus.prompt_chain import (
    assemble_prompt,
    build_content,
    merge_text_parts,
    section_token,
    strip_section_tokens,
)
from focus.providers.quirks import apply_request_quirks


@dataclass
class PromptCtx:
    """Typed result of prompt assembly.  Single carrier through the chain."""
    messages: list[dict]
    asst_msg_id: str | None
    next_variant_index: int
    user_msg_id: str | None

logger = logging.getLogger("focus.routers.stream_utils")

_chat_locks: weakref.WeakValueDictionary[str, asyncio.Lock] = weakref.WeakValueDictionary()
_chat_locks_creation_lock = asyncio.Lock()


async def _make_assistant_slot(db: aiosqlite.Connection, chat_id: str) -> str:
    """Insert a new assistant message row and return its id."""
    asst_id = await create_message(db, chat_id, "assistant")
    await db.commit()
    return asst_id


async def _last_active_role(db: aiosqlite.Connection, chat_id: str) -> str | None:
    """Role of the last message that has an active variant.

    Joined on the active variant so stranded assistant rows (created but never
    saved) cannot masquerade as the last turn.
    """
    async with db.execute(
        "SELECT m.role FROM messages m"
        " JOIN message_variants mv ON mv.message_id = m.id AND mv.variant_index = m.active_index"
        " WHERE m.chat_id = ? ORDER BY m.position DESC LIMIT 1",
        (chat_id,),
    ) as cur:
        row = await cur.fetchone()
    return row["role"] if row else None


def _has_media(msg: dict) -> bool:
    content = msg.get("content")
    if not isinstance(content, list):
        return False
    return any(p.get("type") in ("image_url", "input_audio") for p in content)


def _transcript_text(messages: list[dict], media: list[dict], macros: dict[str, str] | None = None) -> str:
    """Render messages as a ``role: text`` transcript with media markers.

    Media parts are replaced by ``{{media:N}}`` markers and appended to the
    shared *media* list, so a caller building several sections can run the
    combined text through ``build_content`` with one consistent index space —
    the same path every other block uses to interleave images/audio. Tool-role
    and empty turns are dropped: they carry no conversational content and would
    otherwise inject orphaned call ids and internal rows into a different
    chat's context.
    """
    lines: list[str] = []
    for msg in messages:
        if msg.get("internal"):
            continue
        role = msg.get("role")
        if role not in ("user", "assistant"):
            continue
        content = msg.get("content")
        msg_macros = with_macro_time(macros, msg.get("_macro_time")) if macros is not None else None
        if isinstance(content, str):
            text = content.strip()
            if text:
                if msg_macros is not None:
                    text = apply_macros(text, msg_macros)
                lines.append(f"{role}: {text}")
            continue
        if not isinstance(content, list):
            continue
        pieces: list[str] = []
        for part in content:
            ptype = part.get("type")
            if ptype == "text":
                text = (part.get("text") or "").strip()
                if text:
                    if msg_macros is not None:
                        text = apply_macros(text, msg_macros)
                    pieces.append(text)
            elif ptype in ("image_url", "input_audio"):
                media.append(part)
                pieces.append(f"{{{{media:{len(media)}}}}}")
        if pieces:
            lines.append(f"{role}: " + " ".join(pieces))
    return "\n".join(lines)


async def _summary_sections(
    db: aiosqlite.Connection, chat: dict, keep: int, macros: dict[str, str] | None = None
) -> dict[str, list[dict]]:
    """Prebuilt content arrays for the summary macros.

    Each section is resolved to a parts array (text and media already in order)
    so a block that references the macro splices it in without the assembler
    knowing anything about markers. The parent window is resolved live, so it
    reflects any later edit to the parent.
    """
    chain = await get_chat_summary_chain(db, chat["id"])
    chunks = [s["content"].strip() for s in chain if s["content"].strip()]
    summary_text = "\n\n".join(
        f"[Summary {i}]\n{text}" for i, text in enumerate(chunks, start=1)
    )

    window: list[dict] = []
    older: list[dict] = []
    if chat.get("parent_chat_id"):
        cut = chain[-1].get("covered_to_position") if chain else None
        parent_history, _, _ = await _get_history(
            db, chat["parent_chat_id"], False,
            up_to_position=cut if cut is not None and cut >= 0 else None,
        )
        convo = [m for m in parent_history if m.get("role") in ("user", "assistant")]
        if keep > 0:
            window, older = convo[-keep:], convo[:-keep]
        else:
            window, older = [], convo

    # User-pinned turns from the compacted region, verbatim. The parent's live
    # window rides along via {{summary_messages}}, so its pins come from
    # `older` only; each older chunk contributes the pins it covered. Chain
    # order keeps the transcript chronological (oldest first).
    pins: list[dict] = []
    for s in chain:
        if s["chat_id"] == chat.get("parent_chat_id"):
            pins.extend(m for m in older if m.get("_pinned"))
            continue
        cut = s.get("covered_to_position")
        hist, _, _ = await _get_history(
            db, s["chat_id"], False,
            up_to_position=cut if cut is not None and cut >= 0 else None,
        )
        pins.extend(m for m in hist if m.get("_pinned"))

    older_media: list[dict] = []
    media_text = _transcript_text([m for m in older if _has_media(m)], older_media, macros)
    window_media: list[dict] = []
    window_text = _transcript_text(window, window_media, macros)
    pins_media: list[dict] = []
    pins_text = _transcript_text(pins, pins_media, macros)

    async def _parts(text: str, media: list[dict]) -> list[dict]:
        if not text:
            return []
        built = await build_content(strip_section_tokens(text), media)
        if isinstance(built, list):
            return built
        return [{"type": "text", "text": built}]

    return {
        "summary": [{"type": "text", "text": summary_text}] if summary_text else [],
        "summary_pins": await _parts(pins_text, pins_media),
        "summary_media": await _parts(media_text, older_media),
        "summary_messages": await _parts(window_text, window_media),
    }


def _default_summary_message(sections: dict[str, list[dict]], role: str) -> dict | None:
    """The built-in wrapper used when a preset doesn't reference the macros."""

    def wrap(tag: str, sec: list[dict]) -> list[dict]:
        return [
            {"type": "text", "text": f"<{tag}>\n"},
            *sec,
            {"type": "text", "text": f"\n</{tag}>"},
        ]

    parts: list[dict] = []
    for tag, sec in (
        ("summary", sections.get("summary") or []),
        ("pinned_messages", sections.get("summary_pins") or []),
        ("media_messages", sections.get("summary_media") or []),
        ("last_messages", sections.get("summary_messages") or []),
    ):
        if not sec:
            continue
        if parts:
            parts.append({"type": "text", "text": "\n\n"})
        parts.extend(wrap(tag, sec))

    merged = merge_text_parts(parts)
    if not merged:
        return None
    if len(merged) == 1 and merged[0].get("type") == "text":
        return {"role": role, "content": merged[0]["text"]}
    return {"role": role, "content": merged}


async def _get_history(
    db: aiosqlite.Connection,
    chat_id: str,
    regenerate: bool,
    up_to_position: int | None = None,
):
    """Load message history and message attachments for a chat.

    Also loads tool_calls and attaches them to assistant messages that
    triggered them, inserting synthetic tool-role messages afterwards. When
    *up_to_position* is given, only messages at or before that position are
    included (used to snapshot a fork point).
    """
    msg_attachments: dict[str, list[dict]] = {}
    async with db.execute(
        "SELECT * FROM message_attachments WHERE chat_id = ? AND variant_id IS NOT NULL ORDER BY created_at",
        (chat_id,),
    ) as cur:
        for r in await cur.fetchall():
            msg_attachments.setdefault(r["variant_id"], []).append(dict(r))

    # Load all tool_calls for this chat, grouped by variant_id
    tool_calls_by_variant: dict[str, list[dict]] = {}
    async with db.execute(
        "SELECT * FROM tool_calls WHERE chat_id = ? AND variant_id IS NOT NULL ORDER BY created_at",
        (chat_id,),
    ) as cur:
        for tc in await cur.fetchall():
            tool_calls_by_variant.setdefault(tc["variant_id"], []).append(dict(tc))

    if regenerate:
        all_rows = await crud.fetch_active_variants(db, chat_id)
        if up_to_position is not None:
            all_rows = [r for r in all_rows if r["position"] <= up_to_position]

        last_asst_id = None
        last_asst_variant_count = 0
        for r in reversed(all_rows):
            if r["role"] == "assistant" and r["position"] > 0:
                last_asst_id = r["id"]
                last_asst_variant_count = r["variant_count"]
                break

        history = []
        for r in all_rows:
            if r["id"] != last_asst_id:
                await _append_history_with_tool_calls(
                    history, r, msg_attachments, tool_calls_by_variant,
                )
        return history, last_asst_id, last_asst_variant_count
    else:
        history_rows = await crud.fetch_active_variants(db, chat_id)
        if up_to_position is not None:
            history_rows = [r for r in history_rows if r["position"] <= up_to_position]
        history = []
        for r in history_rows:
            await _append_history_with_tool_calls(
                history, r, msg_attachments, tool_calls_by_variant,
            )
        return history, None, 0


async def _append_history_with_tool_calls(
    history: list,
    row: dict,
    msg_attachments: dict,
    tool_calls_by_variant: dict,
):
    """Append a history entry for *row*, potentially followed by synthetic
    tool-role messages if the original assistant message had tool_calls."""
    content_text = row["content"].strip()
    macro_time = row.get("created_at")

    # Attach tool_calls if this assistant message had them (keyed by variant_id)
    tcs = tool_calls_by_variant.get(row["variant_id"], [])

    # Parse variant_meta once
    variant_meta: dict[str, Any] = {}
    if row.get("variant_meta"):
        try:
            variant_meta = json.loads(row["variant_meta"])
        except (TypeError, ValueError):
            pass

    # Split path: when segments carry per-iteration tool boundaries, rebuild
    # the exact generation order (assistant text -> tool_calls -> tool results
    # -> extra user messages -> assistant reaction) instead of merging all
    # iterations into one assistant entry.
    if tcs and row["role"] == "assistant":
        segments = None
        if row.get("segments_json"):
            try:
                segments = json.loads(row["segments_json"])
            except (TypeError, ValueError):
                segments = None
        if segments and any(
            s.get("type") == "tool_boundary" and s.get("tool_calls") for s in segments
        ):
            await _append_segmented_tool_history(
                history, segments, tcs, variant_meta=variant_meta, model_name=row.get("model_name"),
                pinned=bool(row.get("pinned")), macro_time=macro_time,
            )
            return

    content = await build_content(content_text, msg_attachments.get(row["variant_id"], []))

    entry: dict = {
        "role": row["role"],
        "content": content,
    }
    if macro_time:
        entry["_macro_time"] = macro_time
    if row["role"] == "assistant":
        attach_to_message(entry, variant_meta)
        entry["_src_model"] = row.get("model_name")
    if row.get("pinned"):
        entry["_pinned"] = True

    if tcs and row["role"] == "assistant":
        entry["tool_calls"] = [
            _tool_calls_payload(tc, tc.get("provider_call_id") or tc["id"]) for tc in tcs
        ]

    history.append(entry)

    # Insert synthetic tool-role messages after the assistant message,
    # interleaved with any extra_message user messages (e.g. images)
    for tc in tcs:
        await _append_tool_messages(history, tc, tc.get("provider_call_id") or tc["id"], macro_time)


def _tool_calls_payload(tc: dict, call_id: str) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": tc["tool_name"],
            "arguments": tc["arguments"],
        },
    }


async def _append_tool_messages(history: list, tc: dict, call_id: str, macro_time: str | None = None) -> None:
    """Append a synthetic tool-role message for *tc*, followed by its
    extra_message user message (e.g. a tool-returned image) if present.

    *call_id* is the id the provider issued, which is the one both this
    message and the assistant ``tool_calls`` entry must repeat.
    """
    tool_time = tc.get("created_at") or macro_time
    tool_entry = {
        "role": "tool",
        "tool_call_id": call_id,
        "content": tc["result"] or "",
    }
    if tool_time:
        tool_entry["_macro_time"] = tool_time
    history.append(tool_entry)
    if tc.get("result_image_path"):
        data_url = await tool_image_data_url(tc["result_image_path"])
        if data_url:
            name = tc.get("tool_name", "tool")
            user_entry = {
                "role": "user",
                "content": [
                    {"type": "text", "text": f"<{name}>"},
                    {"type": "image_url", "image_url": {"url": data_url}},
                    {"type": "text", "text": f"</{name}>"},
                ],
                "internal": True,
            }
            if tool_time:
                user_entry["_macro_time"] = tool_time
            history.append(user_entry)
    elif tc.get("extra_message_json"):
        extra = json.loads(tc["extra_message_json"])
        if tool_time:
            extra.setdefault("_macro_time", tool_time)
        history.append(extra)


async def _append_segmented_tool_history(
    history: list, segments: list, tcs: list, variant_meta: dict | None = None, model_name: str | None = None,
    pinned: bool = False, macro_time: str | None = None,
) -> None:
    """Rebuild per-iteration history from stored segments.

    Each ``tool_boundary`` segment with ``tool_calls`` closes an assistant
    chunk; the final chunk (the post-tool reaction) becomes a plain assistant
    entry. Reasoning segments store escaped HTML — unescaped here, which is
    the exact inverse of ``_escape_html`` in message_render.py.

    Segment calls carry the *provider* call id, which is what the live tool
    loop put on the wire; ``tool_calls`` rows only hold a local uuid. Rows are
    matched to boundaries by consumption order (boundaries are in generation
    order, rows are loaded ``ORDER BY created_at``), validated by tool name.

    When *variant_meta* is provided, the fields that segments cannot carry
    (reasoning signatures) are attached to the first assistant entry, the one
    carrying the initial tool calls, so each turn keeps its own signature and
    preserve_thinking filtering doesn't strip it. Reasoning text is not taken
    from *variant_meta*: it is merged across iterations there, while each
    chunk's own reasoning is in its segment.
    """
    ordered = list(tcs)  # already ORDER BY created_at from _get_history
    pos = 0
    text_parts: list[str] = []
    reasoning_parts: list[str] = []
    meta_attached = False

    async def flush(group: list[tuple[dict, str]] | None) -> None:
        nonlocal meta_attached
        text = "".join(text_parts).strip()
        reasoning = "".join(reasoning_parts).strip()
        if not text and not reasoning and not group:
            return
        entry: dict = {"role": "assistant", "content": text}
        if macro_time:
            entry["_macro_time"] = macro_time
        if reasoning:
            entry["reasoning"] = reasoning
        if pinned:
            entry["_pinned"] = True
        if variant_meta and not meta_attached:
            attach_to_message(entry, {k: v for k, v in variant_meta.items() if k != "reasoning"})
            entry["_src_model"] = model_name
            meta_attached = True
        if group:
            entry["tool_calls"] = [_tool_calls_payload(tc, call_id) for tc, call_id in group]
        history.append(entry)
        for tc, call_id in group or []:
            await _append_tool_messages(history, tc, call_id, macro_time)
        text_parts.clear()
        reasoning_parts.clear()

    for seg in segments:
        seg_type = seg.get("type")
        if seg_type == "text":
            text_parts.append(seg.get("content", ""))
        elif seg_type == "reasoning":
            reasoning_parts.append(html.unescape(seg.get("html", "")))
        elif seg_type == "tool_boundary" and seg.get("tool_calls"):
            calls = seg["tool_calls"]
            rows = ordered[pos:pos + len(calls)]
            pos += len(rows)
            group = []
            for call, tc in zip(calls, rows):
                seg_name = (call.get("function") or {}).get("name")
                if seg_name and seg_name != tc["tool_name"]:
                    logger.warning(
                        "tool_calls/segment mismatch: segment %s vs row %s — order drift?",
                        seg_name, tc["tool_name"],
                    )
                group.append((tc, call.get("id") or tc.get("provider_call_id") or tc["id"]))
            await flush(group)
    await flush(None)


async def get_prompt_context(
    db: aiosqlite.Connection,
    chat_id: str,
    regenerate: bool,
    user_message: str,
    attachment_ids: list[str],
    persist: bool = False,
    up_to_position: int | None = None,
    summary_pass: bool = False,
) -> PromptCtx:
    """Load chat state and assemble the full prompt context for generation.

    Validates the chat, loads character/persona/preset data, builds macros,
    fetches message history, persists the user message (when persist=True),
    loads block images for all relevant blocks, and assembles the final
    message list via assemble_prompt().

    Returns a PromptCtx with assembled messages and history metadata.
    """
    logger.debug(
        "get_prompt_context: chat_id=%s regenerate=%s user_message=%r attachment_ids=%s persist=%s",
        chat_id, regenerate, user_message, attachment_ids, persist,
    )
    async with db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
        chat = await cur.fetchone()
    if not chat:
        raise HTTPException(404, "Chat not found")
    chat = dict(chat)

    char_data: dict = {
        "name": "Assistant",
        "description": "",
        "personality": "",
        "scenario": "",
        "mes_example": "",
        "first_mes": "",
    }
    char_own_blocks: list[dict] = []

    if chat["character_id"]:
        char_data["id"] = chat["character_id"]
        async with db.execute("SELECT card_json FROM characters WHERE id = ?", (chat["character_id"],)) as cur:
            char_row = await cur.fetchone()
        if char_row:
            card_json = safe_load_card(char_row) or {}
            char_data.update(card_json)

        async with db.execute(
            "SELECT * FROM char_blocks WHERE character_id = ? ORDER BY position, rowid",
            (chat["character_id"],),
        ) as cur:
            char_own_blocks = [dict(r) for r in await cur.fetchall()]

    persona: dict | None = None
    if chat["persona_id"]:
        async with db.execute("SELECT * FROM personas WHERE id = ?", (chat["persona_id"],)) as cur:
            row = await cur.fetchone()
            if row:
                persona = dict(row)
    if not persona:
        async with db.execute(
            "SELECT * FROM personas WHERE is_deleted = 0 ORDER BY created_at LIMIT 1"
        ) as cur:
            row = await cur.fetchone()
            if row:
                persona = dict(row)

    model_name = ""
    active_provider = await crud.get_active_provider(db)
    if active_provider.get("provider_id"):
        async with db.execute(
            "SELECT model FROM providers WHERE id = ?",
            (active_provider["provider_id"],),
        ) as cur:
            row = await cur.fetchone()
            if row and row["model"]:
                model_name = row["model"]

    macros = build_base_macros(char_data, persona, model_name, at=chat.get("created_at"))
    macros["_chat_id"] = chat_id

    preset_blocks, preset_settings = await crud.get_preset_blocks_and_settings(
        db, chat["preset_id"]
    )

    history, asst_msg_id, next_variant_index = await _get_history(
        db, chat_id, regenerate, up_to_position=up_to_position,
    )
    logger.debug(
        "get_prompt_context: history loaded: %d messages, asst_msg_id=%s, next_variant_index=%d",
        len(history), asst_msg_id, next_variant_index,
    )

    # If regenerate was requested but there's no non-greeting assistant to
    # target (e.g. after a failed first message was rolled back), create a
    # fresh slot so the response has a home without corrupting the greeting.
    if regenerate and asst_msg_id is None and persist:
        asst_msg_id = await _make_assistant_slot(db, chat_id)
        next_variant_index = 0

    # An empty send means "reply to the pending user turn". With an assistant
    # turn last there is nothing to reply to, so refuse instead of stacking a
    # second assistant message.
    if persist and not regenerate and not (user_message.strip() or attachment_ids):
        if await _last_active_role(db, chat_id) != "user":
            raise HTTPException(400, "Nothing to reply to")

    user_msg_id = None
    if not regenerate:
        if persist:
            async with _chat_locks_creation_lock:
                lock = _chat_locks.get(chat_id)
                if lock is None:
                    lock = asyncio.Lock()
                    _chat_locks[chat_id] = lock
            async with lock:
                async with db.execute("SELECT MAX(position) FROM messages WHERE chat_id = ?", (chat_id,)) as cur:
                    pos_row = await cur.fetchone()
                next_pos = (pos_row[0] if pos_row[0] is not None else -1) + 1

                # Only create a user message if there's actual text or attachments
                if user_message.strip() or attachment_ids:
                    user_msg_id, user_variant_id = await create_message_with_variant(
                        db, chat_id, "user", user_message, position=next_pos,
                    )

                    logger.debug(
                        "get_prompt_context: created user msg id=%s variant_id=%s next_pos=%d",
                        user_msg_id, user_variant_id, next_pos,
                    )

                    # Bind any attached files to the newly created user message
                    if attachment_ids:
                        await bind_attachments_to_message(db, chat_id, user_msg_id, user_variant_id, attachment_ids)

                        placeholders = ",".join("?" * len(attachment_ids))
                        async with db.execute(
                            f"SELECT * FROM message_attachments WHERE id IN ({placeholders})"
                            " AND chat_id = ? AND message_id = ? AND variant_id = ? ORDER BY created_at",
                            [*attachment_ids, chat_id, user_msg_id, user_variant_id],
                        ) as cur:
                            new_attachments = [dict(r) for r in await cur.fetchall()]
                        logger.debug(
                            "get_prompt_context: bound %d attachments to user msg, fetched %d attachment rows",
                            len(attachment_ids), len(new_attachments),
                        )
                    else:
                        new_attachments = []

                    history.append({
                        "role": "user",
                        "content": await build_content(user_message, new_attachments),
                        "_macro_time": now_iso(),
                    })
                    logger.debug(
                        "get_prompt_context: appended user msg to history, history now has %d messages",
                        len(history),
                    )
                    next_pos += 1

                    # Create assistant message slot
                asst_msg_id = await _make_assistant_slot(db, chat_id)
                logger.debug(
                    "get_prompt_context: created assistant slot id=%s",
                    asst_msg_id,
                )
                next_variant_index = 0
        else:
            # Read-only path (itemizer): just append to history in memory
            if user_message.strip() or attachment_ids:
                new_attachments = []
                if attachment_ids:
                    placeholders = ",".join("?" * len(attachment_ids))
                    async with db.execute(
                        f"SELECT * FROM message_attachments WHERE id IN ({placeholders})"
                        " AND chat_id = ? AND message_id IS NULL AND variant_id IS NULL ORDER BY created_at",
                        [*attachment_ids, chat_id],
                    ) as cur:
                        new_attachments = [dict(r) for r in await cur.fetchall()]
                history.append({
                    "role": "user",
                    "content": await build_content(user_message, new_attachments),
                    "_macro_time": now_iso(),
                })

    all_block_ids = [b["id"] for b in preset_blocks] + [b["id"] for b in char_own_blocks]
    if chat["character_id"]:
        all_block_ids.append(chat["character_id"])
    if chat["persona_id"]:
        all_block_ids.append(chat["persona_id"])

    block_images: dict[str, list[dict]] = {}
    if all_block_ids:
        placeholders = ",".join("?" * len(all_block_ids))
        async with db.execute(
            f"SELECT * FROM block_images WHERE block_id IN ({placeholders}) ORDER BY position",
            all_block_ids,
        ) as cur:
            for row in await cur.fetchall():
                r = dict(row)
                block_images.setdefault(r["block_id"], []).append(r)

    if history and history[0].get("role") == "assistant":
        history[0]["_greeting"] = True

    # Forked chats carry their predecessor's context: the accumulated summary
    # chunks plus the parent's recent messages. A Summary sentinel block owns
    # the position and the template; presets without one get the built-in
    # default injected before chat history.
    cfg = summary_config(preset_blocks, preset_settings)
    sections: dict[str, list[dict]] = {}
    if cfg["active"] and chat.get("summary_id"):
        sections = await _summary_sections(db, chat, cfg["keep"], macros)

    for name in SUMMARY_MACROS:
        macros[name] = section_token(name)

    summary_fallback = None
    if any(sections.values()):
        has_summary_block = any(b.get("block_type") == "summary" for b in preset_blocks)
        if not has_summary_block:
            summary_fallback = _default_summary_message(sections, DEFAULT_SUMMARY_ROLE)

    messages = await assemble_prompt(
        preset_blocks, history, char_data, char_own_blocks, macros, block_images,
        summary_sections=sections,
        summary_fallback=summary_fallback,
        include_post_history=not summary_pass,
        regex_scripts=await regex_db.resolve_for_chat(db, chat_id),
    )

    for i, m in enumerate(messages):
        content = m.get("content")
        has_img = isinstance(content, list) and any(p.get("type") == "image_url" for p in content)
        has_audio = isinstance(content, list) and any(p.get("type") == "input_audio" for p in content)
        if has_img or has_audio:
            logger.debug(
                "get_prompt_context: assembled msg[%d] role=%s %s (len=%s)",
                i, m["role"], "has_image" if has_img else "has_audio",
                len(content) if isinstance(content, list) else len(str(content)),
            )

    logger.debug(
        "get_prompt_context: returning asst_msg_id=%s user_msg_id=%s next_variant_index=%d total_messages=%d",
        asst_msg_id, user_msg_id, next_variant_index, len(messages),
    )

    return PromptCtx(
        messages=messages,
        asst_msg_id=asst_msg_id,
        next_variant_index=next_variant_index,
        user_msg_id=user_msg_id,
    )



async def prepare_generation_messages(
    prov_dict: dict,
    body: StreamRequest,
    messages: list[dict],
    provider,
    chat_id: str,
) -> tuple[list[dict], dict]:
    """Apply request quirks (modality filtering, caching, field stripping,
    prefill, sampler processing, sticky routing). Thin delegator to the
    provider-aware pipeline in ``focus.providers.quirks``."""
    return await apply_request_quirks(
        prov_dict, body, messages, provider, chat_id,
    )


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


AUDIO_TOKEN_ESTIMATE = 100


def _image_dims_from_data_url(url: str) -> tuple[int, int] | None:
    """Extract (width, height) from a data: URL using Pillow."""
    try:
        _, encoded = url.split(",", 1)
        data = base64.b64decode(encoded)
        with Image.open(BytesIO(data)) as img:
            return img.width, img.height
    except Exception:
        return None


def estimate_image_tokens(width: int, height: int) -> int:
    """Area-based image token estimate with downscaling for very large images.

    If the longest edge exceeds 2000px, the image is proportionally scaled
    down so the longest edge fits within 2000px first.  This mirrors what
    providers do — they don't process images at full resolution.

    tokens = clamp(scaled_area / 900, 250, 1600)
    """
    longest = max(width, height)
    if longest > 2000:
        scale = 2000 / longest
        width = int(width * scale)
        height = int(height * scale)

    raw = width * height // 900
    return max(250, min(raw, 1600))
