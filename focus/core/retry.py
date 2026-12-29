"""Retry policy for provider requests.

Decision logic, error shaping and the shared stop-aware await/sleep primitives.
The retry *loop* lives in ``focus/generation/`` because it has to interleave
with SSE event yielding and per-tool-iteration state.
"""

from __future__ import annotations

import asyncio
import logging
import random
import re
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any

logger = logging.getLogger("focus.retry")

_RATE_LIMIT_STATUSES = frozenset({429})

# Failure classes with no HTTP status code. ``on_timeout`` covers both real
# timeouts and connection-level failures, so both sets share one tuple.
_TIMEOUT_HINTS = (
    "timeout",
    "timed out",
    "deadline exceeded",
    "deadlineexceeded",
    "apitimeouterror",
    "connecterror",
    "connectionerror",
    "connection reset",
    "connection aborted",
    "connection refused",
    "apiconnectionerror",
    "remoteprotocolerror",
    "serverdisconnectederror",
    "networkerror",
    "incomplete chunked read",
    "temporarily unavailable",
)

_RETRY_AFTER_PATTERNS = (
    re.compile(r"retry in ([0-9.]+)\s*s", re.IGNORECASE),
    re.compile(r"retry[_ ]?after[\"'\s:]+([0-9.]+)\s*s", re.IGNORECASE),
    re.compile(r"try again in ([0-9.]+)\s*s", re.IGNORECASE),
)


@dataclass(frozen=True)
class Classification:
    """How a provider exception should be treated.

    ``kind`` is one of ``rate_limit``, ``server``, ``timeout``, ``auth``,
    ``bad_request``, ``payment``, ``unknown``. Explicit user-supplied status
    codes are matched separately and can extend the retry set with no denylist.
    """

    kind: str
    status: int | None = None
    retry_after: float | None = None


@dataclass
class RetryConfig:
    enabled: bool = True
    max_retries: int = 5
    base_delay: float = 2.0
    max_delay: float = 20.0
    on_rate_limit: bool = False
    on_server_error: bool = True
    on_timeout: bool = True
    extra_statuses: tuple[int, ...] = field(default_factory=tuple)
    # Not user-exposed: safety rails against retry loops outliving a generation.
    hard_cap: float = 120.0
    total_budget: float = 180.0

    @classmethod
    def from_config(cls, config: dict[str, Any] | None) -> RetryConfig:
        """Build a retry policy from a provider's ``config`` dict.

        A missing or malformed ``config["retry"]`` yields all defaults, so
        providers created before this feature (and absent keys generally) keep
        working and inherit future default changes.
        """
        raw = (config or {}).get("retry")
        if not isinstance(raw, dict):
            return cls()
        defaults = cls()
        return cls(
            enabled=_as_bool(raw.get("enabled"), defaults.enabled),
            max_retries=_clamp_int(raw.get("max_retries"), defaults.max_retries, 0, 10),
            base_delay=_clamp_float(raw.get("base_delay"), defaults.base_delay, 0.0, 60.0),
            max_delay=_clamp_float(raw.get("max_delay"), defaults.max_delay, 0.0, 300.0),
            on_rate_limit=_as_bool(raw.get("on_rate_limit"), defaults.on_rate_limit),
            on_server_error=_as_bool(raw.get("on_server_error"), defaults.on_server_error),
            on_timeout=_as_bool(raw.get("on_timeout"), defaults.on_timeout),
            extra_statuses=coerce_statuses(raw.get("extra_statuses")),
        )


def _as_bool(value: Any, default: bool) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("1", "true", "yes", "on")
    if value is None:
        return default
    return bool(value)


def _clamp_int(value: Any, default: int, lo: int, hi: int) -> int:
    try:
        n = int(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def _clamp_float(value: Any, default: float, lo: float, hi: float) -> float:
    try:
        n = float(value)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def coerce_statuses(value: Any) -> tuple[int, ...]:
    """Normalize a status-code selection to a sorted tuple of valid ints.

    Accepts a list/tuple/set or a comma/space-separated string. Invalid and
    out-of-range tokens are dropped rather than raising.
    """
    if value is None:
        return ()
    if isinstance(value, str):
        tokens: list[Any] = re.split(r"[,\s]+", value)
    elif isinstance(value, (list, tuple, set)):
        tokens = list(value)
    else:
        tokens = [value]
    out: set[int] = set()
    for tok in tokens:
        if tok is None or tok == "":
            continue
        try:
            code = int(tok)
        except (TypeError, ValueError):
            continue
        if 100 <= code <= 599:
            out.add(code)
    return tuple(sorted(out))


def _extract_status(exc: Exception) -> int | None:
    for attr in ("status_code", "code"):
        val = getattr(exc, attr, None)
        if isinstance(val, int):
            return val
        if isinstance(val, str) and val.isdigit():
            return int(val)
    resp = getattr(exc, "response", None)
    if resp is not None:
        val = getattr(resp, "status_code", None)
        if isinstance(val, int):
            return val
    return None


def _parse_retry_after_header(raw: Any) -> float | None:
    if not raw:
        return None
    try:
        secs = float(raw)
        return secs if secs >= 0 else None
    except (TypeError, ValueError):
        pass
    try:
        dt = parsedate_to_datetime(str(raw))
    except (TypeError, ValueError):
        return None
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    delta = (dt - datetime.now(UTC)).total_seconds()
    return delta if delta > 0 else 0.0


def _extract_retry_after(exc: Exception) -> float | None:
    resp = getattr(exc, "response", None)
    headers = getattr(resp, "headers", None) if resp is not None else None
    if headers is not None:
        try:
            parsed = _parse_retry_after_header(headers.get("retry-after"))
        except (AttributeError, TypeError):
            parsed = None
        if parsed is not None:
            return parsed
    # Google reports the wait in the error message ("Please retry in 23.5s").
    msg = str(exc)
    for pattern in _RETRY_AFTER_PATTERNS:
        match = pattern.search(msg)
        if match:
            try:
                return float(match.group(1))
            except ValueError:
                continue
    return None


def classify(exc: Exception) -> Classification:
    """Classify a provider exception without importing any provider SDK."""
    status = _extract_status(exc)
    retry_after = _extract_retry_after(exc)
    if status is not None:
        if status in _RATE_LIMIT_STATUSES:
            return Classification("rate_limit", status, retry_after)
        if 500 <= status <= 599:
            return Classification("server", status, retry_after)
        if status == 402:
            return Classification("payment", status, retry_after)
        if status in (401, 403):
            return Classification("auth", status, retry_after)
        if status in (400, 404, 409, 422):
            return Classification("bad_request", status, retry_after)
        return Classification("unknown", status, retry_after)

    haystack = f"{type(exc).__name__} {exc}".lower()
    if any(hint in haystack for hint in _TIMEOUT_HINTS):
        return Classification("timeout", None, retry_after)
    return Classification("unknown", None, retry_after)


def is_retryable(cfg: RetryConfig, cls: Classification) -> bool:
    """Decide whether *cls* should be retried under *cfg*.

    Explicit status codes are matched first and bypass the class flags
    entirely — the user owns that decision, there is no denylist.
    """
    if not cfg.enabled:
        return False
    if cls.status is not None and cls.status in cfg.extra_statuses:
        return True
    if cls.kind == "rate_limit":
        return cfg.on_rate_limit
    if cls.kind == "server":
        return cfg.on_server_error
    if cls.kind == "timeout":
        return cfg.on_timeout
    return False


def delay_for(attempt: int, cfg: RetryConfig, retry_after: float | None = None) -> float:
    """Seconds to wait before retry number *attempt* (0-based).

    Exponential backoff with *equal jitter* (half fixed, half random) so a
    retry can never fire immediately. A server-provided ``Retry-After`` is
    always honored: we never retry earlier than the server asked.
    """
    backoff = min(cfg.max_delay, cfg.base_delay * (2 ** attempt))
    jittered = backoff / 2 + random.uniform(0, backoff / 2)
    if retry_after is not None:
        return max(jittered, retry_after)
    return jittered


@dataclass(frozen=True)
class RetryPlan:
    classification: Classification
    retry: bool
    delay: float


def plan_retry(
    exc: Exception,
    attempt: int,
    cfg: RetryConfig | None,
    waited_total: float,
    *,
    blocked: bool = False,
) -> RetryPlan:
    """Single decision point shared by buffered and streaming retry loops."""
    cls = classify(exc)
    if blocked or cfg is None:
        return RetryPlan(cls, False, 0.0)
    delay = delay_for(attempt, cfg, cls.retry_after)
    allowed = (
        is_retryable(cfg, cls)
        and attempt < cfg.max_retries
        and delay <= cfg.hard_cap
        and waited_total + delay <= cfg.total_budget
    )
    return RetryPlan(cls, allowed, delay)


def format_error(e: Exception) -> str:
    """Return a non-empty string representation of an exception."""
    msg = str(e)
    if not msg or msg == "()":
        msg = repr(e)
    return msg


def error_reason(e: Exception) -> str:
    """Best human-readable line for a provider error.

    SDK exceptions expose ``.message``; Google's is far cleaner than its
    ``str()``, which appends the raw JSON body. Fall back to ``format_error``
    when the attribute is missing or empty.
    """
    msg = getattr(e, "message", None)
    if isinstance(msg, str) and msg.strip():
        return msg.strip()
    return format_error(e)


def retry_event(plan: RetryPlan, attempt: int, retry_config: RetryConfig, exc: Exception) -> dict:
    cls = plan.classification
    return {
        "type": "retry",
        "attempt": attempt + 1,
        "max": retry_config.max_retries,
        "delay": round(plan.delay, 2),
        "kind": cls.kind,
        "status": cls.status,
        "reason": error_reason(exc),
    }


async def sleep_or_stop(delay: float, stop_event: asyncio.Event | None) -> bool:
    """Sleep for *delay*, returning True if a stop was requested instead."""
    if stop_event is None:
        await asyncio.sleep(delay)
        return False
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=delay)
        return True
    except TimeoutError:
        return False


async def await_or_stop(awaitable, stop_event: asyncio.Event | None):
    """Await *awaitable*, cancelling it when *stop_event* fires first.

    Returns ``(result, False)`` or ``(None, True)`` on cancellation. A buffered
    upstream call is one long await, so a stop must cut the request instead of
    waiting for it to finish or time out.
    """
    task = asyncio.ensure_future(awaitable)
    if stop_event is None:
        return await task, False
    stop_task = asyncio.ensure_future(stop_event.wait())
    try:
        await asyncio.wait({task, stop_task}, return_when=asyncio.FIRST_COMPLETED)
        if task.done():
            return task.result(), False
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception:
            pass
        return None, True
    finally:
        stop_task.cancel()
        if not task.done():
            task.cancel()
        await asyncio.gather(task, stop_task, return_exceptions=True)


_SAFETY_FINISH_HINTS = (
    "safety", "recitation", "block", "prohibited", "spii", "content_filter", "image_safety",
)


def empty_response_error(raw_finish_reason: str | None) -> str:
    """Explain a generation that produced no text, reasoning, or tool calls."""
    reason = (raw_finish_reason or "").lower()
    if any(hint in reason for hint in _SAFETY_FINISH_HINTS):
        return (
            "The provider returned no content — the response was likely blocked by its "
            f"safety filter (finish_reason={raw_finish_reason})."
        )
    if "length" in reason or "max_tokens" in reason:
        return (
            "The provider returned no content before hitting the token limit "
            f"(finish_reason={raw_finish_reason})."
        )
    if reason:
        return f"The provider returned an empty response (finish_reason={raw_finish_reason})."
    return "The provider returned an empty response."


async def buffered_completion_with_retry(
    provider,
    messages: list[dict],
    gen_kwargs: dict,
    retry_config: RetryConfig,
    stop_event: asyncio.Event | None = None,
    attempt_timeout: float | None = None,
) -> AsyncIterator[dict]:
    """Buffered completion with the shared retry policy.

    Yields zero or more ``retry`` events while backing off, then exactly one
    terminal event: ``{"type": "text", ...}`` on success, ``{"type": "error",
    ...}`` on failure, or ``{"type": "error", "stopped": True}`` when stopped.
    Used by paths that need a final string rather than a live token stream
    (summarization). Because nothing is shown to the client before completion,
    a failed attempt is always safe to replay — unlike live streaming, there
    is no partial output to duplicate.
    """
    attempt = 0
    waited_total = 0.0

    async def _collect() -> str:
        parts: list[str] = []
        async for event in provider.stream_complete(messages, **gen_kwargs):
            etype = event.get("type")
            if etype == "token":
                parts.append(event.get("text") or "")
            elif etype == "error":
                raise RuntimeError(event.get("error") or "Provider error")
        return "".join(parts).strip()

    while True:
        if stop_event is not None and stop_event.is_set():
            yield {"type": "error", "error": "Stopped", "stopped": True}
            return
        try:
            pending = (
                asyncio.wait_for(_collect(), timeout=attempt_timeout)
                if attempt_timeout is not None
                else _collect()
            )
            text, stopped = await await_or_stop(pending, stop_event)
        except Exception as e:
            plan = plan_retry(e, attempt, retry_config, waited_total)
            if plan.retry:
                logger.warning(
                    "Buffered completion attempt %d/%d failed (%s); retrying in %.1fs: %s",
                    attempt + 1, retry_config.max_retries, plan.classification.kind, plan.delay,
                    format_error(e),
                )
                yield retry_event(plan, attempt, retry_config, e)
                if await sleep_or_stop(plan.delay, stop_event):
                    yield {"type": "error", "error": "Stopped", "stopped": True}
                    return
                waited_total += plan.delay
                attempt += 1
                continue
            logger.exception("Buffered completion failed")
            yield {"type": "error", "error": error_reason(e)}
            return

        if stopped:
            yield {"type": "error", "error": "Stopped", "stopped": True}
            return
        if not text:
            yield {"type": "error", "error": empty_response_error(None)}
            return
        yield {"type": "text", "text": text}
        return
