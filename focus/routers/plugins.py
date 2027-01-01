from __future__ import annotations

from typing import Any

from aiosqlite import Connection
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import focus.db.plugins as plugin_db
from focus.core.database import get_db
from focus.plugins import ConfigField, PluginSpec, ToolArg
from focus.plugins.actions import apply_result
from focus.plugins.files import decode_plugin_file
from focus.plugins.loader import find_plugin, get_all_plugins, reload_plugins
from focus.plugins.logs import log_plugin_logs
from focus.plugins.runner import (
    build_envelope,
    collect_secrets,
    resolve_config,
    run_plugin,
    synthetic_envelope,
)

router = APIRouter()

_DEFAULT_TEST_TEXT = "Hello from the audio.cpp TTS test."


def _serialize_config_field(field: ConfigField) -> dict:
    return {
        "name": field.name,
        "type": field.type,
        "description": field.description,
        "hint": field.hint,
        "default": field.default,
        "required": field.required,
        "enum": field.enum,
        "items": field.items,
    }


def _serialize_tool_arg(arg: ToolArg) -> dict:
    return {
        "name": arg.name,
        "type": arg.type,
        "description": arg.description,
        "required": arg.required,
        "enum": arg.enum,
        "items": arg.items,
    }


def _serialize_spec(spec: PluginSpec) -> dict:
    tool = None
    if spec.tool is not None:
        tool = {
            "description": spec.tool.description,
            "writes": spec.tool.writes,
            "multimodal": spec.tool.multimodal,
            "args": [_serialize_tool_arg(arg) for arg in spec.tool.args],
        }
    return {
        "name": spec.name,
        "description": spec.description,
        "category": spec.category,
        "icon": spec.icon,
        "roles": spec.roles,
        "needs": spec.needs,
        "triggers": spec.triggers,
        "secrets": spec.secrets,
        "config": [_serialize_config_field(field) for field in spec.config],
        "tool": tool,
    }


@router.get("/plugins")
async def list_plugins():
    return [_serialize_spec(spec) for spec in get_all_plugins()]


@router.post("/plugins/reload")
async def reload_plugins_endpoint():
    return {"ok": True, "count": len(reload_plugins())}


@router.get("/plugins/config")
async def list_configs(db: Connection = Depends(get_db)):
    return await plugin_db.get_configs(db)


@router.put("/plugins/{name}/config")
async def save_config(name: str, body: dict[str, Any], db: Connection = Depends(get_db)):
    if find_plugin(name) is None:
        raise HTTPException(404, "Plugin not found")
    await plugin_db.set_config(db, name, body)
    await db.commit()
    return {"ok": True}


@router.get("/chats/{chat_id}/plugins")
async def get_chat_plugins(chat_id: str, db: Connection = Depends(get_db)):
    states = await plugin_db.get_chat_states(db, chat_id)
    return {"states": states}


class ChatPluginStates(BaseModel):
    states: dict[str, bool]


@router.put("/chats/{chat_id}/plugins")
async def set_chat_plugins(
    chat_id: str,
    body: ChatPluginStates,
    db: Connection = Depends(get_db),
):
    async with db.execute("SELECT id FROM chats WHERE id = ?", (chat_id,)) as cur:
        if not await cur.fetchone():
            raise HTTPException(404, "Chat not found")
    unknown = [name for name in body.states if find_plugin(name) is None]
    if unknown:
        raise HTTPException(400, f"Unknown plugin(s): {', '.join(sorted(unknown))}")
    await plugin_db.set_chat_states(db, chat_id, body.states)
    await db.commit()
    return {"ok": True}


class TestRequest(BaseModel):
    config: dict[str, Any] | None = None
    text: str | None = None


class RunRequest(BaseModel):
    chat_id: str
    message_id: str
    config: dict[str, Any] | None = None


@router.post("/plugins/{name}/test")
async def test_plugin(name: str, body: TestRequest, db: Connection = Depends(get_db)):
    spec = find_plugin(name)
    if spec is None:
        raise HTTPException(404, "Plugin not found")

    text = (body.text or "").strip() or _DEFAULT_TEST_TEXT
    stored = await plugin_db.get_config(db, name)
    config = resolve_config(spec, stored, body.config)
    secrets = await collect_secrets(db, spec.secrets)

    envelope = synthetic_envelope(spec, text, config, secrets)
    result = await run_plugin(spec, envelope)

    files = []
    for f in result.files:
        decoded = decode_plugin_file(f)
        if decoded is not None:
            files.append(decoded.payload)

    return {
        "status": result.status,
        "error": result.error,
        "output": result.output,
        "action": result.action.type if result.action else None,
        "logs": log_plugin_logs(name, result.logs),
        "files": files,
    }


@router.post("/plugins/{name}/run")
async def run_plugin_endpoint(name: str, body: RunRequest, db: Connection = Depends(get_db)):
    spec = find_plugin(name)
    if spec is None:
        raise HTTPException(404, "Plugin not found")

    envelope, target, chat = await build_envelope(
        db,
        spec,
        invocation="manual",
        chat_id=body.chat_id,
        message_id=body.message_id,
        config_overrides=body.config,
    )
    result = await run_plugin(spec, envelope)
    summary = await apply_result(db, spec, result, chat, target)
    await db.commit()
    return summary
