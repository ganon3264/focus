from __future__ import annotations

import json
from typing import Any

from focus.plugins import PluginSpec

TOOL_OUTPUT_TRUNCATE_CHARS = 32000

DEFAULT_MAX_TOOL_ITERATIONS = 25
MIN_TOOL_ITERATIONS = 0
HARD_MAX_TOOL_ITERATIONS = 100


def clamp_tool_iterations(value: Any) -> int:
    try:
        value = int(value)
    except (TypeError, ValueError):
        return DEFAULT_MAX_TOOL_ITERATIONS
    return max(MIN_TOOL_ITERATIONS, min(HARD_MAX_TOOL_ITERATIONS, value))


def truncate(text: str, max_chars: int = TOOL_OUTPUT_TRUNCATE_CHARS) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + f"\n\n... [truncated at {max_chars} chars]"


def active_plugins(
    all_plugins: list[PluginSpec],
    read_only: bool,
    disable_multimodal: bool = False,
    enabled_names: set[str] | None = None,
) -> list[PluginSpec]:
    plugins = [p for p in all_plugins if p.tool is not None]
    if enabled_names is not None:
        plugins = [p for p in plugins if p.name in enabled_names]
    if read_only:
        plugins = [p for p in plugins if not p.tool.writes]
    if disable_multimodal:
        plugins = [p for p in plugins if not p.tool.multimodal]
    return plugins


def to_provider_tools(plugins: list[PluginSpec]) -> list[dict]:
    result = []
    for plugin in sorted(plugins, key=lambda p: p.name):
        if plugin.tool is None:
            continue
        properties: dict[str, Any] = {}
        required: list[str] = []
        for arg in plugin.tool.args:
            prop: dict[str, Any] = {"type": arg.type, "description": arg.description}
            if arg.enum:
                prop["enum"] = arg.enum
            if arg.items is not None:
                prop["items"] = arg.items
            properties[arg.name] = prop
            if arg.required:
                required.append(arg.name)
        fn = {
            "name": plugin.name,
            "description": plugin.tool.description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        }
        result.append({"type": "function", "function": fn})
    return result


def coerce_array_args(spec: PluginSpec, args: dict[str, Any]) -> dict[str, Any]:
    out = dict(args)
    if spec.tool is None:
        return out
    for arg in spec.tool.args:
        if arg.type != "array":
            continue
        value = out.get(arg.name)
        if value is None or isinstance(value, list):
            continue
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                parsed = value
            if isinstance(parsed, list):
                out[arg.name] = parsed
                continue
        out[arg.name] = [value]
    return out


def validate_tool_args(spec: PluginSpec, args: dict[str, Any]) -> str | None:
    if spec.tool is None:
        return None
    missing = [
        arg.name
        for arg in spec.tool.args
        if arg.required and args.get(arg.name) is None
    ]
    if missing:
        return f"missing required argument(s): {', '.join(missing)}"
    return None
