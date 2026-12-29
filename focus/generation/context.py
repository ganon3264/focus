"""Typed carriers for prompt assembly and generation-scoped state."""

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any

import aiosqlite

from focus.core.models import StreamRequest
from focus.core.retry import RetryConfig
from focus.generation.registry import ActiveGeneration
from focus.plugins import PluginSpec
from focus.plugins.executor import PluginToolState
from focus.plugins.tools import DEFAULT_MAX_TOOL_ITERATIONS


@dataclass
class PromptCtx:
    """Typed result of prompt assembly.  Single carrier through the chain."""
    messages: list[dict]
    asst_msg_id: str | None
    next_variant_index: int
    user_msg_id: str | None


@dataclass
class GenCtx:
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
    active_gen: ActiveGeneration | None = None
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
