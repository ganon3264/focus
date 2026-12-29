from __future__ import annotations

import json
import logging
from pathlib import Path

from focus.core.paths import PLUGINS_DIR as _DEFAULT_PLUGINS_DIR
from focus.plugins import PluginSpec
from focus.plugins.builtin import get_builtin_plugins

logger = logging.getLogger("focus.plugins.loader")

PLUGINS_DIR = _DEFAULT_PLUGINS_DIR

_cache: list[PluginSpec] | None = None


def load_plugins(directory: Path | None = None) -> list[PluginSpec]:
    d = Path(directory) if directory else PLUGINS_DIR
    if not d.is_dir():
        return []

    specs: list[PluginSpec] = []
    for folder in sorted(d.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        manifest = folder / "plugin.json"
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            spec = PluginSpec.model_validate(data)
        except Exception as exc:
            logger.warning("Skipping plugin %s: %s", manifest, exc)
            continue
        spec.directory = folder.resolve()
        specs.append(spec)
    return specs


def get_all_plugins() -> list[PluginSpec]:
    global _cache
    if _cache is None:
        _cache = get_builtin_plugins() + load_plugins()
    return list(_cache)


def reload_plugins() -> list[PluginSpec]:
    global _cache
    _cache = get_builtin_plugins() + load_plugins()
    return list(_cache)


def find_plugin(name: str) -> PluginSpec | None:
    for spec in get_all_plugins():
        if spec.name == name:
            return spec
    return None
