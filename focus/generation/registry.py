"""Active-generation registry: stop signalling and per-chat supersede."""

import asyncio
import logging
from dataclasses import dataclass

logger = logging.getLogger("focus.generation.registry")


@dataclass
class ActiveGeneration:
    """A registered in-flight generation.

    ``stop_event`` is the graceful-stop signal used by the stop endpoint.
    ``superseded`` marks a generation that a newer request has replaced: it
    must terminate without persisting anything that could clobber the new one.
    """

    chat_id: str
    stop_event: asyncio.Event
    provider_id: str | None = None
    superseded: bool = False


_active_generations: dict[str, ActiveGeneration] = {}


def register_generation(
    message_id: str,
    chat_id: str,
    stop_event: asyncio.Event,
    provider_id: str | None = None,
) -> ActiveGeneration:
    """Register a generation, superseding any prior one in the same chat.

    A client that moves on (new send, regenerate, another tab) leaves the old
    request's server task alive. While it is sleeping in a retry backoff it
    won't notice the disconnect until its next write, so it would keep retrying
    on a stale provider/key. Superseding it here makes the old loop stop at its
    next checkpoint.
    """
    record = ActiveGeneration(
        chat_id=chat_id, stop_event=stop_event, provider_id=provider_id
    )
    if not message_id:
        return record
    for existing_id, existing in list(_active_generations.items()):
        if existing.chat_id == chat_id:
            logger.warning(
                "Superseding generation for message_id=%s (chat=%s) with %s",
                existing_id, chat_id, message_id,
            )
            existing.superseded = True
            existing.stop_event.set()
    _active_generations[message_id] = record
    return record


def unregister_generation(message_id: str, record: ActiveGeneration) -> None:
    """Drop *record*, unless a newer generation already replaced it."""
    if _active_generations.get(message_id) is record:
        _active_generations.pop(message_id, None)


def stop_generations_for_provider(provider_id: str) -> int:
    """Gracefully stop active generations bound to *provider_id*.

    Called when a provider's request-affecting config changes (API key, base
    URL, model, params) or it is deleted, so an in-flight retry loop can't keep
    hammering the stale provider object. Partials are kept; this is a user-style
    stop, not a supersede.
    """
    stopped = 0
    for record in _active_generations.values():
        if record.provider_id == provider_id:
            record.stop_event.set()
            stopped += 1
    if stopped:
        logger.info(
            "Stopping %d active generation(s) for changed provider=%s",
            stopped, provider_id,
        )
    return stopped


def request_stop(message_id: str) -> bool:
    """Set the stop event for an active generation; False when none is running."""
    record = _active_generations.get(message_id)
    if not record:
        logger.warning("Stop requested for unknown message_id=%s", message_id)
        return False
    record.stop_event.set()
    logger.info("Graceful stop requested for message_id=%s", message_id)
    return True


def stop_terminal_event(active: ActiveGeneration | None) -> dict:
    """Terminal event for a stop: a superseded run discards, a user stop keeps."""
    if active is not None and active.superseded:
        return {"type": "superseded"}
    return {"type": "done"}
