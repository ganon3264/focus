from dataclasses import replace

from ..core.logger import get_logger
from .base import MODEL_FETCH_HTTP_TIMEOUT, models_from_payload, shared_client
from .config import ProviderConfig
from .openai_compat import OpenAICompatProvider, apply_thinking_toggle
from .profile import ProviderProfile

logger = get_logger("providers.deepseek")

MODELS_URL = "https://api.deepseek.com/models"


class DeepseekProvider(OpenAICompatProvider):
    type = "deepseek"
    profile = ProviderProfile(
        caps=replace(
            OpenAICompatProvider.profile.caps,
            echoes_prefill=False,
            reasoning_message_key="reasoning_content",
            reasoning_formats=("deepseek",),
        ),
    )

    def __init__(self, api_key: str, model: str, params: dict, config: ProviderConfig | None = None):
        base_url = "https://api.deepseek.com/beta"
        super().__init__(base_url, api_key, model, params, config=config)

    @classmethod
    def from_row(cls, row: dict, params: dict, config: ProviderConfig) -> "DeepseekProvider":
        return cls(api_key=row["api_key"] or "", model=row["model"], params=params, config=config)

    async def fetch_models(self) -> list[dict]:
        headers = self._build_headers()
        resp = await shared_client().get(MODELS_URL, timeout=MODEL_FETCH_HTTP_TIMEOUT, headers=headers)
        resp.raise_for_status()
        return models_from_payload(resp.json())

    async def stream_complete(self, messages: list[dict], **kwargs):
        extra_body = apply_thinking_toggle(kwargs)

        if messages and messages[-1].get("role") == "assistant":
            messages[-1]["prefix"] = True

        logger.debug("DeepSeek extra_body=%s", extra_body)
        async for chunk in super().stream_complete(messages, **kwargs):
            yield chunk
