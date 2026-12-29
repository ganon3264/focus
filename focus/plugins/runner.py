from __future__ import annotations

import asyncio
import json
import logging
import subprocess
from typing import Any

import aiosqlite
from fastapi import HTTPException

import focus.crud as crud
from focus.core.macros import apply_macros, build_base_macros, with_macro_time
from focus.core.message_render import render_message_segments
from focus.db import plugins as plugin_db
from focus.plugins import PluginResult, PluginSpec

logger = logging.getLogger("focus.plugins.runner")


async def collect_secrets(db: aiosqlite.Connection, names: list[str]) -> dict[str, str]:
    if not names:
        return {}
    placeholders = ",".join("?" * len(names))
    async with db.execute(f"SELECT name, value FROM secrets WHERE name IN ({placeholders})", names) as cur:
        rows = await cur.fetchall()
    return {row["name"]: row["value"] for row in rows}


def _run_subprocess(spec: PluginSpec, envelope: dict) -> tuple[str, str, int]:
    command = list(spec.command or [])
    try:
        proc = subprocess.run(
            command,
            input=json.dumps(envelope, ensure_ascii=False),
            capture_output=True,
            text=True,
            timeout=spec.timeout,
            cwd=str(spec.directory) if spec.directory else None,
        )
    except subprocess.TimeoutExpired:
        return "", f"plugin timed out after {spec.timeout}s", 124
    except OSError as e:
        return "", str(e), 127
    return proc.stdout, proc.stderr, proc.returncode


def _result_from_dict(data: dict) -> PluginResult:
    if data.get("error") and "status" not in data:
        data = {"status": "error", "error": data["error"], "logs": data.get("logs", [])}
    try:
        return PluginResult.model_validate(data)
    except Exception as e:
        return PluginResult(status="error", error=f"invalid plugin output: {e}")


def _result_from_stdout(stdout: str) -> PluginResult:
    try:
        data = json.loads(stdout)
    except json.JSONDecodeError:
        return PluginResult(status="done", output=stdout)
    if not isinstance(data, dict):
        return PluginResult(status="error", error="plugin must output a JSON object")
    return _result_from_dict(data)


def _result_from_value(value: Any) -> PluginResult:
    if isinstance(value, PluginResult):
        return value
    if value is None:
        return PluginResult(status="done")
    if isinstance(value, str):
        return PluginResult(status="done", output=value)
    if isinstance(value, dict):
        return _result_from_dict(value)
    return PluginResult(status="done", output=str(value))


async def run_plugin(spec: PluginSpec, envelope: dict) -> PluginResult:
    if spec.handler is not None:
        try:
            value = await asyncio.to_thread(spec.handler, envelope)
        except Exception as e:
            logger.exception("Plugin %s failed", spec.name)
            return PluginResult(status="error", error=str(e) or type(e).__name__)
        return _result_from_value(value)

    stdout, stderr, rc = await asyncio.to_thread(_run_subprocess, spec, envelope)
    if rc != 0:
        return PluginResult(status="error", error=stderr.strip() or f"exit code {rc}")
    return _result_from_stdout(stdout)


async def _build_transcript(db: aiosqlite.Connection, chat_id: str) -> list[dict]:
    from focus.routers.stream_utils import get_prompt_context

    ctx = await get_prompt_context(
        db, chat_id, regenerate=False, user_message="", attachment_ids=[], persist=False,
    )
    return [{"role": m["role"], "content": m["content"]} for m in ctx.messages]


def resolve_config(spec: PluginSpec, stored: dict, overrides: dict | None) -> dict[str, Any]:
    config: dict[str, Any] = {field.name: field.default for field in spec.config}
    config.update(stored)
    if overrides:
        config.update({k: v for k, v in overrides.items() if k in config})
    return config


async def _target_from_db(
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

    char = await crud.get_character(db, chat.get("character_id"))
    persona = await crud.get_persona(db, chat.get("persona_id"))

    char_card = (char or {}).get("card")
    raw_content = target.get("content", "")
    macros = build_base_macros(char_card or {}, persona, at=chat.get("created_at"))
    macros["_chat_id"] = chat_id
    content = apply_macros(raw_content, with_macro_time(macros, target.get("created_at")))

    return {
        "message_id": target["id"],
        "variant_id": target.get("variant_id"),
        "role": target["role"],
        "position": target["position"],
        "content": content,
        "raw_content": raw_content,
        "segments": target.get("segments") or render_message_segments(raw_content, target.get("variant_meta")),
        "reasoning": target.get("reasoning"),
        "attachments": target.get("attachments", []),
        "tool_calls": target.get("tool_calls", []),
        "model_name": target.get("model_name"),
        "created_at": target.get("created_at"),
    }


async def build_envelope(
    db: aiosqlite.Connection,
    spec: PluginSpec,
    *,
    invocation: str,
    chat_id: str,
    message_id: str | None = None,
    target: dict | None = None,
    transcript: list[dict] | None = None,
    args: dict | None = None,
    config_overrides: dict | None = None,
) -> tuple[dict, dict, dict]:
    async with db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
        chat_row = await cur.fetchone()
    if not chat_row:
        raise HTTPException(404, "Chat not found")
    chat = dict(chat_row)

    char = await crud.get_character(db, chat.get("character_id"))
    persona = await crud.get_persona(db, chat.get("persona_id"))
    preset = await crud.get_preset(db, chat.get("preset_id"))
    active_provider = await crud.get_active_provider(db)

    chat_out = {
        "id": chat_id,
        "character": (char or {}).get("name", ""),
        "persona": (persona or {}).get("name", ""),
        "preset": (preset or {}).get("name", ""),
        "provider": active_provider.get("provider_type") or "",
    }

    if target is None:
        target_out = await _target_from_db(db, chat, chat_id, message_id)
    else:
        target_out = dict(target)

    stored_config = await plugin_db.get_config(db, spec.name)
    config = resolve_config(spec, stored_config, config_overrides)
    secrets = await collect_secrets(db, spec.secrets)

    envelope: dict[str, Any] = {"plugin": spec.name, "invocation": invocation}
    if "chat" in spec.needs:
        envelope["chat"] = chat_out
    if "target" in spec.needs:
        envelope["target"] = target_out
    if "transcript" in spec.needs:
        envelope["transcript"] = (
            transcript if transcript is not None else await _build_transcript(db, chat_id)
        )
    envelope["config"] = config
    envelope["secrets"] = secrets
    envelope["args"] = dict(args or {}) if invocation == "llm" else {}

    return envelope, target_out, chat


def synthetic_envelope(
    spec: PluginSpec,
    text: str,
    config: dict,
    secrets: dict | None = None,
) -> dict:
    envelope: dict[str, Any] = {"plugin": spec.name, "invocation": "manual"}
    if "chat" in spec.needs:
        envelope["chat"] = {
            "id": None,
            "character": "(test)",
            "persona": "(test)",
            "preset": "(test)",
            "provider": "",
        }
    if "target" in spec.needs:
        envelope["target"] = {
            "message_id": None,
            "variant_id": None,
            "role": "assistant",
            "position": 0,
            "content": text,
            "raw_content": text,
            "segments": [{"type": "text", "content": text}],
            "reasoning": None,
            "attachments": [],
            "tool_calls": [],
            "model_name": "test",
            "created_at": None,
        }
    if "transcript" in spec.needs:
        envelope["transcript"] = [{"role": "assistant", "content": text}]
    envelope["config"] = config
    envelope["secrets"] = secrets or {}
    envelope["args"] = {}
    return envelope
