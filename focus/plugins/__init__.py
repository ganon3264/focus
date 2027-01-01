from __future__ import annotations

import shlex
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from pydantic.json_schema import SkipJsonSchema

ALLOWED_FIELD_TYPES = {"string", "integer", "boolean", "number", "array"}
ALLOWED_ROLES = {"assistant", "user"}
ALLOWED_NEEDS = {"chat", "target", "transcript"}
TRIGGER_EVENTS = {"manual", "generation_start", "generation_end", "edit", "swipe", "stream"}
INVOCATIONS = TRIGGER_EVENTS | {"llm"}
ACTION_TYPES = {"create_swipe", "patch"}
ALLOWED_LOG_LEVELS = {"info", "success", "warning", "error"}


def _check_field_type(value: str) -> str:
    if value not in ALLOWED_FIELD_TYPES:
        raise ValueError(f"type must be one of {ALLOWED_FIELD_TYPES}")
    return value


class ConfigField(BaseModel):
    name: str
    type: str
    description: str = ""
    hint: str = ""
    default: Any = None
    required: bool = False
    enum: list[str] | None = None
    items: dict[str, Any] | None = None

    @field_validator("type")
    @classmethod
    def _validate_type(cls, v: str) -> str:
        return _check_field_type(v)


class ToolArg(BaseModel):
    name: str
    type: str
    description: str = ""
    required: bool = True
    enum: list[str] | None = None
    items: dict[str, Any] | None = None

    @field_validator("type")
    @classmethod
    def _validate_type(cls, v: str) -> str:
        return _check_field_type(v)


class PluginTool(BaseModel):
    description: str = ""
    writes: bool = False
    multimodal: bool = False
    args: list[ToolArg] = Field(default_factory=list)


class PluginSpec(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    name: str
    description: str = ""
    command: list[str] | None = None
    timeout: int = 30
    category: str = "General"
    icon: str = ""
    roles: list[str] = Field(default_factory=lambda: ["assistant"])
    needs: list[str] = Field(default_factory=list)
    triggers: list[str] = Field(default_factory=lambda: ["manual"])
    secrets: list[str] = Field(default_factory=list)
    config: list[ConfigField] = Field(default_factory=list)
    tool: PluginTool | None = None
    handler: SkipJsonSchema[Callable[[dict], Any] | None] = Field(default=None, exclude=True)
    directory: SkipJsonSchema[Path | None] = Field(default=None, exclude=True)

    @field_validator("command", mode="before")
    @classmethod
    def _parse_command(cls, v: Any) -> Any:
        if isinstance(v, str):
            return shlex.split(v)
        return v

    @field_validator("roles")
    @classmethod
    def _validate_roles(cls, v: list[str]) -> list[str]:
        for r in v:
            if r not in ALLOWED_ROLES:
                raise ValueError(f"role must be one of {ALLOWED_ROLES}")
        return v

    @field_validator("needs")
    @classmethod
    def _validate_needs(cls, v: list[str]) -> list[str]:
        for n in v:
            if n not in ALLOWED_NEEDS:
                raise ValueError(f"needs must be one of {ALLOWED_NEEDS}")
        return v

    @field_validator("triggers")
    @classmethod
    def _validate_triggers(cls, v: list[str]) -> list[str]:
        for t in v:
            if t not in TRIGGER_EVENTS:
                raise ValueError(f"trigger must be one of {TRIGGER_EVENTS}")
        return v

    @model_validator(mode="after")
    def _require_command(self) -> PluginSpec:
        if self.handler is None and not self.command:
            raise ValueError("command is required")
        return self


class PatchOp(BaseModel):
    old: str
    new: str

    @field_validator("old")
    @classmethod
    def _non_empty(cls, v: str) -> str:
        if not v:
            raise ValueError("old must be non-empty")
        return v


class PluginAction(BaseModel):
    type: str
    content: str | None = None
    reasoning: str | None = None
    segments: list[dict[str, Any]] | None = None
    patches: list[PatchOp] = Field(default_factory=list)
    activate: bool = True

    @field_validator("type")
    @classmethod
    def _validate_type(cls, v: str) -> str:
        if v not in ACTION_TYPES:
            raise ValueError(f"type must be one of {ACTION_TYPES}")
        return v

    @model_validator(mode="after")
    def _validate_patches(self) -> PluginAction:
        if self.type == "patch" and not self.patches:
            raise ValueError("patch action requires at least one patch")
        return self


class PluginFile(BaseModel):
    name: str
    data: str
    mime: str = "application/octet-stream"
    send_to_model: bool = False
    attach: bool = True


class PluginLog(BaseModel):
    level: str = "info"
    message: str

    @field_validator("level")
    @classmethod
    def _validate_level(cls, v: str) -> str:
        if v not in ALLOWED_LOG_LEVELS:
            raise ValueError(f"level must be one of {ALLOWED_LOG_LEVELS}")
        return v


class PluginResult(BaseModel):
    status: str = "done"
    output: str | None = None
    error: str | None = None
    action: PluginAction | None = None
    files: list[PluginFile] = Field(default_factory=list)
    logs: list[PluginLog] = Field(default_factory=list)
    stop: bool = False

    @field_validator("status")
    @classmethod
    def _validate_status(cls, v: str) -> str:
        if v not in ("done", "error"):
            raise ValueError("status must be 'done' or 'error'")
        return v


class StreamEvent(BaseModel):
    output: str | None = None
    error: str | None = None
    files: list[PluginFile] = Field(default_factory=list)
    logs: list[PluginLog] = Field(default_factory=list)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
