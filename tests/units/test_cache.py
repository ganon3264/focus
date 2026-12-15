import asyncio

import pytest

from focus.core.cache import TTLCache


class TestTTLCache:
    async def test_get_miss_returns_none(self):
        cache = TTLCache()
        assert await cache.get("k") is None

    async def test_set_and_get(self):
        cache = TTLCache()
        await cache.set("k", "v")
        assert await cache.get("k") == "v"

    async def test_expiry(self, monkeypatch):
        import time as time_mod

        real_monotonic = time_mod.monotonic
        cache = TTLCache(ttl=10)
        await cache.set("k", "v")
        monkeypatch.setattr(time_mod, "monotonic", lambda: real_monotonic() + 11)
        assert await cache.get("k") is None

    async def test_get_or_refresh_caches(self):
        calls = []

        async def factory():
            calls.append(1)
            return "fresh"

        cache = TTLCache()
        assert await cache.get_or_refresh("k", factory) == "fresh"
        assert await cache.get_or_refresh("k", factory) == "fresh"
        assert len(calls) == 1

    async def test_get_or_refresh_null_factory_not_cached(self):
        cache = TTLCache()

        async def factory():
            return None

        assert await cache.get_or_refresh("k", factory) is None
        assert await cache.get("k") is None

    async def test_concurrent_callers_share_one_fetch(self):
        cache = TTLCache()
        release = asyncio.Event()
        calls = []

        async def factory():
            calls.append(1)
            await release.wait()
            return "value"

        first = asyncio.create_task(cache.get_or_refresh("k", factory))
        second = asyncio.create_task(cache.get_or_refresh("k", factory))
        await asyncio.sleep(0)
        release.set()
        assert await first == "value"
        assert await second == "value"
        assert len(calls) == 1

    async def test_refresh_ignores_a_fresh_entry(self):
        cache = TTLCache()
        calls = []

        async def factory():
            calls.append(1)
            return len(calls)

        await cache.get_or_refresh("k", factory)
        assert await cache.get_or_refresh("k", factory) == 1
        assert await cache.refresh("k", factory) == 2
        assert len(calls) == 2

    async def test_first_fill_failure_raises_by_default(self):
        cache = TTLCache()

        async def factory():
            raise RuntimeError("upstream down")

        with pytest.raises(RuntimeError):
            await cache.get_stale_while_refresh("k", factory)

    async def test_first_fill_failure_can_mean_no_value(self):
        cache = TTLCache()

        async def factory():
            raise RuntimeError("upstream down")

        assert await cache.get_stale_while_refresh("k", factory, swallow_errors=True) is None
        assert await cache.get("k") is None

    async def test_stale_value_is_served_while_the_refresh_runs(self, monkeypatch):
        import time as time_mod

        real_monotonic = time_mod.monotonic
        cache = TTLCache(ttl=10)
        await cache.set("k", "old")
        monkeypatch.setattr(time_mod, "monotonic", lambda: real_monotonic() + 11)
        release = asyncio.Event()

        async def factory():
            await release.wait()
            return "new"

        assert await cache.get_stale_while_refresh("k", factory) == "old"
        release.set()
        await asyncio.sleep(0)
        assert await cache.get_stale_while_refresh("k", factory) == "new"
