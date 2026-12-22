import json
import re
from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import aiosqlite

from focus.core.clock import now_iso
from focus.core.media import asset_url
from focus.core.paths import ASSETS_DIR, asset_relative_path
from focus.db.themes import BUILTIN_THEMES, builtin_theme_is_modified
from focus.exchange import (
    FOCUS_VERSION,
    PATH_FIELDS,
    _query_table,
    build_id_map,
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
    if entity_type not in ENTITY_TABLES:
        raise ValueError(f"Unsupported share type: {entity_type!r}")
    table = ENTITY_TABLES[entity_type]
    active = entity_type in ("character", "persona")
    row = await _fetch_entity(db, table, entity_id, active=active)
    if not row:
        raise LookupError(f"{ENTITY_LABELS[entity_type]} not found")

    stats: list[str] = []
    theme = None
    image_url = ""
    if entity_type == "character":
        if row.get("image_path"):
            image_url = asset_url(row["image_path"])
        block_ids = {
            r["id"]
            for r in await _query_table(
                db,
                "char_blocks",
                "character_id",
                {entity_id},
            )
        }
        image_count = await _count(
            db,
            "SELECT COUNT(*) FROM block_images WHERE block_id = ? OR block_id IN "
            "(SELECT id FROM char_blocks WHERE character_id = ?)",
            (entity_id, entity_id),
        )
        if block_ids:
            stats.append(_plural(len(block_ids), "custom block"))
        if image_count:
            stats.append(_plural(image_count, "image"))
        if row.get("theme_id"):
            theme_row = await _fetch_entity(db, "themes", row["theme_id"])
            theme = _theme_option(theme_row)
    elif entity_type == "persona":
        if row.get("avatar_path"):
            image_url = asset_url(row["avatar_path"])
        image_count = await _count(
            db,
            "SELECT COUNT(*) FROM block_images WHERE block_id = ?",
            (entity_id,),
        )
        if image_count:
            stats.append(_plural(image_count, "image"))
    elif entity_type == "preset":
        block_ids = {
            r["id"]
            for r in await _query_table(db, "preset_blocks", "preset_id", {entity_id})
        }
        image_count = await _count(
            db,
            "SELECT COUNT(*) FROM block_images WHERE block_id = ? OR block_id IN "
            "(SELECT id FROM preset_blocks WHERE preset_id = ?)",
            (entity_id, entity_id),
        )
        regex_count = await _count(
            db,
            "SELECT COUNT(*) FROM regex_scripts WHERE scope = 'preset' AND scope_id = ?",
            (entity_id,),
        )
        stats.append(_plural(len(block_ids), "block"))
        if image_count:
            stats.append(_plural(image_count, "image"))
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
    if entity_type not in ENTITY_TABLES:
        raise ValueError(f"Unsupported share type: {entity_type!r}")
    table = ENTITY_TABLES[entity_type]
    active = entity_type in ("character", "persona")
    row = await _fetch_entity(db, table, entity_id, active=active)
    if not row:
        raise LookupError(f"{ENTITY_LABELS[entity_type]} not found")
    name = row["name"]

    themes: list[dict] = []
    if entity_type == "character":
        theme_id = row.get("theme_id")
        if include_theme and theme_id:
            theme_row = await _fetch_entity(db, "themes", theme_id)
            if theme_row:
                is_system = bool(theme_row.get("is_system"))
                if is_system:
                    if builtin_theme_is_modified(theme_row):
                        themes.append(_theme_copy(theme_row))
                else:
                    themes.append(theme_row)
        else:
            row["theme_id"] = None

        char_blocks = await _query_table(db, "char_blocks", "character_id", {entity_id})
        block_ids = {b["id"] for b in char_blocks}
        block_images = await _query_table(
            db,
            "block_images",
            "block_id",
            {entity_id} | block_ids,
        )
        database = {
            "characters": [row],
            "themes": themes,
            "char_blocks": char_blocks,
            "block_images": block_images,
        }
    elif entity_type == "persona":
        block_images = await _query_table(db, "block_images", "block_id", {entity_id})
        database = {
            "personas": [row],
            "block_images": block_images,
        }
    elif entity_type == "preset":
        _scrub_preset_settings(row)
        blocks = await _query_table(db, "preset_blocks", "preset_id", {entity_id})
        block_ids = {b["id"] for b in blocks}
        block_images = await _query_table(
            db,
            "block_images",
            "block_id",
            {entity_id} | block_ids,
        )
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

    primary_table = ENTITY_TABLES[entity_type]
    primary_row = database[primary_table][0]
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

        seen_entries: set[str] = set()
        assets: list[tuple[Path, str]] = []
        for asset_table, field in PATH_FIELDS:
            for orig_row, new_row in zip(
                raw_database.get(asset_table, []),
                database.get(asset_table, []),
            ):
                old_path = orig_row.get(field)
                new_path = new_row.get(field)
                if not old_path or not new_path:
                    continue
                src = Path(old_path)
                if not src.exists():
                    src2 = ASSETS_DIR / old_path
                    if not src2.exists():
                        continue
                    src = src2
                rel = asset_relative_path(new_path)
                if rel is None:
                    continue
                entry = str(rel)
                if entry in seen_entries:
                    continue
                seen_entries.add(entry)
                assets.append((src, entry))
        for src, entry in assets:
            zf.write(src, entry)

    return _safe_filename(name, entity_type), buf.getvalue()
