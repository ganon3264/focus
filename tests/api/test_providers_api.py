"""API tests for the provider router (focus/routers/providers.py).

fetch_models / endpoints / balance / modalities hit HTTP endpoints, which
are mocked with httpx.MockTransport (one patched shared transport).
Module-level TTL caches are cleared per test to keep tests independent.
"""

import json
from pathlib import Path

import aiosqlite
import httpx
import pytest


@pytest.fixture(autouse=True)
def _clear_provider_caches():
    import focus.providers.base as base_mod
    import focus.providers.nanogpt as ng_mod
    import focus.routers.providers as p

    for cache in (
        base_mod._model_catalogue_cache,
        ng_mod._providers_cache,
        p._balance_cache,
    ):
        cache._data.clear()
        cache._times.clear()


_PATCHED_CLIENTS = []


@pytest.fixture(autouse=True)
async def _close_patched_clients():
    yield
    while _PATCHED_CLIENTS:
        await _PATCHED_CLIENTS.pop().aclose()


def _patch_httpx(monkeypatch, handler):
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    _PATCHED_CLIENTS.append(client)
    monkeypatch.setattr("focus.providers.base.HTTP_CLIENT", client)


async def _make_provider(client, ptype="openai_compat", api_key=None, model="m"):
    body = {"name": "P", "type": ptype, "model": model}
    if api_key is not None:
        body["api_key"] = api_key
    resp = await client.post("/api/providers/", json=body)
    assert resp.status_code == 201
    return resp.json()["id"]


class TestFetchModels:
    async def test_fetch_and_sort(self, client, monkeypatch):
        def handler(request):
            return httpx.Response(200, json={"data": [
                {"id": "z-model", "name": "Zed"},
                {"id": "a-model", "name": "Alpha", "context_length": 8192, "pricing": {"prompt": "0.1"}},
            ]})

        _patch_httpx(monkeypatch, handler)
        resp = await client.post(
            "/api/providers/fetch_models",
            json={"type": "openai_compat", "base_url": "http://example.com", "api_key": "sk-x"},
        )
        assert resp.status_code == 200
        data = resp.json()["data"]
        assert [m["id"] for m in data] == ["a-model", "z-model"]
        assert data[0]["context_length"] == 8192
        assert data[0]["pricing"] == {"prompt": "0.1"}
        assert data[0]["supported_service_tiers"] == [], "absent tiers mean default tier only"

    async def test_per_million_pricing_is_normalized_to_per_token(self, client, monkeypatch):
        def handler(request):
            return httpx.Response(200, json={"data": [
                {
                    "id": "google/gemini-4",
                    "name": "Gemini 4",
                    "pricing": {
                        "prompt": 2,
                        "completion": 10,
                        "currency": "USD",
                        "unit": "per_million_tokens",
                    },
                },
                {"id": "per-token-model", "pricing": {"prompt": "0.000002", "completion": "0.00001"}},
            ]})

        _patch_httpx(monkeypatch, handler)
        resp = await client.post(
            "/api/providers/fetch_models",
            json={"type": "openai_compat", "base_url": "http://example.com", "api_key": "sk-nano"},
        )
        assert resp.status_code == 200
        by_id = {m["id"]: m for m in resp.json()["data"]}
        assert by_id["google/gemini-4"]["pricing"]["prompt"] == 0.000002
        assert by_id["google/gemini-4"]["pricing"]["completion"] == 0.00001
        assert by_id["google/gemini-4"]["pricing"]["unit"] == "per_million_tokens"
        # Already per-token: untouched.
        assert by_id["per-token-model"]["pricing"] == {"prompt": "0.000002", "completion": "0.00001"}

    async def test_cached_second_call(self, client, monkeypatch):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"data": [{"id": "m1"}]})

        _patch_httpx(monkeypatch, handler)
        body = {"type": "openai_compat", "base_url": "http://example.com", "api_key": "sk-same"}
        assert (await client.post("/api/providers/fetch_models", json=body)).status_code == 200
        assert (await client.post("/api/providers/fetch_models", json=body)).status_code == 200
        assert calls["n"] == 1

    async def test_refresh_bypasses_the_cache(self, client, monkeypatch):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"data": [{"id": f"m{calls['n']}"}]})

        _patch_httpx(monkeypatch, handler)
        body = {"type": "openai_compat", "base_url": "http://example.com", "api_key": "sk-same"}
        first = await client.post("/api/providers/fetch_models", json=body)
        second = await client.post("/api/providers/fetch_models", json={**body, "refresh": True})
        assert first.json()["data"][0]["id"] == "m1"
        assert second.json()["data"][0]["id"] == "m2"
        assert calls["n"] == 2

    async def test_nanogpt_picker_and_capabilities_share_one_fetch(self, client, monkeypatch):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"data": [{
                "id": "openai/gpt-5.5",
                "supported_service_tiers": ["flex", "fast"],
            }]})

        _patch_httpx(monkeypatch, handler)
        fetched = await client.post(
            "/api/providers/fetch_models",
            json={"type": "nanogpt", "api_key": "sk-one"},
        )
        assert fetched.status_code == 200
        tiers = await client.get(
            "/api/providers/nanogpt/capabilities", params={"model": "openai/gpt-5.5"},
        )
        assert tiers.json() == {"service_tiers": ["flex", "fast"]}
        assert calls["n"] == 1, "picker and capability lookup share the catalogue cache"

        await client.post(
            "/api/providers/fetch_models",
            json={"type": "nanogpt", "api_key": "sk-other"},
        )
        assert calls["n"] == 1, "public NanoGPT catalogue is independent of the key"

    async def test_api_key_from_provider_row(self, client, monkeypatch, tmp_test_dir):
        captured = {}

        def handler(request):
            captured["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json={"data": [{"id": "m1"}]})

        _patch_httpx(monkeypatch, handler)

        from pathlib import Path

        import aiosqlite

        db_path = Path(tmp_test_dir) / "test.db"
        async with aiosqlite.connect(db_path) as db:
            await db.execute("INSERT INTO secrets (name, value) VALUES (?, ?)", ("sk_store", "resolved-key"))
            await db.commit()

        provider_id = await _make_provider(client, api_key="SECRET:sk_store")
        resp = await client.post(
            "/api/providers/fetch_models",
            json={"type": "openai_compat", "provider_id": provider_id},
        )
        assert resp.status_code == 200
        assert captured["auth"] == "Bearer resolved-key"

    async def test_failure_returns_500(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(200, json={"data": []}))
        resp = await client.post(
            "/api/providers/fetch_models",
            json={"type": "unknown_type", "base_url": "http://example.com"},
        )
        assert resp.status_code == 500


class TestOpenRouterEndpoints:
    async def test_endpoints(self, client, monkeypatch):
        def handler(request):
            return httpx.Response(200, json={"data": {"endpoints": [{"id": 1}, {"id": 2}]}})

        _patch_httpx(monkeypatch, handler)
        resp = await client.get("/api/providers/openrouter/endpoints/some/model")
        assert resp.status_code == 200
        assert resp.json() == {"data": {"endpoints": [{"id": 1}, {"id": 2}]}}

    async def test_404_returns_empty(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(404))
        resp = await client.get("/api/providers/openrouter/endpoints/x")
        assert resp.json() == {"data": {"endpoints": []}}

    async def test_error_500(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(500))
        resp = await client.get("/api/providers/openrouter/endpoints/x")
        assert resp.status_code == 500


class TestSecrets:
    async def test_roundtrip_preview_and_delete(self, client, tmp_test_dir):
        resp = await client.post("/api/providers/secrets", json={"name": "long_key", "value": "abcdefghijklmnopqrstuvwxyz"})
        assert resp.json() == {"ok": True}
        resp = await client.post("/api/providers/secrets", json={"name": "short", "value": "tiny"})
        assert resp.status_code == 200

        data = (await client.get("/api/providers/secrets")).json()["data"]
        by_name = {s["name"]: s["preview"] for s in data}
        assert by_name["long_key"] == "abcd...wxyz"
        assert by_name["short"] == "***"

        assert (await client.delete("/api/providers/secrets/long_key")).status_code == 204
        data = (await client.get("/api/providers/secrets")).json()["data"]
        assert [s["name"] for s in data] == ["short"]


class TestProviderDetail:
    async def test_get_with_empty_api_key(self, client):
        pid = await _make_provider(client)
        data = (await client.get(f"/api/providers/{pid}")).json()
        assert data["api_key"] == ""

    async def test_update_params_and_empty_api_key(self, client, tmp_test_dir):
        db_path = Path(tmp_test_dir) / "test.db"
        pid = await _make_provider(client, api_key="sk-old")
        resp = await client.patch(f"/api/providers/{pid}", json={"params": {"top_p": 0.5}, "name": "Renamed"})
        assert resp.json() == {"ok": True}

        data = (await client.get(f"/api/providers/{pid}")).json()
        assert data["name"] == "Renamed"
        assert json.loads(data["params_json"]) == {"top_p": 0.5}

        await client.patch(f"/api/providers/{pid}", json={"api_key": ""})
        resp = await client.get(f"/api/providers/{pid}")
        assert resp.json()["api_key"] == "__HIDDEN__", "empty api_key update must be a no-op"
        async with aiosqlite.connect(db_path) as db:
            cur = await db.execute("SELECT api_key FROM providers WHERE id = ?", (pid,))
            assert (await cur.fetchone())[0] == "sk-old"

        assert (await client.patch(f"/api/providers/{pid}", json={})).json() == {"ok": True}

    async def test_type_change_reaches_the_row(self, client, tmp_test_dir):
        pid = await _make_provider(client, ptype="openrouter", model="anthropic/claude")
        resp = await client.patch(f"/api/providers/{pid}", json={"type": "nanogpt"})
        assert resp.status_code == 200

        data = (await client.get(f"/api/providers/{pid}")).json()
        assert data["type"] == "nanogpt"

    async def test_type_change_of_the_active_provider_updates_selection(self, client):
        pid = await _make_provider(client, ptype="openrouter", model="anthropic/claude")
        await client.put("/api/settings/active-provider", json={"provider_id": pid, "provider_type": "openrouter"})

        await client.patch(f"/api/providers/{pid}", json={"type": "nanogpt"})

        active = (await client.get("/api/settings/active-provider")).json()
        assert active.get("provider_type") == "nanogpt"

    async def test_type_change_of_an_inactive_provider_leaves_selection_alone(self, client):
        active_pid = await _make_provider(client, ptype="openrouter", model="anthropic/claude")
        other_pid = await _make_provider(client, ptype="openai_compat")
        await client.put("/api/settings/active-provider", json={"provider_id": active_pid, "provider_type": "openrouter"})

        await client.patch(f"/api/providers/{other_pid}", json={"type": "nanogpt"})

        active = (await client.get("/api/settings/active-provider")).json()
        assert active.get("provider_id") == active_pid
        assert active.get("provider_type") == "openrouter"

    async def test_unknown_type_is_rejected(self, client):
        pid = await _make_provider(client)
        resp = await client.patch(f"/api/providers/{pid}", json={"type": "not_a_type"})
        assert resp.status_code == 422
        assert (await client.get(f"/api/providers/{pid}")).json()["type"] == "openai_compat"


async def _make_multikey_provider(client, tmp_test_dir, active=None):
    """Create a provider whose config holds two SECRET refs."""
    db_path = Path(tmp_test_dir) / "test.db"
    async with aiosqlite.connect(db_path) as db:
        await db.execute("INSERT INTO secrets (name, value) VALUES (?, ?)", ("k1", "key-one"))
        await db.execute("INSERT INTO secrets (name, value) VALUES (?, ?)", ("k2", "key-two"))
        await db.commit()
    pid = await _make_provider(client, api_key="SECRET:k1")
    config = {"api_keys": ["SECRET:k1", "SECRET:k2"]}
    if active:
        config["active_key"] = active
    resp = await client.patch(f"/api/providers/{pid}", json={"config": config})
    assert resp.status_code == 200
    return pid


class TestActiveKey:
    async def test_switch_persists(self, client, tmp_test_dir):
        pid = await _make_multikey_provider(client, tmp_test_dir)
        resp = await client.post(f"/api/providers/{pid}/active-key", json={"key": "SECRET:k2"})
        assert resp.status_code == 200
        assert resp.json() == {"ok": True, "active_key": "SECRET:k2"}

        data = (await client.get(f"/api/providers/{pid}")).json()
        assert json.loads(data["config_json"])["active_key"] == "SECRET:k2"

    async def test_rejects_unknown_key(self, client, tmp_test_dir):
        pid = await _make_multikey_provider(client, tmp_test_dir)
        resp = await client.post(f"/api/providers/{pid}/active-key", json={"key": "SECRET:nope"})
        assert resp.status_code == 404

    async def test_unknown_provider(self, client):
        resp = await client.post("/api/providers/nope/active-key", json={"key": "SECRET:k1"})
        assert resp.status_code == 404

    async def test_does_not_stop_active_generation(self, client, tmp_test_dir):
        pid = await _make_multikey_provider(client, tmp_test_dir)

        import asyncio

        from focus.generation import registry

        event = asyncio.Event()
        record = registry.register_generation("msg-1", "chat-1", event, provider_id=pid)
        try:
            resp = await client.post(f"/api/providers/{pid}/active-key", json={"key": "SECRET:k2"})
            assert resp.status_code == 200
            assert not event.is_set(), "a key switch must not abort in-flight generations"
        finally:
            event.set()
            registry.unregister_generation("msg-1", record)

    async def test_fetch_models_uses_active_key(self, client, monkeypatch, tmp_test_dir):
        captured = {}

        def handler(request):
            captured["auth"] = request.headers.get("authorization")
            return httpx.Response(200, json={"data": [{"id": "m1"}]})

        _patch_httpx(monkeypatch, handler)
        pid = await _make_multikey_provider(client, tmp_test_dir)
        await client.post(f"/api/providers/{pid}/active-key", json={"key": "SECRET:k2"})

        resp = await client.post(
            "/api/providers/fetch_models",
            json={"type": "openai_compat", "provider_id": pid},
        )
        assert resp.status_code == 200
        assert captured["auth"] == "Bearer key-two"


class TestBalance:
    async def test_openrouter_balance_and_cache(self, client, monkeypatch):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"data": {"total_credits": 100, "total_usage": 30}})

        _patch_httpx(monkeypatch, handler)
        pid = await _make_provider(client, ptype="openrouter", api_key="sk-bal")

        resp = await client.get(f"/api/providers/{pid}/balance")
        assert resp.json() == {"balances": [{"amount": 70, "currency": "USD"}]}
        await client.get(f"/api/providers/{pid}/balance")
        assert calls["n"] == 1, "balance must be cached for 60s"

    async def test_openrouter_401_empty_balances(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(401))
        pid = await _make_provider(client, ptype="openrouter", api_key="k")
        resp = await client.get(f"/api/providers/{pid}/balance")
        assert resp.json() == {"balances": []}

    async def test_transport_failure_degrades_to_empty(self, client, monkeypatch):
        def handler(request):
            raise httpx.ConnectTimeout("no route")

        _patch_httpx(monkeypatch, handler)
        pid = await _make_provider(client, ptype="openrouter", api_key="k")
        resp = await client.get(f"/api/providers/{pid}/balance")
        assert resp.status_code == 200
        assert resp.json() == {"balances": []}

    async def test_reshaped_payload_degrades_to_empty(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(200, json={"unexpected": True}))
        pid = await _make_provider(client, ptype="openrouter", api_key="k")
        resp = await client.get(f"/api/providers/{pid}/balance")
        assert resp.status_code == 200
        assert resp.json() == {"balances": []}

    async def test_deepseek_balance_infos(self, client, monkeypatch):
        def handler(request):
            return httpx.Response(200, json={"balance_infos": [
                {"total_balance": "12.5", "currency": "CNY"},
                {"total_balance": "3.0", "currency": "CNY"},
            ]})

        _patch_httpx(monkeypatch, handler)
        pid = await _make_provider(client, ptype="deepseek", api_key="k")
        resp = await client.get(f"/api/providers/{pid}/balance")
        assert resp.json() == {"balances": [
            {"amount": 12.5, "currency": "CNY"},
            {"amount": 3.0, "currency": "CNY"},
        ]}

    async def test_no_key_returns_unavailable_without_request(self, client, monkeypatch):
        def handler(request):
            raise AssertionError("balance must not hit the network without a key")

        _patch_httpx(monkeypatch, handler)
        pid = await _make_provider(client, ptype="openrouter")
        resp = await client.get(f"/api/providers/{pid}/balance")
        assert resp.status_code == 200
        assert resp.json() == {"balances": []}

    async def test_unsupported_type_400(self, client):
        pid = await _make_provider(client)
        assert (await client.get(f"/api/providers/{pid}/balance")).status_code == 400

    async def test_provider_not_found(self, client):
        assert (await client.get("/api/providers/nope/balance")).status_code == 404


class TestModelModalities:
    async def test_modalities_lookup_and_cache(self, client, monkeypatch):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            return httpx.Response(200, json={"data": [
                {"id": "other/model", "architecture": {"input_modalities": ["text"]}},
                {"id": "my/model", "architecture": {"input_modalities": ["text", "image"]},
                 "supported_parameters": ["top_p", "temperature"]},
            ]})

        _patch_httpx(monkeypatch, handler)

        fetched = await client.post(
            "/api/providers/fetch_models",
            json={"type": "openrouter", "api_key": "k"},
        )
        assert fetched.status_code == 200

        from focus.providers import OpenRouterProvider

        provider = OpenRouterProvider(api_key="k", model="my/model", params={})
        assert await provider.supported_modalities("my/model") == ["text", "image"]
        assert await provider.supported_parameters("my/model") == ["top_p", "temperature"]
        assert await provider.supported_modalities("my/model") == ["text", "image"]
        assert await provider.supported_parameters("my/model") == ["top_p", "temperature"]

        resp = await client.get("/api/providers/openrouter/capabilities", params={"model": "my/model"})
        assert resp.status_code == 200
        assert resp.json() == {
            "supported_parameters": ["top_p", "temperature"],
            "input_modalities": ["text", "image"],
        }
        assert calls["n"] == 1, "capability endpoint reuses the cached model list"

    async def test_unknown_model_returns_none(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(200, json={"data": []}))

        from focus.providers import OpenRouterProvider

        provider = OpenRouterProvider(api_key="k", model="nope", params={})
        assert await provider.supported_modalities("nope") is None
        assert await provider.supported_parameters("nope") is None


class TestNanoGPTServiceTiers:
    async def test_tiers_from_the_detailed_catalogue(self, client, monkeypatch):
        calls = {"n": 0}

        def handler(request):
            calls["n"] += 1
            assert "detailed=true" in str(request.url)
            return httpx.Response(200, json={"data": [
                {"id": "google/gemini-4-carbon", "supported_service_tiers": ["flex"]},
                {"id": "openai/gpt-5.5", "supported_service_tiers": ["flex", "fast", "priority"]},
            ]})

        _patch_httpx(monkeypatch, handler)

        resp = await client.get(
            "/api/providers/nanogpt/capabilities", params={"model": "openai/gpt-5.5"},
        )
        assert resp.status_code == 200
        assert resp.json() == {"service_tiers": ["flex", "fast", "priority"]}

        resp = await client.get(
            "/api/providers/nanogpt/capabilities", params={"model": "google/gemini-4-carbon"},
        )
        assert resp.json() == {"service_tiers": ["flex"]}
        assert calls["n"] == 1, "both lookups share the cached catalogue"

    async def test_unknown_model_reports_none(self, client, monkeypatch):
        _patch_httpx(monkeypatch, lambda r: httpx.Response(200, json={"data": []}))
        resp = await client.get("/api/providers/nanogpt/capabilities", params={"model": "nope"})
        assert resp.json() == {"service_tiers": None}
