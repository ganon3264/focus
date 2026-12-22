import json
import re
from io import BytesIO
from zipfile import ZIP_DEFLATED, ZipFile

import aiosqlite

from focus.core.clock import now_iso
from focus.core.media import asset_url
from focus.db.themes import BUILTIN_THEMES, builtin_theme_is_modified
from focus.exchange import (
    FOCUS_VERSION,
    _query_table,
    build_id_map,
    collect_archive_assets,
    collect_fk_columns,
    remap_database,
)

ENTITY_TABLES = {
    "character": "characters",
    "persona": "personas",
    "preset": "presets",
    "theme": "themes",
}
ENTITY_LABELS = {
    "character": "Character",
    "persona": "Persona",
    "preset": "Preset",
    "theme": "Theme",
}


async def _fetch_entity(
    db: aiosqlite.Connection,
    table: str,
    entity_id: str,
    *,
    active: bool = False,
) -> dict | None:
    sql = f"SELECT * FROM {table} WHERE id = ?"
    if active:
        sql += " AND is_deleted = 0"
    async with db.execute(sql, (entity_id,)) as cur:
        row = await cur.fetchone()
    return dict(row) if row else None


async def _count(db: aiosqlite.Connection, sql: str, params: tuple) -> int:
    async with db.execute(sql, params) as cur:
        row = await cur.fetchone()
    return int(row[0] or 0) if row else 0


async def _load_entity(db: aiosqlite.Connection, entity_type: str, entity_id: str) -> dict:
    if entity_type not in ENTITY_TABLES:
        raise ValueError(f"Unsupported share type: {entity_type!r}")
    row = await _fetch_entity(
        db,
        ENTITY_TABLES[entity_type],
        entity_id,
        active=entity_type in ("character", "persona"),
    )
    if not row:
        raise LookupError(f"{ENTITY_LABELS[entity_type]} not found")
    return row


async def _entity_parts(
    db: aiosqlite.Connection,
    entity_type: str,
    entity_id: str,
) -> tuple[list[dict], list[dict]]:
    blocks: list[dict] = []
    if entity_type == "character":
        blocks = await _query_table(db, "char_blocks", "character_id", {entity_id})
    elif entity_type == "preset":
        blocks = await _query_table(db, "preset_blocks", "preset_id", {entity_id})
    block_refs = {entity_id} | {row["id"] for row in blocks}
    images = await _query_table(db, "block_images", "block_id", block_refs)
    return blocks, images


async def _character_theme(
    db: aiosqlite.Connection,
    row: dict,
    *,
    include_theme: bool,
) -> tuple[dict | None, dict | None]:
    if not include_theme:
        row["theme_id"] = None
        return None, None
    theme_id = row.get("theme_id")
    theme_row = await _fetch_entity(db, "themes", theme_id) if theme_id else None
    option = _theme_option(theme_row)
    exported = None
    if theme_row and option and option["can_include"]:
        exported = _theme_copy(theme_row) if theme_row.get("is_system") else theme_row
    return exported, option


def _plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _theme_colors(row: dict | None) -> dict:
    if not row:
        return {}
    raw = row.get("colors_json")
    if not raw:
        return row.get("colors") if isinstance(row.get("colors"), dict) else {}
    try:
        colors = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return colors if isinstance(colors, dict) else {}


def _theme_option(row: dict | None) -> dict | None:
    if not row:
        return None
    option = {
        "id": row["id"],
        "name": row["name"],
        "colors": _theme_colors(row),
    }
    if bool(row.get("is_system")):
        if builtin_theme_is_modified(row):
            option.update(
                include=True,
                can_include=True,
                note="Edited built-in — included as a copy",
            )
        else:
            option.update(
                include=False,
                can_include=False,
                note="Built-in — not included",
            )
        return option
    option.update(include=True, can_include=True, note="Custom theme")
    return option


def _theme_copy(row: dict) -> dict:
    copy = dict(row)
    copy["is_system"] = 0
    return copy


def _safe_filename(name: str, fallback: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "-", (name or "").strip()).strip(".-")
    return f"{cleaned[:80] or fallback}.zip"


async def share_info(db: aiosqlite.Connection, entity_type: str, entity_id: str) -> dict:
    row = await _load_entity(db, entity_type, entity_id)
    blocks, images = await _entity_parts(db, entity_type, entity_id)
    stats: list[str] = []
    theme = None
    image_url = ""
    if entity_type == "character":
        if row.get("image_path"):
            image_url = asset_url(row["image_path"])
        _, theme = await _character_theme(db, row, include_theme=True)
        if blocks:
            stats.append(_plural(len(blocks), "custom block"))
        if images:
            stats.append(_plural(len(images), "image"))
    elif entity_type == "persona":
        if row.get("avatar_path"):
            image_url = asset_url(row["avatar_path"])
        if images:
            stats.append(_plural(len(images), "image"))
    elif entity_type == "preset":
        regex_count = await _count(
            db,
            "SELECT COUNT(*) FROM regex_scripts WHERE scope = 'preset' AND scope_id = ?",
            (entity_id,),
        )
        stats.append(_plural(len(blocks), "block"))
        if images:
            stats.append(_plural(len(images), "image"))
        if regex_count:
            stats.append(_plural(regex_count, "regex script"))
        try:
            settings = json.loads(row.get("settings_json") or "{}")
        except (TypeError, ValueError):
            settings = {}
        if settings:
            stats.append("Preset settings")

    return {
        "type": entity_type,
        "id": entity_id,
        "name": row["name"],
        "group": row.get("group_name") or "",
        "image_url": image_url,
        "initial": (row["name"] or "")[:1].upper(),
        "colors": _theme_colors(row) if entity_type == "theme" else {},
        "title": "Share " + ENTITY_LABELS[entity_type],
        "filename": _safe_filename(row["name"], entity_type),
        "stats": stats,
        "theme": theme,
    }


def _scrub_preset_settings(row: dict) -> None:
    raw = row.get("settings_json")
    if not raw:
        return
    try:
        settings = json.loads(raw)
    except (TypeError, ValueError):
        return
    if not isinstance(settings, dict):
        return
    summary = settings.get("summary")
    if isinstance(summary, dict) and summary.get("provider_id"):
        summary["provider_id"] = ""
        row["settings_json"] = json.dumps(settings)


async def export_share_pack(
    db: aiosqlite.Connection,
    entity_type: str,
    entity_id: str,
    *,
    include_theme: bool = True,
) -> tuple[str, bytes]:
    row = await _load_entity(db, entity_type, entity_id)
    blocks, block_images = await _entity_parts(db, entity_type, entity_id)
    name = row["name"]

    if entity_type == "character":
        exported_theme, _ = await _character_theme(db, row, include_theme=include_theme)
        database = {
            "characters": [row],
            "themes": [exported_theme] if exported_theme else [],
            "char_blocks": blocks,
            "block_images": block_images,
        }
    elif entity_type == "persona":
        database = {
            "personas": [row],
            "block_images": block_images,
        }
    elif entity_type == "preset":
        _scrub_preset_settings(row)
        async with db.execute(
            "SELECT * FROM regex_scripts WHERE scope = 'preset' AND scope_id = ? ORDER BY position",
            (entity_id,),
        ) as cur:
            regex_scripts = [dict(r) for r in await cur.fetchall()]
        database = {
            "presets": [row],
            "preset_blocks": blocks,
            "block_images": block_images,
            "regex_scripts": regex_scripts,
        }
    else:
        exported_theme = _theme_copy(row) if bool(row.get("is_system")) else row
        database = {"themes": [exported_theme]}

    raw_database = database
    id_map = build_id_map(database)
    for builtin in BUILTIN_THEMES:
        id_map.setdefault(builtin["id"], builtin["id"])
    fk_columns = await collect_fk_columns(db, list(database.keys()))
    database = remap_database(
        database,
        id_map,
        fk_columns,
        null_unmapped_fks=True,
    )

    primary_row = database[ENTITY_TABLES[entity_type]][0]
    manifest = {
        "app": "focus",
        "version": FOCUS_VERSION,
        "kind": "pack",
        "exported_at": now_iso(),
        "pack": {
            "type": entity_type,
            "id": primary_row["id"],
            "name": name,
        },
        "entities": {t: len(rows) for t, rows in database.items()},
    }

    buf = BytesIO()
    with ZipFile(buf, "w", ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, indent=2, ensure_ascii=False))
        zf.writestr("database.json", json.dumps(database, indent=2, ensure_ascii=False))
        for src, entry in collect_archive_assets(raw_database, database):
            zf.write(src, entry)

    return _safe_filename(name, entity_type), buf.getvalue()
