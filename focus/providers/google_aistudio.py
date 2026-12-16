import os

from google import genai
from google.genai import types

from ..core.logger import get_logger
from .base import DEFAULT_TEMPERATURE, DEFAULT_TOP_P
from .config import ProviderConfig
from .google_base import AI_STUDIO_SAFETY_OFF, GoogleProviderBase

logger = get_logger("providers.google_aistudio")


class GoogleAIStudioProvider(GoogleProviderBase):
    type = "google_aistudio"

    def __init__(self, api_key: str, model: str, params: dict, config: ProviderConfig | None = None):
        super().__init__(api_key, model, params, config=config)
        self.client = genai.Client(api_key=self.api_key or os.environ.get("GEMINI_API_KEY"))

    @classmethod
    def from_row(cls, row: dict, params: dict, config: ProviderConfig) -> "GoogleAIStudioProvider":
        return cls(api_key=row["api_key"] or "", model=row["model"], params=params, config=config)

    async def fetch_models(self) -> list[dict]:
        aistudio_models = await self.client.aio.models.list()
        models = []
        async for m in aistudio_models:
            model_id = m.name.split("/")[-1] if "/" in m.name else m.name
            models.append({"id": model_id, "name": model_id})
        return models

    def _build_config(self, merged: dict, system_instruction: str | None, **kwargs) -> types.GenerateContentConfig:
        include_reasoning = merged.get("include_reasoning", None)
        reasoning_effort = merged.get("reasoning_effort", None)

        config_kwargs = {
            "temperature": merged.get("temperature", DEFAULT_TEMPERATURE),
            "top_p": merged.get("top_p", DEFAULT_TOP_P),
            "top_k": merged.get("top_k", 0),
            "system_instruction": system_instruction,
            "safety_settings": AI_STUDIO_SAFETY_OFF,
        }

        max_tokens = merged.get("max_tokens")
        if max_tokens:
            config_kwargs["max_output_tokens"] = merged.get("max_output_tokens", max_tokens)

        stop = merged.get("stop")
        if stop:
            if isinstance(stop, str):
                stop = [stop]
            config_kwargs["stop_sequences"] = stop

        google_tools = kwargs.get("google_tools")
        if google_tools:
            config_kwargs["tools"] = google_tools
            config_kwargs["tool_config"] = types.ToolConfig(
                function_calling_config=types.FunctionCallingConfig(mode="AUTO"),
            )

        self._apply_thinking_config(config_kwargs, self.model, include_reasoning, reasoning_effort)

        logger.debug("AI Studio request: model=%s", self.model)
        return types.GenerateContentConfig(**config_kwargs)
