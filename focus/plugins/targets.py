from __future__ import annotations

import logging

import aiosqlite
from fastapi import HTTPException

import focus.crud as crud
from focus.core.macros import apply_macros, build_base_macros, with_macro_time
from focus.core.message_render import render_message_segments

logger = logging.getLogger("focus.plugins.targets")


async def resolve_target_content(
    db: aiosqlite.Connection,
    chat: dict | None,
    raw_content: str,
    *,
    model_name: str = "",
    created_at: str | None = None,
) -> str:
    if not chat:
        return raw_content
    try:
        char = await crud.get_character(db, chat.get("character_id"))
        persona = await crud.get_persona(db, chat.get("persona_id"))
        macros = build_base_macros(
            (char or {}).get("card") or {},
            persona,
            model_name,
            at=chat.get("created_at"),
        )
        macros["_chat_id"] = chat.get("id")
        return apply_macros(raw_content, with_macro_time(macros, created_at))
    except Exception:
        logger.exception("Failed to resolve macros for plugin target chat_id=%s", chat.get("id"))
        return raw_content


def make_target(
    *,
    message_id: str,
    variant_id: str | None,
    role: str,
    position: int,
    content: str,
    raw_content: str,
    segments: list[dict],
    reasoning: str | None,
    attachments: list[dict],
    tool_calls: list[dict],
    model_name: str | None,
    created_at: str | None,
) -> dict:
    return {
        "message_id": message_id,
        "variant_id": variant_id,
        "role": role,
        "position": position,
        "content": content,
        "raw_content": raw_content,
        "segments": segments,
        "reasoning": reasoning,
        "attachments": attachments,
        "tool_calls": tool_calls,
        "model_name": model_name,
        "created_at": created_at,
    }


async def target_from_db(
    db: aiosqlite.Connection,
    chat: dict,
    chat_id: str,
    message_id: str | None,
) -> dict:
    if not message_id:
        raise HTTPException(404, "Message not found")
    messages = await crud.get_chat_messages(db, chat_id)
    target = next((m for m in messages if m["id"] == message_id), None)
    if not target:
        raise HTTPException(404, "Message not found")

    raw_content = target.get("content", "")
    content = await resolve_target_content(
        db,
        chat,
        raw_content,
        model_name=target.get("model_name") or "",
        created_at=target.get("created_at"),
    )
    return make_target(
        message_id=target["id"],
        variant_id=target.get("variant_id"),
        role=target["role"],
        position=target["position"],
        content=content,
        raw_content=raw_content,
        segments=target.get("segments") or render_message_segments(
            raw_content, target.get("variant_meta")
        ),
        reasoning=target.get("reasoning"),
        attachments=target.get("attachments", []),
        tool_calls=target.get("tool_calls", []),
        model_name=target.get("model_name"),
        created_at=target.get("created_at"),
    )
