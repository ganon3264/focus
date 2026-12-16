import asyncio
import logging
import time

logger = logging.getLogger("focus.cache")

DEFAULT_CACHE_TTL = 300


class TTLCache:
    """Async-safe TTL cache with dict semantics.

    Access patterns:
      get(key) / set(key, value)  — standard read-through (returns None on miss/expiry)
      get_or_refresh(key, factory) — wait for a fresh value; one in-flight fetch per key
      refresh(key, factory) — bypass TTL and replace the cached value
      get_stale_while_refresh(key, factory) — the previous value once it has gone
                                     stale, with one fetch running behind it
    """

    def __init__(self, ttl: int = DEFAULT_CACHE_TTL):
        self._data: dict[str, object] = {}
        self._times: dict[str, float] = {}
        self._loop = None
        self._lock: asyncio.Lock | None = None
        self._inflight: dict[str, asyncio.Task] = {}
        self._generation: dict[str, int] = {}
        self._ttl = ttl

    def _get_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._loop is not loop:
            self._loop = loop
            self._lock = asyncio.Lock()
            self._inflight = {}
        return self._lock

    async def get(self, key: str):
        """Return cached value if fresh, else None."""
        async with self._get_lock():
            ts = self._times.get(key, 0.0)
            if key in self._data and time.monotonic() - ts < self._ttl:
                return self._data[key]
            return None

    async def set(self, key: str, value):
        """Store value with current timestamp."""
        async with self._get_lock():
            self._data[key] = value
            self._times[key] = time.monotonic()

    async def get_or_refresh(self, key: str, factory):
        """Return fresh value or wait for one shared factory() fetch."""
        cached = await self.get(key)
        if cached is not None:
            return cached
        task = await self._start_fetch(key, factory, background=False)
        return await asyncio.shield(task)

    async def refresh(self, key: str, factory):
        """Fetch a fresh value even if the cached entry is still fresh."""
        task = await self._start_fetch(key, factory, background=False, replace=True)
        return await asyncio.shield(task)

    async def get_stale_while_refresh(self, key: str, factory, *, swallow_errors: bool = False):
        """Fresh value, else the stale one with the fetch running behind it.

        For callers that cannot wait on network IO — a model catalogue lookup
        inside a generation, where an expired entry used to cost seconds. The
        only call that waits is one for a key that was never filled.

        ``swallow_errors`` decides what a failed first fill means: raise (the
        caller needs the data) or ``None`` (the data only refines a decision).
        """
        cached = await self.get(key)
        if cached is not None:
            return cached
        async with self._get_lock():
            stale = self._data.get(key)
        if stale is None:
            try:
                task = await self._start_fetch(key, factory, background=False)
                return await asyncio.shield(task)
            except Exception as e:
                if not swallow_errors:
                    raise
                logger.warning("Initial fetch for %r failed: %s", key, e)
                return None
        await self._start_fetch(key, factory, background=True)
        return stale

    async def _start_fetch(self, key: str, factory, *, background: bool, replace: bool = False) -> asyncio.Task:
        async with self._get_lock():
            task = self._inflight.get(key)
            if task is not None and not replace:
                return task
            generation = self._generation.get(key, 0) + 1
            self._generation[key] = generation
            task = asyncio.create_task(self._run_fetch(key, factory, generation))
            self._inflight[key] = task

            def _finished(done, task_key=key, is_background=background):
                if self._inflight.get(task_key) is done:
                    self._inflight.pop(task_key, None)
                if not done.cancelled():
                    exc = done.exception()
                    if exc is not None and is_background:
                        logger.warning("Background refresh of %r failed: %s", task_key, exc)

            task.add_done_callback(_finished)
            return task

    async def _run_fetch(self, key: str, factory, generation: int):
        value = await factory()
        if value is not None and self._generation.get(key) == generation:
            await self.set(key, value)
        return value
