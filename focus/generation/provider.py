"""Provider loading and outbound-payload logging."""

import json
import logging

import aiosqlite
from fastapi import HTTPException

from focus import providers as provider_registry
from focus.db.providers import resolve_active_api_key
from focus.generation.accumulator import GenAccumulator
from focus.plugins.targets import make_target, resolve_target_content

logger = logging.getLogger("focus.generation.provider")


async def load_provider(db: aiosqlite.Connection, provider_id: str) -> tuple:
    """Fetch provider row, resolve secrets, create provider instance.
    Returns (provider, prov_dict)."""
    async with db.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)) as cur:
        prov_row = await cur.fetchone()
    if not prov_row:
        raise HTTPException(404, "Provider not found")
    prov_dict = dict(prov_row)
    prov_dict["api_key"] = await resolve_active_api_key(db, prov_dict)
    provider = provider_registry.create_provider(prov_dict)
    return provider, prov_dict


def log_outbound_payload(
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


async def build_llm_target(
    db: aiosqlite.Connection,
    chat_id: str,
    asst_msg_id: str,
    variant_id: str,
    acc: GenAccumulator | None,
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

    async with db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
        chat_row = await cur.fetchone()
    chat = dict(chat_row) if chat_row else None

    raw_content = acc.full_text() if acc is not None else ""
    content = await resolve_target_content(
        db, chat, raw_content, model_name=model_name, created_at=created_at,
    )
    return make_target(
        message_id=asst_msg_id,
        variant_id=variant_id,
        role="assistant",
        position=position,
        content=content,
        raw_content=raw_content,
        segments=acc.build_segments(snapshot=True) if acc is not None else [],
        reasoning=acc.get_meta("reasoning") if acc is not None else None,
        attachments=[],
        tool_calls=[],
        model_name=model_name,
        created_at=created_at,
    )
