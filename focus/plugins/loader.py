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


def _plugin_folders(d: Path) -> list[Path]:
    top: list[Path] = []
    examples: list[Path] = []
    for folder in sorted(d.iterdir()):
        if not folder.is_dir() or folder.name.startswith("."):
            continue
        if folder.name == "examples":
            for child in sorted(folder.iterdir()):
                if child.is_dir() and not child.name.startswith("."):
                    examples.append(child)
            continue
        top.append(folder)
    return top + examples


def load_plugins(directory: Path | None = None) -> list[PluginSpec]:
    d = Path(directory) if directory else PLUGINS_DIR
    if not d.is_dir():
        return []

    specs: list[PluginSpec] = []
    seen_names: set[str] = set()
    for folder in _plugin_folders(d):
        manifest = folder / "plugin.json"
        if not manifest.is_file():
            continue
        try:
            data = json.loads(manifest.read_text(encoding="utf-8"))
            spec = PluginSpec.model_validate(data)
        except Exception as exc:
            logger.warning("Skipping plugin %s: %s", manifest, exc)
            continue
        if spec.name in seen_names:
            logger.warning("Skipping duplicate plugin %s in %s", spec.name, manifest)
            continue
        seen_names.add(spec.name)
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


def select_enabled_plugins(
    states: dict[str, bool],
    *,
    trigger: str | None = None,
    role: str | None = None,
    subprocess_only: bool = False,
) -> list[PluginSpec]:
    selected: list[PluginSpec] = []
    for spec in get_all_plugins():
        if not states.get(spec.name, False):
            continue
        if trigger is not None and trigger not in spec.triggers:
            continue
        if role is not None and role not in spec.roles:
            continue
        if subprocess_only and (spec.handler is not None or not spec.command):
            logger.warning("Skipping non-subprocess plugin %s", spec.name)
            continue
        selected.append(spec)
    return selected
