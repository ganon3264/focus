import base64
import json
import logging

from google.genai import types

from ..core.logger import get_logger
from ..plugins import ToolCall
from .base import BaseProvider, sdk_dump
from .config import ProviderConfig
from .google_safety import AI_STUDIO_HARM_CATEGORIES, VERTEX_HARM_CATEGORIES
from .profile import Capabilities, ProviderProfile

logger = get_logger("providers.google_base")

VERTEX_SAFETY_OFF = [types.SafetySetting(category=c, threshold="OFF") for c in VERTEX_HARM_CATEGORIES]

AI_STUDIO_SAFETY_OFF = [
    types.SafetySetting(category=c, threshold=types.HarmBlockThreshold.BLOCK_NONE)
    for c in AI_STUDIO_HARM_CATEGORIES
]


class GoogleProviderBase(BaseProvider):
    profile = ProviderProfile(
        caps=Capabilities(
            supports_prefill=False,
            thought_signatures=True,
            owns_reasoning=True,
        ),
    )

    def __init__(self, api_key: str, model: str, params: dict, config: ProviderConfig | None = None):
        super().__init__("", api_key, model, params, config=config)
        self._pending_thought_signatures: dict[str, bytes] = {}

    _BUDGET_MODEL_TAGS = ("gemini-2.5",)
    _EFFORT_ALIASES = {
        "minimal": "MINIMAL",
        "min": "MINIMAL",
        "low": "LOW",
        "medium": "MEDIUM",
        "med": "MEDIUM",
        "high": "HIGH",
        "max": "HIGH",
        "xhigh": "HIGH",
    }
    _THINKING_BUDGETS = {"MINIMAL": 512, "LOW": 2048, "MEDIUM": 8192, "HIGH": 16384}

    async def fetch_models(self) -> list[dict]:
        listed = await self.client.aio.models.list()
        models = []
        async for m in listed:
            model_id = m.name.split("/")[-1] if "/" in m.name else m.name
            models.append({"id": model_id, "name": model_id})
        return models

    @staticmethod
    def _parse_tool_arguments(raw) -> dict:
        if isinstance(raw, dict):
            return raw
        if not isinstance(raw, str) or not raw.strip():
            return {}
        try:
            parsed = json.loads(raw)
        except (TypeError, ValueError):
            return {"_raw": raw}
        return parsed if isinstance(parsed, dict) else {"_raw": raw}

    @staticmethod
    def _append_user_parts(contents: list[types.Content], parts: list[types.Part]) -> None:
        if not parts:
            return
        if contents and contents[-1].role == "user":
            contents[-1].parts.extend(parts)
            return
        contents.append(types.Content(role="user", parts=parts))

    @staticmethod
    def _extract_text(content):
        if isinstance(content, str):
            return content
        if isinstance(content, list):
            return "\n".join(part.get("text", "") for part in content if part.get("type") == "text")
        return str(content)

    @staticmethod
    def _to_google_tools(openai_tools: list[dict]) -> list[types.Tool] | None:
        """Convert OpenAI-compatible tool list to Google SDK Tool list.

        OpenAI format from ``to_provider_tools()``::

            [{"type": "function", "function": {"name": ..., "description": ..., "parameters": {...}}}]

        Pydantic v2 auto-coerces the JSON Schema ``parameters`` dict into
        ``types.Schema`` objects, including enum conversion (``"string"`` → ``Type.STRING``).
        """
        if not openai_tools:
            return None
        declarations = []
        for tool in openai_tools:
            fn = tool["function"]
            declarations.append(
                types.FunctionDeclaration(
                    name=fn.get("name", ""),
                    description=fn.get("description", ""),
                    parameters=fn.get("parameters"),
                )
            )
        return [types.Tool(function_declarations=declarations)]

    @staticmethod
    def _build_parts(content, reasoning=None, thought_signature_b64=None):
        parts = []
        if reasoning:
            parts.append(types.Part(text=reasoning, thought=True))

        sig_bytes = base64.b64decode(thought_signature_b64) if thought_signature_b64 else None

        if isinstance(content, str):
            parts.append(types.Part(text=content, thought_signature=sig_bytes))
            return parts

        if isinstance(content, list):
            sig_attached = False
            for part in content:
                ptype = part.get("type")
                if ptype == "text":
                    kwargs = {"text": part.get("text", "")}
                    if sig_bytes and not sig_attached:
                        kwargs["thought_signature"] = sig_bytes
                        sig_attached = True
                    parts.append(types.Part(**kwargs))
                elif ptype == "image_url":
                    url = part.get("image_url", {}).get("url", "")
                    if url.startswith("data:"):
                        mime_b64 = url[5:]
                        if ";base64," in mime_b64:
                            mime, b64 = mime_b64.split(";base64,", 1)
                            raw_bytes = base64.b64decode(b64)
                            parts.append(types.Part.from_bytes(data=raw_bytes, mime_type=mime))
            if sig_bytes and not sig_attached:
                parts.append(types.Part(thought_signature=sig_bytes))
        return parts

    def _find_last_assistant_with_signature(self, messages: list[dict]) -> int | None:
        last_assistant_idx = None
        for i, m in enumerate(messages):
            if m.get("role") == "assistant" and m.get("thought_signature"):
                last_assistant_idx = i
        return last_assistant_idx

    def _build_contents(self, messages: list[dict], merged: dict, last_assistant_idx: int | None, include_sig: bool):
        system_instruction = None
        contents = []
        # Track function names from assistant tool_calls so we can look them up
        # when processing subsequent tool-role messages.
        pending_fc_names: dict[str, str] = {}
        for msg_idx, msg in enumerate(messages):
            role = msg.get("role")
            content = msg.get("content", "")
            if role == "system":
                extracted = self._extract_text(content)
                if system_instruction is None:
                    system_instruction = extracted
                else:
                    system_instruction += "\n\n" + extracted
            elif role == "user":
                self._append_user_parts(contents, self._build_parts(content))
            elif role == "assistant":
                reasoning = msg.get("reasoning") if merged.get("send_reasoning_history", True) else None
                thought_sig = (
                    msg.get("thought_signature")
                    if (include_sig and msg_idx == last_assistant_idx and merged.get("send_reasoning_history", True))
                    else None
                )
                parts = self._build_parts(content, reasoning, thought_sig)
                tool_calls = msg.get("tool_calls")
                if tool_calls:
                    for tc in tool_calls:
                        fn = tc.get("function") or {}
                        fc_id = tc.get("id") or ""
                        fc_name = fn.get("name") or ""
                        fc_args = self._parse_tool_arguments(fn.get("arguments"))
                        part_kwargs = {
                            "function_call": types.FunctionCall(
                                id=fc_id, name=fc_name, args=fc_args,
                            ),
                        }
                        ts = tc.get("_thought_signature")
                        if ts:
                            part_kwargs["thought_signature"] = ts
                        parts.append(types.Part(**part_kwargs))
                        pending_fc_names[fc_id] = fc_name
                contents.append(types.Content(role="model", parts=parts))
            elif role == "tool":
                tool_call_id = msg.get("tool_call_id", "")
                fc_name = pending_fc_names.get(tool_call_id, "")
                result_text = self._extract_text(content)
                self._append_user_parts(contents, [
                    types.Part(function_response=types.FunctionResponse(
                        id=tool_call_id or None,
                        name=fc_name,
                        response={"result": result_text},
                    ))
                ])
        return system_instruction, contents

    def _inject_pending_signatures(self, messages: list[dict]) -> None:
        """Inject captured thought_signatures into tool_calls dicts before
        ``_build_contents`` so that function_call parts carry the signature
        the Gemini API requires on multi-turn tool requests."""
        if not self._pending_thought_signatures:
            return
        for msg in messages:
            tcs = msg.get("tool_calls")
            if not tcs:
                continue
            for tc in tcs:
                ts = self._pending_thought_signatures.pop(tc["id"], None)
                if ts:
                    tc["_thought_signature"] = ts
        self._pending_thought_signatures.clear()

    def _log_payload(self, contents, config) -> None:
        if not logger.isEnabledFor(logging.DEBUG):
            return
        try:
            contents_dump = [c.model_dump(exclude_none=True) for c in contents]
            config_dump = config.model_dump(exclude_none=True) if config else {}

            def _sanitize(o):
                if isinstance(o, dict):
                    return {k: _sanitize(v) for k, v in o.items()}
                if isinstance(o, list):
                    return [_sanitize(v) for v in o]
                if isinstance(o, bytes):
                    return f"<bytes len={len(o)}>"
                return o

            logger.debug(
                "GOOGLE RAW PAYLOAD:\nmodel=%s\ncontents=\n%s\nconfig=\n%s",
                self.model,
                json.dumps(_sanitize(contents_dump), indent=2, ensure_ascii=False),
                json.dumps(_sanitize(config_dump), indent=2, ensure_ascii=False),
            )
        except Exception:
            logger.debug("Failed to serialize debug payload", exc_info=True)

    def _consume_response(self, response, function_calls_acc: dict[str, dict]):
        """Parse one response (stream chunk or full GenerateContentResponse).

        Mutates *function_calls_acc* and captures thought signatures; returns
        ``(events, finish_reason, usage_metadata)``.
        """
        events: list[dict] = []
        usage = getattr(response, "usage_metadata", None)
        candidates = getattr(response, "candidates", None) or []
        if not candidates:
            return events, None, usage

        finish_reason = getattr(candidates[0], "finish_reason", None)
        content = candidates[0].content
        if not content or not content.parts:
            return events, finish_reason, usage

        for part in content.parts:
            if part.function_call:
                fc = part.function_call
                fc_id = fc.id or ""
                if fc_id not in function_calls_acc:
                    function_calls_acc[fc_id] = {"id": fc_id, "name": fc.name or "", "args": {}}
                if fc_id:
                    if fc.name:
                        function_calls_acc[fc_id]["name"] = fc.name
                    if fc.args:
                        function_calls_acc[fc_id]["args"].update(fc.args)
                    if part.thought_signature:
                        self._pending_thought_signatures[fc_id] = part.thought_signature
            if part.text:
                if part.thought:
                    events.append({"type": "meta", "field": "reasoning", "value": part.text})
                else:
                    events.append({"type": "token", "text": part.text})
        return events, finish_reason, usage

    def _final_events(self, function_calls_acc, last_usage, finish_reason) -> list[dict]:
        events: list[dict] = []
        if function_calls_acc:
            calls = [
                ToolCall(id=fc["id"], name=fc["name"], arguments=fc["args"])
                for fc in function_calls_acc.values()
            ]
            events.append({"type": "tool_calls", "calls": calls})
        if last_usage is not None:
            if logger.isEnabledFor(logging.DEBUG):
                logger.debug(
                    "GOOGLE RAW USAGE:\n%s",
                    json.dumps(sdk_dump(last_usage), indent=2, ensure_ascii=False),
                )
            events.append({"type": "usage", "usage": {
                "prompt_tokens": getattr(last_usage, "prompt_token_count", 0) or 0,
                "completion_tokens": getattr(last_usage, "candidates_token_count", 0) or 0,
                "total_tokens": getattr(last_usage, "total_token_count", 0) or 0,
                "cached_tokens": getattr(last_usage, "cached_content_token_count", 0) or 0,
            }})
        done: dict = {"type": "done"}
        if finish_reason:
            done["finish_reason"] = finish_reason
        events.append(done)
        return events

    async def _do_stream(self, contents, config):
        self._log_payload(contents, config)
        stream = await self.client.aio.models.generate_content_stream(
            model=self.model,
            contents=contents,
            config=config,
        )

        function_calls_acc: dict[str, dict] = {}
        last_usage = None
        finish_reason = None
        raw_chunks: list | None = [] if logger.isEnabledFor(logging.DEBUG) else None
        async for chunk in stream:
            if raw_chunks is not None:
                raw_chunks.append(sdk_dump(chunk))
            events, chunk_finish, chunk_usage = self._consume_response(chunk, function_calls_acc)
            if chunk_finish:
                finish_reason = str(chunk_finish)
            if chunk_usage is not None:
                last_usage = chunk_usage
            for e in events:
                yield e

        if raw_chunks:
            logger.debug(
                "GOOGLE RAW RESPONSE CHUNKS:\n%s",
                json.dumps(raw_chunks, indent=2, ensure_ascii=False),
            )
        for e in self._final_events(function_calls_acc, last_usage, finish_reason):
            yield e

    async def _do_generate(self, contents, config):
        """Non-streaming counterpart: one call, replayed through the same events."""
        self._log_payload(contents, config)
        response = await self.client.aio.models.generate_content(
            model=self.model,
            contents=contents,
            config=config,
        )

        function_calls_acc: dict[str, dict] = {}
        if logger.isEnabledFor(logging.DEBUG):
            logger.debug("GOOGLE RAW RESPONSE:\n%s", json.dumps(sdk_dump(response), indent=2, ensure_ascii=False))
        events, finish_reason, usage = self._consume_response(response, function_calls_acc)
        for e in events:
            yield e
        for e in self._final_events(
            function_calls_acc, usage, str(finish_reason) if finish_reason else None
        ):
            yield e

    async def stream_complete(self, messages: list[dict], **kwargs):
        """Produce a Google Gemini completion as an event stream.

        Builds contents with thought signatures (required on functionCall parts
        for multi-turn tool calling). ``stream`` (default True) selects the
        upstream API: ``generate_content_stream`` or ``generate_content``.
        """
        merged = {**self.params, **kwargs}
        stream_requested = merged.pop("stream", True)
        last_assistant_idx = self._find_last_assistant_with_signature(messages)

        # Convert tools from OpenAI-compatible payload to Google SDK format
        google_tools = self._to_google_tools(merged.pop("tools", None))
        merged.pop("tool_choice", None)  # unused by Google SDK

        # Stamp thought_signatures from the previous streaming round onto
        # tool_calls dicts so the Gemini API doesn't reject them.
        self._inject_pending_signatures(messages)

        system_instruction, contents = self._build_contents(messages, merged, last_assistant_idx, True)

        config = self._build_config(merged, system_instruction, google_tools=google_tools)

        runner = self._do_stream if stream_requested else self._do_generate
        async for chunk in runner(contents, config):
            yield chunk

    def _build_config(self, merged: dict, system_instruction: str | None, **kwargs) -> types.GenerateContentConfig:
        raise NotImplementedError

    @classmethod
    def _coerce_reasoning_flag(cls, value) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized in ("true", "1", "yes", "on"):
                return True
            if normalized in ("false", "0", "no", "off"):
                return False
        return None

    @classmethod
    def _normalize_reasoning_effort(cls, reasoning_effort) -> str | None:
        if not isinstance(reasoning_effort, str):
            return None
        return cls._EFFORT_ALIASES.get(reasoning_effort.strip().lower())

    @classmethod
    def _apply_thinking_config(cls, config: dict, model: str, include_reasoning: bool | None, reasoning_effort: str | None):
        include_reasoning = cls._coerce_reasoning_flag(include_reasoning)
        model_name = (model or "").lower()
        uses_budget = any(tag in model_name for tag in cls._BUDGET_MODEL_TAGS)
        if include_reasoning is False:
            if uses_budget:
                budget = 128 if "pro" in model_name else 0
                config["thinking_config"] = types.ThinkingConfig(include_thoughts=False, thinking_budget=budget)
            else:
                config["thinking_config"] = types.ThinkingConfig(include_thoughts=False, thinking_level="MINIMAL")
            return
        config.pop("temperature", None)
        kwargs = {"include_thoughts": True}
        effort = cls._normalize_reasoning_effort(reasoning_effort)
        if effort:
            if uses_budget:
                kwargs["thinking_budget"] = cls._THINKING_BUDGETS[effort]
            else:
                kwargs["thinking_level"] = effort
        config["thinking_config"] = types.ThinkingConfig(**kwargs)
