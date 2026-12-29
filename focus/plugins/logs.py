from __future__ import annotations

import logging
from collections.abc import Iterable

from focus.plugins import PluginLog

logger = logging.getLogger("focus.plugins")


def log_plugin_logs(plugin_name: str, logs: Iterable[PluginLog]) -> list[dict]:
    out: list[dict] = []
    for log in logs:
        if log.level == "warning":
            logger.warning("plugin[%s] %s", plugin_name, log.message)
        elif log.level == "error":
            logger.error("plugin[%s] %s", plugin_name, log.message)
        else:
            logger.info("plugin[%s] %s: %s", plugin_name, log.level, log.message)
        out.append({"level": log.level, "message": log.message})
    return out
