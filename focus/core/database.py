import json
from contextlib import asynccontextmanager
from datetime import UTC

import aiosqlite

from focus.core.logger import get_logger
from focus.core.paths import (
    ATTACHMENTS_DIR,
    CHARACTERS_DIR,
    COMPRESSED_DIR,
    DATA_DIR,
    DB_PATH,
    PERSONAS_DIR,
    PRESETS_DIR,
    TOOL_ASSETS_DIR,
    TOOLS_DIR,
)

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS providers (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    type        TEXT NOT NULL,
    base_url    TEXT,
    api_key     TEXT,
    model       TEXT NOT NULL,
    params_json TEXT NOT NULL DEFAULT '{}',
    config_json TEXT NOT NULL DEFAULT '{}',
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS characters (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    image_path  TEXT,
    card_json   TEXT NOT NULL,
    created_at  TEXT NOT NULL,
    is_deleted  INTEGER NOT NULL DEFAULT 0,
    theme_id    TEXT REFERENCES themes(id) ON DELETE SET NULL,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    group_name  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS themes (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    colors_json TEXT NOT NULL,
    is_system   INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS char_blocks (
    id           TEXT PRIMARY KEY,
    character_id TEXT NOT NULL REFERENCES characters(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    content      TEXT NOT NULL DEFAULT '',
    role         TEXT NOT NULL DEFAULT 'system',
    enabled      INTEGER NOT NULL DEFAULT 1,
    position     REAL NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS presets (
    id            TEXT PRIMARY KEY,
    name          TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    settings_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS personas (
    id          TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    avatar_path TEXT,
    created_at  TEXT NOT NULL,
    is_deleted  INTEGER NOT NULL DEFAULT 0,
    is_favorite INTEGER NOT NULL DEFAULT 0,
    group_name  TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS preset_blocks (
    id           TEXT PRIMARY KEY,
    preset_id    TEXT NOT NULL REFERENCES presets(id) ON DELETE CASCADE,
    name         TEXT NOT NULL,
    content      TEXT NOT NULL DEFAULT '',
    reasoning    TEXT NOT NULL DEFAULT '',
    role         TEXT NOT NULL DEFAULT 'system',
    enabled      INTEGER NOT NULL DEFAULT 1,
    position     REAL NOT NULL DEFAULT 0,
    block_type   TEXT NOT NULL DEFAULT 'text',
    injection_depth INTEGER DEFAULT NULL,
    injection_order INTEGER DEFAULT 0
    -- block_type: text | chat_history | char_description | char_personality | char_blocks | user_persona | summary | variable
);

CREATE TABLE IF NOT EXISTS chats (
    id                 TEXT PRIMARY KEY,
    character_id       TEXT REFERENCES characters(id) ON DELETE SET NULL,
    persona_id         TEXT REFERENCES personas(id) ON DELETE SET NULL,
    preset_id          TEXT REFERENCES presets(id) ON DELETE SET NULL,
    created_at         TEXT NOT NULL,
    updated_at         TEXT NOT NULL,
    is_deleted         INTEGER NOT NULL DEFAULT 0,
    tool_calls_enabled INTEGER NOT NULL DEFAULT 0,
    tool_read_only     INTEGER NOT NULL DEFAULT 1,
    max_tool_iterations INTEGER NOT NULL DEFAULT 25,
    parent_chat_id     TEXT,
    summary_id         TEXT
);

CREATE TABLE IF NOT EXISTS chat_summaries (
    id          TEXT PRIMARY KEY,
    chat_id     TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    content     TEXT NOT NULL,
    covered_to_position INTEGER NOT NULL DEFAULT -1,
    model_name  TEXT,
    created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id           TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    role         TEXT NOT NULL,
    position     INTEGER NOT NULL,
    active_index INTEGER NOT NULL DEFAULT 0,
    pinned       INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS message_variants (
    id            TEXT PRIMARY KEY,
    message_id    TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    variant_index INTEGER NOT NULL,
    content       TEXT NOT NULL,
    created_at    TEXT NOT NULL,
    model_name    TEXT,
    segments_json TEXT,
    variant_meta  TEXT
);

-- Message search. The index holds the stored content verbatim and is kept in
-- sync by the triggers below, so every writer (streaming checkpoints, edits,
-- imports) feeds it without knowing it exists. `variant_id` is UNINDEXED, so
-- every delete scans the whole index: the insert trigger must not delete
-- anything (variant ids are fresh UUIDs, never re-inserted) or a bulk import
-- turns quadratic.
CREATE VIRTUAL TABLE IF NOT EXISTS message_fts USING fts5(
    variant_id UNINDEXED,
    content,
    tokenize='porter unicode61'
);

CREATE TRIGGER IF NOT EXISTS message_variants_ai AFTER INSERT ON message_variants BEGIN
    INSERT INTO message_fts (variant_id, content) VALUES (new.id, new.content);
END;

CREATE TRIGGER IF NOT EXISTS message_variants_au AFTER UPDATE OF content ON message_variants BEGIN
    DELETE FROM message_fts WHERE variant_id = old.id;
    INSERT INTO message_fts (variant_id, content) VALUES (new.id, new.content);
END;

CREATE TRIGGER IF NOT EXISTS message_variants_ad AFTER DELETE ON message_variants BEGIN
    DELETE FROM message_fts WHERE variant_id = old.id;
END;

CREATE TABLE IF NOT EXISTS block_images (
    id           TEXT PRIMARY KEY,
    block_id     TEXT NOT NULL,
    block_source TEXT NOT NULL DEFAULT 'preset',  -- 'preset' | 'char'
    image_path   TEXT NOT NULL,
    mime_type    TEXT NOT NULL DEFAULT 'image/png',
    position     INTEGER NOT NULL DEFAULT 0,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS message_attachments (
    id           TEXT PRIMARY KEY,
    chat_id      TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id   TEXT REFERENCES messages(id) ON DELETE CASCADE,
    variant_id   TEXT REFERENCES message_variants(id) ON DELETE CASCADE,
    file_path    TEXT NOT NULL,
    mime_type    TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS secrets (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_calls (
    id          TEXT PRIMARY KEY,
    chat_id     TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id  TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    variant_id  TEXT REFERENCES message_variants(id) ON DELETE SET NULL,
    tool_name   TEXT NOT NULL,
    arguments   TEXT NOT NULL,
    result      TEXT,
    is_error    INTEGER NOT NULL DEFAULT 0,
    extra_message_json  TEXT,
    result_image_path   TEXT,
    provider_call_id    TEXT,
    created_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_block_images_block ON block_images(block_id, position);
CREATE INDEX IF NOT EXISTS idx_message_attachments_msg ON message_attachments(message_id);

CREATE INDEX IF NOT EXISTS idx_preset_blocks_pos     ON preset_blocks(preset_id, position);
CREATE INDEX IF NOT EXISTS idx_char_blocks_char      ON char_blocks(character_id, position);
CREATE INDEX IF NOT EXISTS idx_message_variants_msg  ON message_variants(message_id, variant_index);
CREATE INDEX IF NOT EXISTS idx_tool_calls_message ON tool_calls(message_id);
CREATE INDEX IF NOT EXISTS idx_tool_calls_chat    ON tool_calls(chat_id);
CREATE INDEX IF NOT EXISTS idx_messages_chat_pos  ON messages(chat_id, position);

CREATE TABLE IF NOT EXISTS generation_usage (
    id                TEXT PRIMARY KEY,
    chat_id           TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    message_id        TEXT NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    variant_id        TEXT REFERENCES message_variants(id) ON DELETE SET NULL,
    provider_id       TEXT,
    provider_type     TEXT,
    model_name        TEXT,
    prompt_tokens     INTEGER DEFAULT 0,
    completion_tokens INTEGER DEFAULT 0,
    total_tokens      INTEGER DEFAULT 0,
    cached_tokens     INTEGER DEFAULT 0,
    reasoning_tokens  INTEGER DEFAULT 0,
    cost              REAL,
    cost_details      TEXT,
    tool_iteration    INTEGER DEFAULT 0,
    created_at        TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS chat_tool_states (
    chat_id   TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    tool_name TEXT NOT NULL,
    enabled   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, tool_name)
);

CREATE TABLE IF NOT EXISTS extension_states (
    chat_id   TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    enabled   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (chat_id, name)
);

CREATE TABLE IF NOT EXISTS extension_configs (
    name        TEXT PRIMARY KEY,
    config_json TEXT NOT NULL DEFAULT '{}'
);

CREATE TABLE IF NOT EXISTS regex_scripts (
    id          TEXT PRIMARY KEY,
    scope       TEXT NOT NULL DEFAULT 'global',     -- 'global' | 'preset'
    scope_id    TEXT,                               -- preset id when scope='preset'
    name        TEXT NOT NULL DEFAULT '',
    pattern     TEXT NOT NULL,
    replacement TEXT NOT NULL DEFAULT '',
    flags       TEXT NOT NULL DEFAULT '',           -- subset of 'ims'
    placement   TEXT NOT NULL DEFAULT 'ai',         -- csv: user,ai,reasoning
    apply_prompt  INTEGER NOT NULL DEFAULT 1,       -- run against the model payload
    apply_display INTEGER NOT NULL DEFAULT 1,       -- run against the rendered chat
    as_block      INTEGER NOT NULL DEFAULT 0,       -- display match as a collapsible block
    enabled     INTEGER NOT NULL DEFAULT 1,
    position    REAL NOT NULL DEFAULT 0,
    min_depth   INTEGER NOT NULL DEFAULT 0,
    max_depth   INTEGER NOT NULL DEFAULT -1,        -- -1 = unlimited
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_regex_scripts_scope ON regex_scripts(scope, scope_id, position);

CREATE TABLE IF NOT EXISTS structured_responses (
    id          TEXT PRIMARY KEY,
    scope       TEXT NOT NULL DEFAULT 'preset',     -- 'global' | 'preset'
    scope_id    TEXT,                               -- preset id when scope='preset'
    name        TEXT NOT NULL DEFAULT '',
    json_schema TEXT NOT NULL DEFAULT '',           -- JSON Schema (ST macros allowed)
    template    TEXT NOT NULL DEFAULT '',           -- Handlebars output template
    enabled     INTEGER NOT NULL DEFAULT 0,         -- the single active row per scope
    position    REAL NOT NULL DEFAULT 0,
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_structured_responses_scope ON structured_responses(scope, scope_id, position);

CREATE INDEX IF NOT EXISTS idx_gen_usage_message ON generation_usage(message_id);
CREATE INDEX IF NOT EXISTS idx_gen_usage_chat    ON generation_usage(chat_id);
"""


@asynccontextmanager
async def open_db(path=None):
    """Open a connection with the pragmas every call site needs.

    ``journal_mode`` is a property of the file; ``synchronous`` is
    per-connection and defaults to FULL. In WAL mode NORMAL is the sane
    pairing — a commit skips the WAL fsync, which risks only the last few
    transactions on an OS crash, never the database — and it costs ~0.08 ms
    per commit instead of ~1 ms.
    """
    async with aiosqlite.connect(path or DB_PATH) as conn:
        await conn.execute("PRAGMA foreign_keys=ON")
        await conn.execute("PRAGMA synchronous=NORMAL")
        yield conn


async def get_db():
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        yield db


def init_directories():
    """Ensure asset directories exist on startup."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    CHARACTERS_DIR.mkdir(parents=True, exist_ok=True)
    PERSONAS_DIR.mkdir(parents=True, exist_ok=True)
    PRESETS_DIR.mkdir(parents=True, exist_ok=True)
    ATTACHMENTS_DIR.mkdir(parents=True, exist_ok=True)
    COMPRESSED_DIR.mkdir(parents=True, exist_ok=True)
    TOOL_ASSETS_DIR.mkdir(parents=True, exist_ok=True)
    TOOLS_DIR.mkdir(parents=True, exist_ok=True)


async def init_db():
    """Create database tables, seed defaults, and apply migrations on startup."""
    init_directories()
    async with open_db() as db:
        db.row_factory = aiosqlite.Row
        await db.executescript(SCHEMA)

        async with db.execute("SELECT COUNT(*) FROM personas") as cur:
            count = (await cur.fetchone())[0]
        if count == 0:
            from datetime import datetime

            now = datetime.now(UTC).isoformat()
            import uuid

            await db.execute(
                "INSERT INTO personas (id, name, description, avatar_path, created_at) VALUES (?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), "User", "", None, now),
            )
        await db.commit()

        cols = await db.execute("PRAGMA table_info(preset_blocks)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "injection_depth" not in col_names:
            await db.execute("ALTER TABLE preset_blocks ADD COLUMN injection_depth INTEGER DEFAULT NULL")
        if "injection_order" not in col_names:
            await db.execute("ALTER TABLE preset_blocks ADD COLUMN injection_order INTEGER DEFAULT 0")
        if "cache_control" in col_names:
            await db.execute("ALTER TABLE preset_blocks DROP COLUMN cache_control")
        if "config_json" in col_names:
            await db.execute("ALTER TABLE preset_blocks DROP COLUMN config_json")
        if "reasoning" not in col_names:
            await db.execute("ALTER TABLE preset_blocks ADD COLUMN reasoning TEXT NOT NULL DEFAULT ''")

        cols = await db.execute("PRAGMA table_info(presets)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "settings_json" not in col_names:
            await db.execute("ALTER TABLE presets ADD COLUMN settings_json TEXT NOT NULL DEFAULT '{}'")

        cols = await db.execute("PRAGMA table_info(messages)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "pinned" not in col_names:
            await db.execute("ALTER TABLE messages ADD COLUMN pinned INTEGER NOT NULL DEFAULT 0")

        cols = await db.execute("PRAGMA table_info(message_variants)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "model_name" not in col_names:
            await db.execute("ALTER TABLE message_variants ADD COLUMN model_name TEXT")
        if "segments_json" not in col_names:
            await db.execute("ALTER TABLE message_variants ADD COLUMN segments_json TEXT")
        if "variant_meta" not in col_names:
            # The reasoning columns are pre-variant_meta storage; folding them in
            # is the only reason to touch them, so they are created here and
            # never on a database that already has variant_meta.
            if "reasoning" not in col_names:
                await db.execute("ALTER TABLE message_variants ADD COLUMN reasoning TEXT")
            if "reasoning_details" not in col_names:
                await db.execute("ALTER TABLE message_variants ADD COLUMN reasoning_details TEXT")
            await db.execute("ALTER TABLE message_variants ADD COLUMN variant_meta TEXT")
            await db.execute("""UPDATE message_variants SET variant_meta = json_object(
                'reasoning', reasoning,
                'reasoning_details', CASE WHEN reasoning_details IS NOT NULL THEN json(reasoning_details) ELSE NULL END
            ) WHERE reasoning IS NOT NULL OR reasoning_details IS NOT NULL""")
            cols = await db.execute("PRAGMA table_info(message_variants)")
            col_names = {row[1] for row in await cols.fetchall()}
        # Retiring a column rewrites the entire table, so it only happens on a
        # database that still carries one. SQLite >= 3.35.0 for DROP COLUMN.
        for legacy in ("reasoning", "reasoning_details"):
            if legacy in col_names:
                try:
                    await db.execute(f"ALTER TABLE message_variants DROP COLUMN {legacy}")
                except Exception:
                    pass

        cols = await db.execute("PRAGMA table_info(settings)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "key" not in col_names:
            await db.execute("""
                CREATE TABLE settings (
                    key   TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                )
            """)

        cols = await db.execute("PRAGMA table_info(personas)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "is_deleted" not in col_names:
            await db.execute("ALTER TABLE personas ADD COLUMN is_deleted INTEGER NOT NULL DEFAULT 0")
        if "is_favorite" not in col_names:
            await db.execute("ALTER TABLE personas ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0")
        if "group_name" not in col_names:
            await db.execute("ALTER TABLE personas ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")

        cols = await db.execute("PRAGMA table_info(chats)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "tool_calls_enabled" not in col_names:
            await db.execute("ALTER TABLE chats ADD COLUMN tool_calls_enabled INTEGER NOT NULL DEFAULT 0")
        if "tool_read_only" not in col_names:
            await db.execute("ALTER TABLE chats ADD COLUMN tool_read_only INTEGER NOT NULL DEFAULT 1")
        if "max_tool_iterations" not in col_names:
            await db.execute("ALTER TABLE chats ADD COLUMN max_tool_iterations INTEGER NOT NULL DEFAULT 25")
        if "parent_chat_id" not in col_names:
            await db.execute("ALTER TABLE chats ADD COLUMN parent_chat_id TEXT")
        if "summary_id" not in col_names:
            await db.execute("ALTER TABLE chats ADD COLUMN summary_id TEXT")
        if "title" in col_names:
            # A chat is identified by the persona it is with, its date and its
            # own messages; a stored title was set once at creation and never
            # read back by anything the user could see.
            await db.execute("ALTER TABLE chats DROP COLUMN title")

        cols = await db.execute("PRAGMA table_info(chat_summaries)")
        col_names = {row[1] for row in await cols.fetchall()}
        if col_names and "covered_to_position" not in col_names:
            await db.execute(
                "ALTER TABLE chat_summaries ADD COLUMN covered_to_position INTEGER NOT NULL DEFAULT -1"
            )

        cols = await db.execute("PRAGMA table_info(tool_calls)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "extra_message_json" not in col_names:
            await db.execute("ALTER TABLE tool_calls ADD COLUMN extra_message_json TEXT")
        if "result_image_path" not in col_names:
            await db.execute("ALTER TABLE tool_calls ADD COLUMN result_image_path TEXT")
        if "provider_call_id" not in col_names:
            await db.execute("ALTER TABLE tool_calls ADD COLUMN provider_call_id TEXT")

        cols = await db.execute("PRAGMA table_info(themes)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "id" not in col_names:
            await db.execute("""
                CREATE TABLE themes (
                    id          TEXT PRIMARY KEY,
                    name        TEXT NOT NULL,
                    colors_json TEXT NOT NULL,
                    is_system   INTEGER NOT NULL DEFAULT 0,
                    created_at  TEXT NOT NULL
                )
            """)

        cols = await db.execute("PRAGMA table_info(characters)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "theme_id" not in col_names:
            await db.execute(
                "ALTER TABLE characters ADD COLUMN theme_id TEXT REFERENCES themes(id) ON DELETE SET NULL"
            )
        if "is_favorite" not in col_names:
            await db.execute("ALTER TABLE characters ADD COLUMN is_favorite INTEGER NOT NULL DEFAULT 0")
        if "group_name" not in col_names:
            await db.execute("ALTER TABLE characters ADD COLUMN group_name TEXT NOT NULL DEFAULT ''")

        cols = await db.execute("PRAGMA table_info(providers)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "config_json" not in col_names:
            # Move per-provider settings out of ``params_json`` so it only ever
            # holds upstream sampler defaults. Key list is frozen at this point
            # in time on purpose — later fields need no migration.
            await db.execute("ALTER TABLE providers ADD COLUMN config_json TEXT NOT NULL DEFAULT '{}'")
            moved = (
                "api_keys", "active_key", "retry", "or_route", "or_quant",
                "or_no_fallbacks", "vertex_region", "vertex_project_id",
            )
            async with db.execute("SELECT id, params_json FROM providers") as cur:
                provider_rows = await cur.fetchall()
            for provider_id, params_json in provider_rows:
                try:
                    params = json.loads(params_json or "{}")
                except json.JSONDecodeError:
                    continue
                if not isinstance(params, dict):
                    continue
                config = {k: params.pop(k) for k in moved if k in params}
                await db.execute(
                    "UPDATE providers SET params_json = ?, config_json = ? WHERE id = ?",
                    (json.dumps(params), json.dumps(config), provider_id),
                )

        cols = await db.execute("PRAGMA table_info(regex_scripts)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "destination" in col_names:
            # destination ('ephemeral' | 'cosmetic') became apply_prompt /
            # apply_display, plus the as_block flag.
            await db.execute(
                "ALTER TABLE regex_scripts ADD COLUMN apply_prompt INTEGER NOT NULL DEFAULT 1"
            )
            await db.execute(
                "ALTER TABLE regex_scripts ADD COLUMN apply_display INTEGER NOT NULL DEFAULT 1"
            )
            await db.execute(
                "ALTER TABLE regex_scripts ADD COLUMN as_block INTEGER NOT NULL DEFAULT 0"
            )
            await db.execute(
                "UPDATE regex_scripts SET "
                "apply_prompt = CASE WHEN destination = 'ephemeral' THEN 1 ELSE 0 END, "
                "apply_display = 1, as_block = 0"
            )
            await db.execute("ALTER TABLE regex_scripts DROP COLUMN destination")
        elif col_names and "apply_prompt" not in col_names:
            await db.execute(
                "ALTER TABLE regex_scripts ADD COLUMN apply_prompt INTEGER NOT NULL DEFAULT 1"
            )
            await db.execute(
                "ALTER TABLE regex_scripts ADD COLUMN apply_display INTEGER NOT NULL DEFAULT 1"
            )
            await db.execute(
                "ALTER TABLE regex_scripts ADD COLUMN as_block INTEGER NOT NULL DEFAULT 0"
            )

        from focus.db.themes import (
            delete_legacy_theme_setting,
            migrate_builtin_themes,
            seed_builtin_themes,
        )

        await seed_builtin_themes(db)
        await migrate_builtin_themes(db)
        await delete_legacy_theme_setting(db)

        cols = await db.execute("PRAGMA table_info(chat_tool_states)")
        col_names = {row[1] for row in await cols.fetchall()}
        if "chat_id" not in col_names:
            await db.execute("""
                CREATE TABLE IF NOT EXISTS chat_tool_states (
                    chat_id   TEXT NOT NULL REFERENCES chats(id) ON DELETE CASCADE,
                    tool_name TEXT NOT NULL,
                    enabled   INTEGER NOT NULL DEFAULT 1,
                    PRIMARY KEY (chat_id, tool_name)
                )
            """)

        from focus.db.chats import delete_stranded_assistant_messages

        stranded = await delete_stranded_assistant_messages(db)
        if stranded:
            get_logger("core.database").info(
                "Dropped %d assistant message(s) left without content", stranded
            )

        # The search index is written by triggers from here on; this only fills
        # in the rows a pre-trigger database already had. It is a no-op once the
        # two counts agree, and it re-heals an index something emptied.
        await db.execute(
            "INSERT INTO message_fts (variant_id, content) "
            "SELECT id, content FROM message_variants "
            "WHERE id NOT IN (SELECT variant_id FROM message_fts)"
        )

        await db.commit()
