"""Unit tests for the LLM provider implementations.

The OpenAI-compatible providers use the ``openai`` SDK internally, so
``_get_client`` is swapped for a fake client that captures the request
parameters and replays scripted streaming chunks (plain objects with the
attributes the provider accesses via ``getattr``). The Google providers
are tested in test_google_providers.py; ``fetch_models`` calls are tested
with ``httpx.MockTransport``.
"""

import json

import httpx
import pytest

from focus.providers import (
    BaseProvider,
    DeepseekProvider,
    MoonshotProvider,
    NanoGPTProvider,
    OpenAICompatProvider,
    OpenRouterProvider,
    XiaomiMiMoProvider,
    create_provider,
)
from focus.providers.base import DEFAULT_MAX_TOKENS, DEFAULT_TEMPERATURE
from focus.providers.config import ProviderConfig


class Obj:
    def __init__(self, **kw):
        self.__dict__.update(kw)


def _delta(**kw) -> Obj:
    d = Obj(**kw)
    d.model_extra = None
    return d


def _chunk(*, content=None, tool_calls=None, reasoning=None, reasoning_content=None, usage=None) -> Obj:
    d = _delta(
        content=content,
        tool_calls=tool_calls,
        reasoning=reasoning,
        reasoning_content=reasoning_content,
    )
    return Obj(choices=[Obj(delta=d)], usage=usage)


def _usage(**kw) -> Obj:
    defaults = {
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "prompt_tokens_details": None,
        "reasoning_tokens": None,
        "model_extra": None,
        "completion_tokens_details": None,
    }
    defaults.update(kw)
    return Obj(**defaults)


def _completion(*, content=None, tool_calls=None, reasoning=None,
                reasoning_content=None, usage=None, finish_reason="stop",
                model_extra=None) -> Obj:
    """Stand-in for a non-streaming ``ChatCompletion``."""
    message = Obj(
        content=content,
        tool_calls=tool_calls,
        reasoning=reasoning,
        reasoning_content=reasoning_content,
        model_extra=model_extra,
    )
    return Obj(choices=[Obj(message=message, finish_reason=finish_reason)], usage=usage)


class FakeOpenAIClient:
    """Stand-in for AsyncOpenAI that captures the request kwargs and yields
    scripted chunks from ``create``.

    With ``stream=False`` it returns ``completion`` directly (a single object),
    mirroring the real SDK."""

    def __init__(self, chunks=None, completion=None):
        self.chunks = chunks or []
        self.completion = completion
        self.request = None

    @property
    def chat(self):
        return self

    @property
    def completions(self):
        return self

    async def create(self, **kwargs):
        self.request = kwargs
        if kwargs.get("stream") is False:
            return self.completion

        async def _gen():
            for c in self.chunks:
                yield c

        return _gen()


async def _collect(provider, messages=None, **kwargs):
    out = []
    async for e in provider.stream_complete(messages or [{"role": "user", "content": "hi"}], **kwargs):
        out.append(e)
    return out


def _provider_with_fake_client(provider_cls, chunks, **init_kwargs):
    provider = provider_cls(**init_kwargs)
    client = FakeOpenAIClient(chunks)
    provider._get_client = lambda: client  # type: ignore[method-assign]
    return provider, client


class TestOpenAICompatProvider:
    def _make(self, chunks, **init_kwargs):
        return _provider_with_fake_client(
            OpenAICompatProvider,
            chunks,
            base_url="http://example.com/v1",
            api_key="sk-test",
            model="gpt-4o",
            params=init_kwargs.pop("params", {}),
            **init_kwargs,
        )

    async def test_token_stream_and_request_shape(self):
        provider, client = self._make([
            _chunk(content="Hello"),
            _chunk(content=" world"),
            _chunk(content="", usage=_usage(prompt_tokens=10, completion_tokens=5, total_tokens=15)),
        ])
        events = await _collect(provider)

        assert [e for e in events if e["type"] == "token"] == [
            {"type": "token", "text": "Hello"}, {"type": "token", "text": " world"},
        ]
        usage = next(e["usage"] for e in events if e["type"] == "usage")
        assert usage["prompt_tokens"] == 10 and usage["completion_tokens"] == 5
        assert events[-1] == {"type": "done"}

        req = client.request
        assert req["model"] == "gpt-4o"
        assert req["stream"] is True
        assert req["max_tokens"] == DEFAULT_MAX_TOKENS
        assert req["temperature"] == DEFAULT_TEMPERATURE
        assert req["stream_options"] == {"include_usage": True}
        assert req["messages"] == [{"role": "user", "content": "hi"}]

    async def test_abandoned_stream_closes_upstream_response(self):
        class Response:
            def __init__(self, chunks):
                self.chunks = chunks
                self.closed = False

            def __aiter__(self):
                return self._iterate()

            async def _iterate(self):
                for chunk in self.chunks:
                    yield chunk

            async def close(self):
                self.closed = True

        response = Response([_chunk(content="Hi"), _chunk(content=" there")])

        class Client:
            @property
            def chat(self):
                return self

            @property
            def completions(self):
                return self

            async def create(self, **kwargs):
                return response

        provider = OpenAICompatProvider(
            base_url="http://example.com/v1",
            api_key="sk-test",
            model="gpt-4o",
            params={},
        )
        provider._get_client = lambda: Client()

        stream = provider.stream_complete([{"role": "user", "content": "hi"}])
        first = await anext(stream)
        assert first == {"type": "token", "text": "Hi"}
        await stream.aclose()
        assert response.closed

    async def test_reasoning_delta_yields_meta_events(self):
        provider, _ = self._make([
            _chunk(reasoning_content="thinking…"),
            _chunk(content="answer"),
        ])
        events = await _collect(provider)
        assert {"type": "meta", "field": "reasoning", "value": "thinking…"} in events
        assert {"type": "token", "text": "answer"} in events

    async def test_reasoning_in_model_extra_yields_meta_event(self):
        provider, _ = self._make([
            _chunk(content="a", reasoning_content=None),
        ])
        provider._get_client()  # noqa: B018
        client = provider._get_client()
        chunk = _chunk(content="a")
        chunk.choices[0].delta.reasoning_content = None
        chunk.choices[0].delta.model_extra = {"reasoning_content": "extra-thought"}
        client.chunks = [chunk]
        events = await _collect(provider)
        assert {"type": "meta", "field": "reasoning", "value": "extra-thought"} in events

    async def test_unknown_sampler_kwargs_move_to_extra_body(self):
        provider, client = self._make([_chunk(content="x")], params={"seed": 42})
        await _collect(provider, top_p=0.9, rep_pen=1.2, no_repeat_ngram_size=3)
        req = client.request
        assert req["top_p"] == 0.9
        assert req["seed"] == 42
        assert req["extra_body"] == {"rep_pen": 1.2, "no_repeat_ngram_size": 3}

    async def test_tool_calls_accumulated_across_chunks(self):
        tc1 = Obj(index=0, id="call_1", function=Obj(name="read_file", arguments='{"path":'))
        tc2 = Obj(index=0, id="call_1", function=Obj(name=None, arguments=' "/x"}'))
        tc3 = Obj(index=1, id=None, function=Obj(name="list_dir", arguments='{"path": "/y"}'))
        provider, client = self._make([
            _chunk(tool_calls=[tc1]),
            _chunk(tool_calls=[tc2, tc3]),
        ])
        events = await _collect(provider)
        calls_event = next(e for e in events if e["type"] == "tool_calls")
        calls = calls_event["calls"]
        assert [c.id for c in calls] == ["call_1", ""]
        assert calls[0].name == "read_file"
        assert calls[0].arguments == {"path": "/x"}
        assert calls[1].name == "list_dir"
        assert calls[1].arguments == {"path": "/y"}
        assert all(e["type"] != "done" for e in events)

    async def test_malformed_tool_arguments_kept_raw(self):
        tc = Obj(index=0, id="c1", function=Obj(name="t", arguments="not json"))
        provider, _ = self._make([_chunk(tool_calls=[tc])])
        events = await _collect(provider)
        calls = next(e for e in events if e["type"] == "tool_calls")["calls"]
        assert calls[0].arguments == {"_raw": "not json"}

    async def test_usage_prefers_standard_cache_field_over_aliases(self):
        usage = _usage(
            prompt_tokens=100, completion_tokens=5, total_tokens=105,
            prompt_tokens_details=Obj(cached_tokens=40),
            model_extra={"cache_read_input_tokens": 60},
        )
        provider, _ = self._make([_chunk(content="", usage=usage)])
        u = next(e for e in await _collect(provider) if e["type"] == "usage")["usage"]
        assert u["cached_tokens"] == 40

    async def test_empty_api_key_still_sends_a_well_formed_request(self):
        """The SDK rejects an empty key, so a keyless provider (a local server)
        sends a placeholder — the call itself must stay intact."""
        provider = OpenAICompatProvider("http://x", "", "m", {})
        client = FakeOpenAIClient([_chunk(content="ok")])
        provider._get_client = lambda: client  # type: ignore[method-assign]
        await _collect(provider)
        assert client.request["model"] == "m"
        assert client.request["stream"] is True
        assert client.request["messages"]

    def test_from_row_defaults_a_missing_key_to_empty(self):
        provider = OpenAICompatProvider.from_row(
            {"base_url": "http://x", "api_key": None, "model": "m"}, {}, ProviderConfig()
        )
        assert provider.api_key == ""

    async def test_non_streaming_replays_complete_response(self):
        completion = _completion(
            content="Hello world",
            usage=_usage(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )
        provider = OpenAICompatProvider("http://x", "k", "gpt-4o", {})
        client = FakeOpenAIClient([], completion=completion)
        provider._get_client = lambda: client  # type: ignore[method-assign]

        events = await _collect(provider, stream=False)

        assert client.request["stream"] is False
        assert "stream_options" not in client.request
        assert [e["text"] for e in events if e["type"] == "token"] == ["Hello world"]
        usage = next(e["usage"] for e in events if e["type"] == "usage")
        assert usage["total_tokens"] == 15
        assert events[-1] == {"type": "done", "finish_reason": "stop"}

    async def test_non_streaming_reasoning_and_tool_calls(self):
        tc = Obj(id="c1", function=Obj(name="read_file", arguments='{"path": "/x"}'))
        completion = _completion(
            tool_calls=[tc],
            reasoning_content="thinking",
            finish_reason="tool_calls",
        )
        provider = OpenAICompatProvider("http://x", "k", "m", {})
        client = FakeOpenAIClient([], completion=completion)
        provider._get_client = lambda: client  # type: ignore[method-assign]

        events = await _collect(provider, stream=False)

        assert {"type": "meta", "field": "reasoning", "value": "thinking"} in events
        calls = next(e for e in events if e["type"] == "tool_calls")["calls"]
        assert calls[0].id == "c1"
        assert calls[0].name == "read_file"
        assert calls[0].arguments == {"path": "/x"}
        assert all(e["type"] != "done" for e in events)

    async def test_non_streaming_finish_reason_surfaces_safety(self):
        completion = _completion(content="", finish_reason="content_filter")
        provider = OpenAICompatProvider("http://x", "k", "m", {})
        client = FakeOpenAIClient([], completion=completion)
        provider._get_client = lambda: client  # type: ignore[method-assign]

        events = await _collect(provider, stream=False)
        assert events[-1] == {"type": "done", "finish_reason": "content_filter"}


class TestOpenRouterProvider:
    async def test_reasoning_config_and_preferences(self):
        provider = OpenRouterProvider(
            api_key="k", model="anthropic/claude-3.5-sonnet",
            params={},
            config=ProviderConfig(or_route="r1", or_quant="q4", or_service_tier="flex", or_no_fallbacks=True),
            site_url="https://example.com", app_name="FocusTest",
        )
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider, include_reasoning=True, reasoning_effort="high", thinking_budget=0)

        req = client.request
        assert req["extra_body"]["reasoning"] == {"effort": "high"}
        assert req["extra_body"]["provider"] == {
            "order": ["r1"], "quantizations": ["q4"], "allow_fallbacks": False,
        }
        assert req["extra_body"]["service_tier"] == "flex"
        assert "stream_options" not in req, "openrouter must not send stream_options"
        headers = provider._extra_headers()
        assert headers["HTTP-Referer"] == "https://example.com"
        assert headers["X-Title"] == "FocusTest"

    async def test_internal_params_never_reach_extra_body(self):
        provider = OpenRouterProvider(
            api_key="k", model="some/model",
            params={"rep_pen": 1.2},  # a legitimate upstream sampler key
            config=ProviderConfig(
                or_route="r1",
                or_no_fallbacks=True,
                api_keys=["SECRET:openrouter", "sk-raw-literal"],
                active_key="SECRET:openrouter",
                retry={"enabled": True},
            ),
        )
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider)

        extra_body = client.request["extra_body"]
        assert extra_body["provider"] == {"order": ["r1"], "allow_fallbacks": False}
        assert extra_body["rep_pen"] == 1.2
        for leaked in ("api_keys", "active_key", "retry", "or_route", "or_no_fallbacks"):
            assert leaked not in extra_body
        assert "SECRET:openrouter" not in json.dumps(extra_body)
        assert "sk-raw-literal" not in json.dumps(extra_body)

    async def test_reasoning_budget_and_mode(self):
        provider = OpenRouterProvider(api_key="k", model="some/model", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider, include_reasoning=True, thinking_budget=500, reasoning_mode="focused")
        req = client.request
        assert req["extra_body"]["reasoning"] == {"max_tokens": 500, "mode": "focused"}

    async def test_reasoning_disabled(self):
        provider = OpenRouterProvider(api_key="k", model="m", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider, include_reasoning=False)
        assert client.request["extra_body"]["reasoning"] == {"enabled": False}

    async def test_fetch_models_uses_httpx(self, monkeypatch):
        captured = {}

        def handler(request):
            captured["url"] = str(request.url)
            return httpx.Response(200, json={"data": [{"id": "a"}, {"id": "b"}]})

        _patch_httpx(monkeypatch, handler)
        provider = OpenRouterProvider(api_key="k", model="m", params={})
        models = await provider.fetch_models()
        assert [m["id"] for m in models] == ["a", "b"]
        assert captured["url"] == "https://openrouter.ai/api/v1/models"


class TestNanoGPTProvider:
    @pytest.fixture(autouse=True)
    def _fresh_catalogue(self, monkeypatch):
        from focus.core.cache import TTLCache
        monkeypatch.setattr("focus.providers.base._model_catalogue_cache", TTLCache())

    def _make(self, model="anthropic/claude-opus-4.6", config=None):
        provider = NanoGPTProvider(api_key="sk-nano", model=model, params={}, config=config)
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]
        return provider, client

    async def test_pinned_provider_goes_into_the_body(self):
        provider, client = self._make(config=ProviderConfig(ng_route="chutes"))
        await _collect(provider)
        # `only` is hard on NanoGPT; no fallback switch needed.
        assert client.request["extra_body"]["provider"] == {"only": ["chutes"]}

    async def test_no_route_sends_no_provider_object(self):
        provider, client = self._make()
        await _collect(provider)
        assert "provider" not in client.request.get("extra_body", {})

    async def test_service_tier_goes_into_the_body(self):
        provider, client = self._make(config=ProviderConfig(ng_service_tier="flex"))
        await _collect(provider)
        # NanoGPT's tier is a top-level request field, not a provider preference.
        assert client.request["extra_body"]["service_tier"] == "flex"

    async def test_no_tier_requests_nothing(self):
        provider, client = self._make()
        await _collect(provider)
        assert "service_tier" not in client.request.get("extra_body", {})

    async def test_tier_and_route_share_the_body(self):
        provider, client = self._make(
            config=ProviderConfig(ng_route="chutes", ng_service_tier="fast"),
        )
        await _collect(provider)
        assert client.request["extra_body"] == {
            "provider": {"only": ["chutes"]},
            "service_tier": "fast",
        }

    async def test_reasoning_toggle_and_effort(self):
        provider, client = self._make()
        await _collect(provider, include_reasoning=False)
        assert client.request["extra_body"]["reasoning"] == {"exclude": True}

        provider, client = self._make()
        await _collect(provider, include_reasoning=True, reasoning_effort="high")
        assert "reasoning" not in client.request.get("extra_body", {})
        assert client.request["reasoning_effort"] == "high"

    async def test_config_never_leaks_upstream(self):
        provider, client = self._make(
            config=ProviderConfig(
                ng_route="chutes",
                ng_service_tier="flex",
                api_keys=["SECRET:nanogpt"],
                active_key="SECRET:nanogpt",
                retry={"enabled": True},
            ),
        )
        await _collect(provider)
        extra_body = client.request["extra_body"]
        for leaked in ("ng_route", "ng_service_tier", "api_keys", "active_key", "retry"):
            assert leaked not in extra_body

    async def test_fetch_models_requests_detailed_catalogue(self, monkeypatch):
        captured = {}

        def handler(request):
            captured["url"] = str(request.url)
            captured["headers"] = dict(request.headers)
            return httpx.Response(200, json={"data": [{"id": "a"}, {"id": "b"}]})

        _patch_httpx(monkeypatch, handler)
        provider = NanoGPTProvider(api_key="sk-1", model="m", params={})
        models = await provider.fetch_models()
        assert [m["id"] for m in models] == ["a", "b"]
        assert captured["url"] == "https://api.nano-gpt.com/api/v1/models?detailed=true"
        assert captured["headers"].get("authorization") == "Bearer sk-1"

    async def test_modalities_come_from_the_catalogue(self, monkeypatch):
        payload = {
            "data": [{
                "id": "meta-llama/llama-3.3-70b-instruct",
                "architecture": {"input_modalities": ["text", "image"]},
            }],
        }
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json=payload)

        _patch_httpx(monkeypatch, handler)
        provider = NanoGPTProvider(api_key="k", model="meta-llama/llama-3.3-70b-instruct", params={})
        assert await provider.supported_modalities(provider.model) == ["text", "image"]
        assert await provider.supported_modalities(provider.model) == ["text", "image"]
        assert len(calls) == 1, "the catalogue is cached, not refetched per lookup"

    async def test_providers_come_from_the_discovery_endpoint(self, monkeypatch):
        captured = {}

        def handler(request):
            captured["url"] = str(request.url)
            return httpx.Response(200, json={
                "supportsProviderSelection": True,
                "providers": [
                    {"provider": "chutes", "available": True},
                    {"provider": "tensorix", "available": False},
                    {"provider": "novita", "available": True, "displayName": "Novita AI"},
                ],
            })

        _patch_httpx(monkeypatch, handler)
        model = "moonshotai/kimi-k2.6"
        provider = NanoGPTProvider(api_key="k", model=model, params={})
        routes = await provider.model_routes(model)
        assert routes["options"] == [
            {"id": "chutes", "label": "chutes"},
            {"id": "novita", "label": "Novita AI"},
        ], "unavailable hosts are not pinnable"
        assert routes["supports_selection"] is True
        assert routes["message"] is None
        assert captured["url"] == (
            "https://api.nano-gpt.com/api/models/moonshotai%2Fkimi-k2.6/providers"
        )

    async def test_single_route_models_use_provider_details(self, monkeypatch):
        def handler(request):
            return httpx.Response(200, json={
                "supportsProviderSelection": False,
                "providerDetails": [
                    {"provider": "google", "available": True},
                    {"provider": "googlenative", "available": True},
                ],
            })

        _patch_httpx(monkeypatch, handler)
        provider = NanoGPTProvider(api_key="k", model="google/gemini-4-carbon", params={})
        routes = await provider.model_routes(provider.model)
        assert routes["options"] == [
            {"id": "google", "label": "google"},
            {"id": "googlenative", "label": "googlenative"},
        ]
        assert routes["supports_selection"] is False, "a single route is not a choice"

    async def test_auto_routed_models_explain_the_empty_list(self, monkeypatch):
        _patch_httpx(
            monkeypatch,
            lambda r: httpx.Response(200, json={
                "supportsProviderSelection": False,
                "providers": [],
                "providerDetails": [],
                "message": "This model does not support provider selection",
            }),
        )
        provider = NanoGPTProvider(api_key="k", model="anthropic/claude-sonnet-5.5", params={})
        routes = await provider.model_routes(provider.model)
        assert routes["options"] == []
        assert routes["message"] == "This model does not support provider selection"

    async def test_service_tiers_come_from_the_catalogue(self, monkeypatch):
        payload = {
            "data": [
                {"id": "google/gemini-4-carbon", "supported_service_tiers": ["flex"]},
                {"id": "openai/gpt-5.5", "supported_service_tiers": ["flex", "fast", "priority"]},
                {"id": "plain/model", "supported_service_tiers": []},
            ],
        }
        calls = []

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json=payload)

        _patch_httpx(monkeypatch, handler)
        provider = NanoGPTProvider(api_key="k", model="google/gemini-4-carbon", params={})
        assert await provider.supported_service_tiers(provider.model) == ["flex"]
        assert await provider.supported_service_tiers("plain/model") == []
        assert len(calls) == 1, "the catalogue is cached, not refetched per lookup"

    async def test_model_facts_follow_the_catalogue_refresh(self, monkeypatch):
        """Model facts are read from the catalogue, not frozen for the process."""
        calls = []
        modalities = [["text"]]

        def handler(request):
            calls.append(str(request.url))
            return httpx.Response(200, json={
                "data": [{"id": "m", "architecture": {"input_modalities": modalities[0]}}],
            })

        _patch_httpx(monkeypatch, handler)
        provider = NanoGPTProvider(api_key="k", model="m", params={})
        assert await provider.supported_modalities("m") == ["text"]
        assert await provider.supported_modalities("m") == ["text"]
        assert len(calls) == 1, "the catalogue is cached, not refetched per lookup"

        modalities[0] = ["text", "image"]
        await provider.cached_models(refresh=True)
        assert await provider.supported_modalities("m") == ["text", "image"]
        assert len(calls) == 2

    async def test_unreachable_catalogue_means_unknown_modalities(self, monkeypatch):
        def handler(request):
            return httpx.Response(500, json={"error": "boom"})

        _patch_httpx(monkeypatch, handler)
        provider = NanoGPTProvider(api_key="k", model="m", params={})
        assert await provider.supported_modalities("m") is None

    async def test_unknown_model_reports_nothing(self, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(200, json={"data": [{"id": "other"}]}))
        provider = NanoGPTProvider(api_key="k", model="missing/model", params={})
        assert await provider.supported_modalities(provider.model) is None
        assert await provider.supported_service_tiers(provider.model) is None

        _patch_httpx(
            monkeypatch,
            lambda r: httpx.Response(200, json={"providerDetails": [], "providers": []}),
        )
        routes = await provider.model_routes(provider.model)
        assert routes["options"] == []
        assert routes["message"] == "No pinnable providers for this model."

    def test_from_row_defaults_base_url(self):
        provider = NanoGPTProvider.from_row(
            {"api_key": "sk-x", "model": "m", "base_url": ""}, {}, ProviderConfig(),
        )
        assert provider.base_url == "https://api.nano-gpt.com/api/v1"


class TestDeepseekProvider:
    async def test_thinking_and_prefix_mapping(self):
        provider = DeepseekProvider(api_key="k", model="deepseek-chat", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        messages = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "prev", "reasoning": "hidden"},
        ]
        await _collect(provider, messages, include_reasoning=True)

        # reasoning -> reasoning_content is pipeline-owned (see test_quirks);
        # the adapter must not touch it.
        assert messages[1]["reasoning"] == "hidden"
        assert "reasoning_content" not in messages[1]
        assert messages[1]["prefix"] is True
        assert client.request["extra_body"]["thinking"] == {"type": "enabled"}
        assert provider.echoes_prefill is False

    async def test_thinking_disabled(self):
        provider = DeepseekProvider(api_key="k", model="m", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider, include_reasoning=False)
        assert client.request["extra_body"]["thinking"] == {"type": "disabled"}

    async def test_fetch_models_sends_auth_headers(self, monkeypatch):
        captured = {}

        def handler(request):
            captured["headers"] = dict(request.headers)
            return httpx.Response(200, json={"data": [{"id": "deepseek-chat"}]})

        _patch_httpx(monkeypatch, handler)
        provider = DeepseekProvider(api_key="sk-1", model="m", params={})
        models = await provider.fetch_models()
        assert [m["id"] for m in models] == ["deepseek-chat"]
        assert captured["headers"].get("authorization") == "Bearer sk-1"


class TestMoonshotProvider:
    async def test_thinking_keep_all_and_partial(self):
        provider = MoonshotProvider(api_key="k", model="moonshot-v1", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        messages = [{"role": "assistant", "content": "prev", "reasoning": "r"}]
        await _collect(provider, messages, include_reasoning=True, preserve_thinking="all", reasoning_effort="high")

        assert messages[0]["reasoning"] == "r"
        assert "reasoning_content" not in messages[0]
        assert messages[-1]["partial"] is True
        req = client.request
        assert req["extra_body"]["thinking"] == {"type": "enabled", "keep": "all"}
        assert req["extra_body"]["reasoning_effort"] == "high"

    async def test_thinking_disabled(self):
        provider = MoonshotProvider(api_key="k", model="m", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider, include_reasoning=False)
        assert client.request["extra_body"]["thinking"] == {"type": "disabled"}


class TestXiaomiMiMoProvider:
    async def test_thinking_toggle_and_max_completion_tokens(self):
        provider = XiaomiMiMoProvider(api_key="sk-x", model="mimo-v2.6-pro", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        messages = [
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "prev", "reasoning": "hidden"},
        ]
        await _collect(provider, messages, include_reasoning=True, max_tokens=512)

        # reasoning -> reasoning_content is pipeline-owned (see test_quirks).
        assert messages[1]["reasoning"] == "hidden"
        assert "reasoning_content" not in messages[1]
        req = client.request
        assert req["extra_body"]["thinking"] == {"type": "enabled"}
        assert req["max_completion_tokens"] == 512
        assert "max_tokens" not in req
        assert provider.echoes_prefill is False

    async def test_thinking_disabled(self):
        provider = XiaomiMiMoProvider(api_key="k", model="m", params={})
        client = FakeOpenAIClient([_chunk(content="x")])
        provider._get_client = lambda: client  # type: ignore[method-assign]

        await _collect(provider, include_reasoning=False)
        assert client.request["extra_body"]["thinking"] == {"type": "disabled"}

    async def test_from_row_uses_default_base_url(self):
        provider = XiaomiMiMoProvider.from_row(
            {"api_key": "sk-x", "model": "mimo-v2.6-flash", "base_url": ""},
            {}, ProviderConfig(),
        )
        assert provider.base_url == "https://api.xiaomimimo.com/v1"

    async def test_from_row_honors_base_url_override(self):
        provider = XiaomiMiMoProvider.from_row(
            {"api_key": "tp-x", "model": "m", "base_url": "https://token-plan-cn.xiaomimimo.com/v1"},
            {}, ProviderConfig(),
        )
        assert provider.base_url == "https://token-plan-cn.xiaomimimo.com/v1"

    async def test_fetch_models_sends_auth_headers(self, monkeypatch):
        captured = {}

        def handler(request):
            captured["headers"] = dict(request.headers)
            captured["url"] = str(request.url)
            return httpx.Response(200, json={"data": [{"id": "mimo-v2.6-pro"}]})

        _patch_httpx(monkeypatch, handler)
        provider = XiaomiMiMoProvider(api_key="sk-1", model="m", params={})
        models = await provider.fetch_models()
        assert [m["id"] for m in models] == ["mimo-v2.6-pro"]
        assert captured["headers"].get("authorization") == "Bearer sk-1"
        assert captured["url"] == "https://api.xiaomimimo.com/v1/models"


class _ConcreteProvider(BaseProvider):
    async def stream_complete(self, messages, **kwargs):
        yield {"type": "done"}


_PATCHED_CLIENTS = []


@pytest.fixture(autouse=True)
async def _close_patched_clients():
    yield
    while _PATCHED_CLIENTS:
        await _PATCHED_CLIENTS.pop().aclose()


def _patch_httpx(monkeypatch, handler):
    """Point the shared provider transport at a MockTransport for this test."""
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    _PATCHED_CLIENTS.append(client)
    monkeypatch.setattr("focus.providers.base.HTTP_CLIENT", client)


class TestBaseProvider:
    def test_build_headers(self):
        assert _ConcreteProvider("http://x", "", "m", {})._build_headers() == {
            "Content-Type": "application/json",
        }
        headers = _ConcreteProvider("http://x", "k", "m", {})._build_headers()
        assert headers["Authorization"] == "Bearer k"
        assert _ConcreteProvider("http://x", "  ", "m", {})._build_headers() == {
            "Content-Type": "application/json",
        }

    async def test_fetch_models_variants(self, monkeypatch):
        provider = _ConcreteProvider("http://example.com", "k", "m", {})

        payloads = iter([
            {"data": [{"id": "a"}]},
            [{"id": "b"}],
            {"unrelated": True},
        ])

        def handler(request):
            return httpx.Response(200, json=next(payloads))

        _patch_httpx(monkeypatch, handler)
        assert await provider.fetch_models() == [{"id": "a"}]
        assert await provider.fetch_models() == [{"id": "b"}]
        assert await provider.fetch_models() == []

    async def test_fetch_models_http_error(self, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(500))
        provider = _ConcreteProvider("http://example.com", "k", "m", {})
        with pytest.raises(httpx.HTTPStatusError):
            await provider.fetch_models()


class TestCreateProvider:
    def test_google_types(self, monkeypatch):
        from focus.providers import GoogleAIStudioProvider, GoogleVertexProvider

        monkeypatch.setattr("google.genai.Client", lambda **kw: ("client", kw))
        monkeypatch.setattr(
            "google.oauth2.service_account.Credentials.from_service_account_info",
            staticmethod(lambda info, scopes=None: "creds"),
        )
        monkeypatch.setattr("google.auth.default", lambda scopes=None: ("creds", "proj"))

        assert isinstance(
            create_provider({"type": "google_aistudio", "model": "m", "api_key": "", "base_url": "", "params_json": "{}"}),
            GoogleAIStudioProvider,
        )
        assert isinstance(
            create_provider({
                "type": "google_vertex", "model": "m", "api_key": "",
                "base_url": "",
                "config_json": json.dumps({"vertex_region": "us-central1", "vertex_project_id": "p"}),
            }),
            GoogleVertexProvider,
        )
        with pytest.raises(ValueError):
            # Vertex requires project/region in config
            create_provider({"type": "google_vertex", "model": "m", "api_key": "", "base_url": "", "params_json": "{}"})

    def test_default_openai_base_url(self):
        provider = create_provider({"type": "openai_compat", "model": "m", "api_key": "", "base_url": "", "params_json": "{}"})
        from focus.providers.openai_compat import DEFAULT_OPENAI_COMPAT_BASE_URL

        assert provider.base_url == DEFAULT_OPENAI_COMPAT_BASE_URL

    def test_corrupt_params_json(self):
        provider = create_provider({"type": "openai_compat", "model": "m", "api_key": "", "base_url": "http://x", "params_json": "{not json"})
        assert provider.params == {}

    def test_unknown_type(self):
        with pytest.raises(ValueError, match="Unknown provider type"):
            create_provider({"type": "nope", "model": "m", "api_key": "", "base_url": "", "params_json": "{}"})
