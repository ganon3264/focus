import asyncio
from typing import Any

import aiosqlite
import tiktoken
from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse

from focus.core.database import get_db
from focus.core.models import ItemizerRequest
from focus.routers.stream_utils import (
    AUDIO_TOKEN_ESTIMATE,
    _image_dims_from_data_url,
    estimate_image_tokens,
    get_prompt_context,
)

router = APIRouter()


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
