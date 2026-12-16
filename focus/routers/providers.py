import json

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

import focus.crud as crud
import focus.db as db
from focus.core.cache import TTLCache
from focus.core.database import get_db
from focus.core.logger import get_logger
from focus.core.models import ProviderCreate, ProviderType
from focus.db.providers import resolve_secret_key, secret_preview
from focus.providers import create_provider as provider_factory
from focus.providers.base import shared_client

router = APIRouter()
logger = get_logger("routers.providers")


@router.post("/", status_code=201)
@router.post("", status_code=201)
async def create_provider(body: ProviderCreate, _db=Depends(get_db)):
    provider_id = await db.create_provider(
        _db, body.name, body.type, body.base_url, body.api_key, body.model, body.params, body.config,
    )
    await _db.commit()
    return {"id": provider_id}


def _mask_provider(d: dict) -> dict:
    ak = d.get("api_key") or ""
    if ak and not ak.startswith("SECRET:"):
        d["api_key"] = "__HIDDEN__"
    elif not ak:
        d["api_key"] = ""
    raw_config = d.get("config_json")
    if raw_config:
        try:
            config = json.loads(raw_config)
        except (TypeError, ValueError):
            config = None
        if isinstance(config, dict):
            changed = False
            if isinstance(config.get("api_keys"), list):
                masked = [
                    "__HIDDEN__" if isinstance(ref, str) and ref and not ref.startswith("SECRET:")
                    else ref
                    for ref in config["api_keys"]
                ]
                if masked != config["api_keys"]:
                    config["api_keys"] = masked
                    changed = True
            active = config.get("active_key")
            if isinstance(active, str) and active and not active.startswith("SECRET:"):
                config["active_key"] = "__HIDDEN__"
                changed = True
            if changed:
                d["config_json"] = json.dumps(config)
    return d


@router.get("/")
@router.get("")
async def list_providers(_db=Depends(get_db)):
    async with _db.execute(
        "SELECT id, name, type, base_url, api_key, model, params_json, config_json, created_at FROM providers ORDER BY name"
    ) as cur:
        return [_mask_provider(dict(r)) for r in await cur.fetchall()]


_balance_cache = TTLCache(ttl=60)

_PER_TOKEN_KEYS = ("prompt", "completion")


def _pricing_per_token(pricing):
    """Normalize a catalogue's pricing onto the per-token scale the picker uses.

    OpenRouter quotes per token (``0.000002``), NanoGPT quotes per million
    (``2``). The model list multiplies by 1e6, so everything has to arrive on
    the per-token scale or the multiplier silently inflates it.
    """
    if not isinstance(pricing, dict) or pricing.get("unit") != "per_million_tokens":
        return pricing
    out = dict(pricing)
    for key in _PER_TOKEN_KEYS:
        try:
            out[key] = float(pricing[key]) / 1_000_000
        except (KeyError, TypeError, ValueError):
            continue
    return out


class FetchModelsRequest(BaseModel):
    type: str
    base_url: str | None = None
    api_key: str | None = None
    params: dict = {}
    config: dict = {}
    provider_id: str | None = None
    refresh: bool = False


class SecretUpdate(BaseModel):
    name: str
    value: str


class ActiveKeyUpdate(BaseModel):
    key: str


# ── Literal-path routes (must register BEFORE /{provider_id}) ──

@router.post("/fetch_models")
async def fetch_models(body: FetchModelsRequest, _db=Depends(get_db)):
    """Fetch available models from a provider, reusing its cached catalogue."""
    api_key = await resolve_secret_key(_db, body.api_key or "")

    if not api_key and body.provider_id:
        async with _db.execute("SELECT * FROM providers WHERE id = ?", (body.provider_id,)) as cur:
            row = await cur.fetchone()
            if row:
                api_key = await db.resolve_active_api_key(_db, dict(row))

    try:
        prov_dict = {
            "type": body.type,
            "base_url": body.base_url,
            "api_key": api_key,
            "model": "dummy",
            "params_json": json.dumps(body.params),
            "config_json": json.dumps(body.config),
        }

        provider = provider_factory(prov_dict)
        models = await provider.cached_models(refresh=body.refresh) or []

        simplified_models = []
        for m in models:
            if isinstance(m, dict) and "id" in m:
                simplified_models.append(
                    {
                        "id": m["id"],
                        "name": m.get("name", m["id"]),
                        "context_length": m.get("context_length", None),
                        "pricing": _pricing_per_token(m.get("pricing")),
                        "architecture": m.get("architecture", None),
                        "supported_service_tiers": m.get("supported_service_tiers") or [],
                    }
                )

        simplified_models.sort(key=lambda x: x["name"].lower() if x["name"] else x["id"].lower())
        return {"data": simplified_models}

    except Exception as e:
        logger.exception("Failed to fetch models from standard provider")
        raise HTTPException(500, f"Failed to fetch models: {str(e)}")


async def _fetch_or_endpoints(model: str) -> list:
    """Fetch OpenRouter endpoints for a model. Returns list of endpoint dicts."""
    resp = await shared_client().get(
        f"https://openrouter.ai/api/v1/models/{model}/endpoints",
        timeout=10,
    )
    if resp.status_code == 404:
        return []
    resp.raise_for_status()
    return resp.json().get("data", {}).get("endpoints", [])


@router.get("/openrouter/endpoints/{model:path}")
async def get_openrouter_endpoints(model: str):
    try:
        endpoints = await _fetch_or_endpoints(model)
        return {"data": {"endpoints": endpoints}}
    except Exception as e:
        logger.exception("Failed to fetch openrouter endpoints for model %s", model)
        raise HTTPException(500, f"Failed to fetch endpoints: {str(e)}")


@router.get("/openrouter/capabilities")
async def get_openrouter_capabilities(model: str):
    """Per-model capability metadata for the sampler UI."""
    from focus.providers import OpenRouterProvider

    provider = OpenRouterProvider(api_key="", model=model, params={})
    return {
        "supported_parameters": await provider.supported_parameters(model),
        "input_modalities": await provider.supported_modalities(model),
    }


@router.get("/nanogpt/providers")
async def get_nanogpt_providers(model: str):
    """Pinnable upstream hosts for *model*, as ``{value,label}`` picker options.

    A model that routes automatically yields no options and a ``message`` saying
    so, which is a fact the UI renders — not an error.
    """
    from focus.providers import NanoGPTProvider

    provider = NanoGPTProvider(api_key="", model=model, params={})
    try:
        routes = await provider.model_routes(model)
    except Exception as e:
        logger.exception("Failed to fetch NanoGPT providers for model %s", model)
        raise HTTPException(500, f"Failed to fetch providers: {str(e)}")
    return {
        "data": [{"value": o["id"], "label": o["label"]} for o in routes["options"]],
        "supports_selection": routes["supports_selection"],
        "message": routes["message"],
    }


@router.get("/nanogpt/capabilities")
async def get_nanogpt_capabilities(model: str):
    """Capacity tiers *model* is sold at, straight from the detailed catalogue.

    Tier support is model-specific, so the picker can only offer what the
    selected model actually serves; an empty list means default tier only.
    """
    from focus.providers import NanoGPTProvider

    provider = NanoGPTProvider(api_key="", model=model, params={})
    return {"service_tiers": await provider.supported_service_tiers(model)}


@router.post("/secrets")
async def update_secret(body: SecretUpdate, _db=Depends(get_db)):
    await db.upsert_secret(_db, body.name, body.value)
    await _db.commit()
    return {"ok": True}


@router.get("/secrets")
async def list_secrets(_db=Depends(get_db)):
    async with _db.execute("SELECT name, value FROM secrets ORDER BY name") as cur:
        out = []
        for r in await cur.fetchall():
            out.append({"name": r["name"], "preview": secret_preview(r["value"])})
        return {"data": out}


@router.delete("/secrets/{name}", status_code=204)
async def delete_secret(name: str, _db=Depends(get_db)):
    await db.delete_secret(_db, name)
    await _db.commit()
    return {"ok": True}


# ── Parameterised routes (provider_id-based) ──

@router.get("/{provider_id}")
async def get_provider(provider_id: str, _db=Depends(get_db)):
    async with _db.execute(
        "SELECT id, name, type, base_url, api_key, model, params_json, config_json, created_at FROM providers WHERE id = ?",
        (provider_id,),
    ) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Provider not found")
    return _mask_provider(dict(row))


@router.post("/{provider_id}/active-key")
async def set_provider_active_key(provider_id: str, body: ActiveKeyUpdate, _db=Depends(get_db)):
    """Switch which key a multi-key provider uses.

    Deliberately does not stop in-flight generations: a request already on the
    wire keeps its key and finishes, and the switch applies to the next one.
    """
    if not await db.set_active_key(_db, provider_id, body.key):
        raise HTTPException(404, "Provider or key not found")
    await _db.commit()
    return {"ok": True, "active_key": body.key}


@router.patch("/{provider_id}")
async def update_provider(
    provider_id: str,
    body: dict,
    _db=Depends(get_db),
):
    updates = {k: v for k, v in body.items() if k in {"name", "type", "base_url", "api_key", "model"}}

    if "api_key" in updates and not updates["api_key"]:
        del updates["api_key"]

    if "type" in updates:
        raw_type = updates.pop("type")
        if not raw_type:
            raise HTTPException(422, "A provider needs a type")
        try:
            updates["type"] = ProviderType(raw_type).value
        except ValueError:
            raise HTTPException(422, f"Unknown provider type: {raw_type}") from None

    if "params" in body:
        updates["params_json"] = json.dumps(body["params"])
    if "config" in body:
        updates["config_json"] = json.dumps(body["config"])
    if not updates:
        return {"ok": True}

    await db.update_provider(_db, provider_id, updates)

    # The active provider's type is mirrored into settings, which is what the
    # page render and the sampler read before any provider row is loaded.
    if "type" in updates:
        active = await crud.get_active_provider(_db)
        if active.get("provider_id") == provider_id:
            await db.upsert_setting(_db, "active_provider_type", updates["type"])

    await _db.commit()

    # The active provider object is baked into any in-flight request; stop
    # generations still bound to it when the change affects the request so they
    # can't keep retrying with the old key/model/params.
    if {"type", "base_url", "api_key", "model", "params_json", "config_json"} & updates.keys():
        from focus.routers.stream import stop_generations_for_provider

        stop_generations_for_provider(provider_id)
    return {"ok": True}


@router.delete("/{provider_id}", status_code=204)
async def delete_provider(provider_id: str, _db=Depends(get_db)):
    await db.delete_provider(_db, provider_id)
    await _db.commit()
    from focus.routers.stream import stop_generations_for_provider

    stop_generations_for_provider(provider_id)


BALANCE_CONFIG = {
    "openrouter": {
        "url": "https://openrouter.ai/api/v1/credits",
        "parse": lambda data: {
            "balances": [{
                "amount": data["data"]["total_credits"] - data["data"]["total_usage"],
                "currency": "USD",
            }]
        },
    },
    "nanogpt": {
        "url": "https://api.nano-gpt.com/api/check-balance",
        "method": "POST",
        "headers": lambda key: {"x-api-key": key},
        "parse": lambda data: {
            "balances": [{
                "amount": float(data.get("usd_spendable_balance") or data.get("usd_balance") or 0),
                "currency": "USD",
            }]
        },
    },
    "deepseek": {
        "url": "https://api.deepseek.com/user/balance",
        "parse": lambda data: {
            "balances": [
                {"amount": float(i["total_balance"]), "currency": i["currency"]}
                for i in (data.get("balance_infos") or [])
            ]
        },
    },
    "moonshot": {
        "url": "https://api.moonshot.ai/v1/users/me/balance",
        "parse": lambda data: {
            "balances": [{
                "amount": data["data"]["available_balance"],
                "currency": "USD",
            }]
        },
    },
}


@router.get("/{provider_id}/balance")
async def get_provider_balance(provider_id: str, _db=Depends(get_db)):
    async with _db.execute("SELECT * FROM providers WHERE id = ?", (provider_id,)) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Provider not found")

    d = dict(row)
    cfg = BALANCE_CONFIG.get(d["type"])
    if not cfg:
        raise HTTPException(400, f"Balance not supported for provider type: {d['type']}")

    api_key = (await db.resolve_active_api_key(_db, d)).strip()
    if not api_key:
        return {"balances": []}
    cache_key = f"{d['type']}_{hash(api_key)}"

    async def _fetch():
        headers = cfg.get("headers")
        headers = headers(api_key) if headers else {"Authorization": f"Bearer {api_key}"}
        try:
            resp = await shared_client().request(
                cfg.get("method", "GET"),
                cfg["url"],
                headers=headers,
                timeout=httpx.Timeout(6.0, connect=4.0),
            )
            if resp.status_code == 401:
                return {"balances": []}
            resp.raise_for_status()
            return cfg["parse"](resp.json())
        except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
            # A balance readout is decoration: an unreachable or reshaped
            # upstream must render as "unavailable", never as a 500.
            logger.warning("Balance fetch failed for %s: %s", d["type"], e)
            return {"balances": []}

    return await _balance_cache.get_or_refresh(cache_key, _fetch)
