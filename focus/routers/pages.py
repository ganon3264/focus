from pathlib import Path

import aiosqlite
from fastapi import APIRouter, Depends, Form, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from jinja2 import FileSystemLoader

import focus.crud as crud
import focus.db.extensions as db_extensions
import focus.db.regex_scripts as regex_db
import focus.db.structured_responses as structured_db
import focus.db.themes as db_themes
from focus.core.database import get_db
from focus.core.logger import DEBUG_MODE
from focus.core.macros import MACRO_DEFINITIONS, SPECIAL_TOKENS, apply_macros, build_base_macros
from focus.core.media import asset_url as media_asset_url
from focus.core.message_render import render_message_segments
from focus.core.regex_scripts import apply_to_display_messages
from focus.core.search import MAX_RESULTS
from focus.core.summary import (
    DEFAULT_SUMMARY_INSTRUCTION,
    DEFAULT_SUMMARY_TEMPLATE,
    summary_config,
)
from focus.core.usage_stats import summarize_lifetime, summarize_usage
from focus.core.utils import (
    greetings_from_card,
    merge_greeting_into_list,
    parse_greetings_json,
    secret_preview,
    variable_group_name,
)
from focus.db.chats import get_message_usage, get_usage_totals
from focus.db.prefs import load_prefs
from focus.prompt_chain import partition_blocks, resolve_variable_blocks
from focus.providers.schema import provider_schema, provider_type_options

router = APIRouter()


def _resolve_macros_for_display(messages, char, persona, preset_blocks=None):
    """Apply macros to message content for display resolution (greetings etc.)."""
    if not char:
        return
    card = char.get("card")
    if card is None:
        return
    macros = build_base_macros(card, persona)

    if preset_blocks:
        variables = [b for b in preset_blocks if b["block_type"] == "variable"]
        resolve_variable_blocks(variables, macros)

    for msg in messages:
        if isinstance(msg.get("content"), str):
            msg["content"] = apply_macros(msg["content"], macros)
            msg["segments"] = render_message_segments(msg["content"], msg.get("variant_meta"), msg.get("segments_json"))


async def _apply_display_regex(db: aiosqlite.Connection, chat_id: str, messages: list) -> None:
    """Display-side transforms on rendered segments. Server-side so
    Python owns regex semantics; stored content is never touched."""
    scripts = await regex_db.resolve_for_chat(db, chat_id)
    if scripts:
        await apply_to_display_messages(messages, scripts)


templates = Jinja2Templates(directory="templates")
if isinstance(templates.env.loader, FileSystemLoader):
    templates.env.loader.searchpath.append(str(Path("partials").resolve()))
templates.env.globals["debug"] = DEBUG_MODE
templates.env.globals["asset_url"] = media_asset_url
templates.env.globals["macro_definitions"] = MACRO_DEFINITIONS
templates.env.globals["special_tokens"] = SPECIAL_TOKENS
templates.env.globals["provider_schema"] = provider_schema
templates.env.globals["provider_type_options"] = provider_type_options


def _requested_page(request: Request) -> int | None:
    raw = request.query_params.get("page")
    if raw and raw.isdigit() and int(raw) > 0:
        return int(raw)
    return None


def _chat_page_size(request: Request) -> int:
    """Query param beats the client-measured cookie, which beats the default."""
    raw = request.query_params.get("page_size") or request.cookies.get("focus_chat_page_size")
    if raw and str(raw).isdigit() and int(raw) > 0:
        return int(raw)
    return crud.CHAT_PAGE_SIZE


# Every list modal's sort preference: settings key -> default mode -> the modes it
# accepts. The dropdown renders the mode the server resolved, so the order
# survives a reload without a second copy in browser storage.
SORT_MODES = ("newest", "oldest", "az", "za")
USAGE_SORT_MODES = ("tokens", "cost")

LIST_SORTS = {
    "characters_sort": ("focus_char_sort", "newest", SORT_MODES),
    "personas_sort": ("focus_persona_sort", "newest", SORT_MODES),
    "providers_sort": ("focus_providers_sort", "newest", SORT_MODES),
    "tools_sort": ("focus_tools_sort", "az", SORT_MODES),
    "usage_sort": ("focus_usage_sort", "tokens", USAGE_SORT_MODES),
}


async def _sort_modes(db: aiosqlite.Connection) -> dict[str, str]:
    """One query for every list's stored sort mode, each clamped to its own modes."""
    keys = {name: key for name, (key, _, _) in LIST_SORTS.items()}
    placeholders = ",".join("?" * len(keys))
    async with db.execute(
        f"SELECT key, value FROM settings WHERE key IN ({placeholders})", tuple(keys.values())
    ) as cur:
        stored = {row["key"]: row["value"] for row in await cur.fetchall()}
    return {
        name: stored[key] if stored.get(key) in modes else default
        for name, (key, default, modes) in LIST_SORTS.items()
    }


def _render_set(messages: list[dict], ids: str | None = None) -> tuple[list[dict], str]:
    """The message nodes to render, plus the full position order.

    Indices come from the whole list, so a filtered render produces exactly the
    nodes a full one would. *ids* narrows that render to the nodes a client
    already knows are stale; its own list stays authoritative for the order.
    """
    order = ",".join(str(m.get("id")) for m in messages)
    wanted = {i.strip() for i in ids.split(",") if i.strip()} if ids else None
    total = len(messages)
    rendered = [
        {"message": m, "index": index, "is_latest": index == total}
        for index, m in enumerate(messages, start=1)
        if wanted is None or str(m.get("id")) in wanted
    ]
    return rendered, order


async def _theme_context(db: aiosqlite.Connection, character: dict | None) -> dict:
    """Theme state for the chat page: dark/light slots + per-character override."""
    state = await db_themes.get_theme_state(db)
    if character:
        state["char_theme_id"] = character.get("theme_id") or None
        state["char_name"] = character.get("name") or None
    else:
        state["char_theme_id"] = None
        state["char_name"] = None
    return {"themes": await db_themes.list_themes(db), "theme_state": state}


def _summary_ctx(preset: dict | None) -> dict:
    """Summary settings + defaults for the arranger partial."""
    preset = preset or {}
    return {
        "summary_settings": summary_config(preset.get("blocks"), preset.get("settings_json")),
        "default_summary_instruction": DEFAULT_SUMMARY_INSTRUCTION,
        "default_summary_template": DEFAULT_SUMMARY_TEMPLATE,
    }


@router.get("/chat", response_class=HTMLResponse)
async def chat_redirect(request: Request, character_id: str = Query(None), db: aiosqlite.Connection = Depends(get_db)):
    if character_id:
        async with db.execute(
            "SELECT id FROM chats WHERE character_id = ? AND is_deleted = 0 ORDER BY updated_at DESC LIMIT 1",
            (character_id,),
        ) as cur:
            row = await cur.fetchone()
        if row:
            return RedirectResponse(url=f"/chat/{row['id']}")
    else:
        async with db.execute("SELECT id FROM chats WHERE is_deleted = 0 ORDER BY updated_at DESC LIMIT 1") as cur:
            row = await cur.fetchone()
        if row:
            return RedirectResponse(url=f"/chat/{row['id']}")

    # If no chat found, load the UI in a "chatless" greeter state
    character = await crud.get_character(db, character_id)
    presets = await crud.get_presets(db)
    providers = await crud.get_providers(db)
    persona = await crud.get_persona(db)
    if persona:
        await crud.attach_images([persona], db)

    # The greeter has no chat to read a preset from, so it inherits the one the
    # user was last writing with instead of resetting to the newest preset.
    async with db.execute(
        "SELECT preset_id FROM chats WHERE is_deleted = 0 AND preset_id IS NOT NULL "
        "ORDER BY updated_at DESC LIMIT 1"
    ) as cur:
        row = await cur.fetchone()
    last_preset_id = row["preset_id"] if row else None
    preset = next((p for p in presets if p["id"] == last_preset_id), None)
    if not preset:
        preset = presets[0] if presets else None
    preset_blocks = preset["blocks"] if preset else []

    _, regular_blocks, var_groups = partition_blocks(preset_blocks)

    has_chars = await crud.has_characters(db)
    active_provider = await crud.get_active_provider(db)

    theme_ctx = await _theme_context(db, character)
    chat_list = await crud.get_chats_sidebar(db, character_id, page_size=_chat_page_size(request))

    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "chat": None,
            "chat_id": None,
            "current_chat_id": None,
            "messages": [],
            "character": character,
            "persona": persona,
            "preset": preset,
            "preset_blocks": regular_blocks,
            "var_groups": var_groups,
            "providers": providers,
            "presets": presets,
            "chats": chat_list["chats"],
            "pagination": chat_list,
            "has_characters": has_chars,
            "current_character_id": character_id,
            "current_persona_id": persona["id"] if persona else None,
            "current_preset_id": preset["id"] if preset else None,
            "active_provider_id": active_provider["provider_id"],
            "active_provider_type": active_provider["provider_type"],
            **_summary_ctx(preset),
            **(await _sort_modes(db)),
            **theme_ctx,
            "prefs": await load_prefs(db),
        },
    )


@router.get("/chat/{chat_id}", response_class=HTMLResponse)
async def chat_page(request: Request, chat_id: str, db: aiosqlite.Connection = Depends(get_db)):
    async with db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
        chat = await cur.fetchone()
    if not chat:
        return RedirectResponse(url="/chat")
    chat = dict(chat)

    messages = await crud.get_lineage_messages(db, chat_id)
    char = await crud.get_character(db, chat.get("character_id"))
    persona = await crud.get_persona(db, chat.get("persona_id"))

    preset = await crud.get_preset(db, chat.get("preset_id"))
    preset_blocks = preset["blocks"] if preset else []

    _, regular_blocks, var_groups = partition_blocks(preset_blocks)

    _resolve_macros_for_display(messages, char, persona, preset_blocks)
    await _apply_display_regex(db, chat_id, messages)

    counts = await crud.get_counts(
        db, chat.get("character_id"), chat.get("persona_id") or (persona["id"] if persona else None)
    )

    presets = await crud.get_presets(db)
    providers = await crud.get_providers(db)

    chat_list = await crud.get_chats_sidebar(
        db,
        chat.get("character_id"),
        page=_requested_page(request) or await crud.get_chat_page(db, chat_id, chat.get("character_id")),
        page_size=_chat_page_size(request),
    )

    has_chars = await crud.has_characters(db)
    active_provider = await crud.get_active_provider(db)
    enabled_extensions = await db_extensions.get_enabled_extensions(db, chat_id)

    theme_ctx = await _theme_context(db, char)
    rendered_messages, message_order = _render_set(messages)

    return templates.TemplateResponse(
        request,
        "chat.html",
        {
            "chat": chat,
            "chat_id": chat_id,
            "current_chat_id": chat_id,
            "messages": messages,
            "rendered_messages": rendered_messages,
            "message_order": message_order,
            "character": char,
            "persona": persona,
            "preset": preset,
            "preset_blocks": regular_blocks,
            "var_groups": var_groups,
            "providers": providers,
            "presets": presets,
            "counts": counts,
            "chats": chat_list["chats"],
            "pagination": chat_list,
            "has_characters": has_chars,
            "current_character_id": chat.get("character_id"),
            "current_persona_id": chat.get("persona_id"),
            "current_preset_id": preset["id"] if preset else None,
            "active_provider_id": active_provider["provider_id"],
            "active_provider_type": active_provider["provider_type"],
            "enabled_extensions": enabled_extensions,
            "prefs": await load_prefs(db),
            **_summary_ctx(preset),
            **(await _sort_modes(db)),
            **theme_ctx,
        },
    )


@router.get("/partials/message-list/{chat_id}", response_class=HTMLResponse)
async def message_list_partial(
    request: Request,
    chat_id: str,
    ids: str | None = Query(None),
    db: aiosqlite.Connection = Depends(get_db),
):
    messages = await crud.get_lineage_messages(db, chat_id)

    char = None
    persona = None
    preset_blocks = []
    async with db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
        chat_row = await cur.fetchone()
    if chat_row:
        chat = dict(chat_row)
        char = await crud.get_character(db, chat.get("character_id"))
        persona = await crud.get_persona(db, chat.get("persona_id"))
        preset = await crud.get_preset(db, chat.get("preset_id"))
        preset_blocks = preset["blocks"] if preset else []

    _resolve_macros_for_display(messages, char, persona, preset_blocks)
    await _apply_display_regex(db, chat_id, messages)
    enabled_extensions = await db_extensions.get_enabled_extensions(db, chat_id)
    rendered_messages, message_order = _render_set(messages, ids)

    return templates.TemplateResponse(
        request,
        "chat/message-list.html",
        {
            "messages": messages,
            "rendered_messages": rendered_messages,
            "message_order": message_order,
            "chat_id": chat_id,
            "character": char,
            "persona": persona,
            "enabled_extensions": enabled_extensions,
        },
    )


@router.get("/partials/message-toolbars/{chat_id}", response_class=HTMLResponse)
async def message_toolbars_partial(request: Request, chat_id: str, db: aiosqlite.Connection = Depends(get_db)):
    messages = await crud.get_lineage_messages(db, chat_id)
    enabled_extensions = await db_extensions.get_enabled_extensions(db, chat_id)

    return templates.TemplateResponse(
        request,
        "chat/message-toolbars.html",
        {
            "messages": messages,
            "chat_id": chat_id,
            "enabled_extensions": enabled_extensions,
        },
    )


@router.get("/partials/message/{chat_id}/{message_id}", response_class=HTMLResponse)
async def single_message_partial(
    request: Request,
    chat_id: str,
    message_id: str,
    msg_index: int = Query(1),
    is_latest: bool = Query(False),
    db: aiosqlite.Connection = Depends(get_db),
):
    messages = await crud.get_chat_messages(db, chat_id)
    message = next((m for m in messages if m["id"] == message_id), None)
    if not message:
        from fastapi import HTTPException
        raise HTTPException(404, "Message not found")

    char = None
    persona = None
    preset_blocks = []
    async with db.execute("SELECT * FROM chats WHERE id = ?", (chat_id,)) as cur:
        chat_row = await cur.fetchone()
    if chat_row:
        chat = dict(chat_row)
        char = await crud.get_character(db, chat.get("character_id"))
        persona = await crud.get_persona(db, chat.get("persona_id"))
        preset = await crud.get_preset(db, chat.get("preset_id"))
        preset_blocks = preset["blocks"] if preset else []

    _resolve_macros_for_display([message], char, persona, preset_blocks)
    await _apply_display_regex(db, chat_id, [message])
    enabled_extensions = await db_extensions.get_enabled_extensions(db, chat_id)

    return templates.TemplateResponse(
        request,
        "chat/message.html",
        {
            "message": message,
            "chat_id": chat_id,
            "character": char,
            "persona": persona,
            "msg_index": msg_index,
            "is_latest": is_latest,
            "enabled_extensions": enabled_extensions,
        },
    )


@router.get("/partials/message-usage/{chat_id}/{message_id}", response_class=HTMLResponse)
async def message_usage_partial(
    request: Request,
    chat_id: str,
    message_id: str,
    db: aiosqlite.Connection = Depends(get_db),
):
    async with db.execute(
        "SELECT 1 FROM messages WHERE id = ? AND chat_id = ?", (message_id, chat_id)
    ) as cur:
        if not await cur.fetchone():
            raise HTTPException(404, "Message not found")
    rows = await get_message_usage(chat_id, message_id, db=db)
    return templates.TemplateResponse(
        request,
        "modals/message-usage.html",
        {"usage": summarize_usage(rows) if rows else None},
    )


@router.get("/partials/usage-stats", response_class=HTMLResponse)
async def usage_stats_partial(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    rows = await get_usage_totals(db=db)
    sort = (await _sort_modes(db))["usage_sort"]
    return templates.TemplateResponse(
        request,
        "modals/usage-stats.html",
        {"stats": summarize_lifetime(rows, sort=sort), "usage_sort": sort},
    )


@router.get("/partials/regex-scripts", response_class=HTMLResponse)
async def regex_scripts_partial(
    request: Request, preset_id: str = Query(None), db: aiosqlite.Connection = Depends(get_db)
):
    global_scripts = await regex_db.list_scripts(db, scope="global")
    preset_scripts: list[dict] = []
    preset_name = ""
    if preset_id:
        preset_scripts = await regex_db.list_scripts(db, scope="preset", scope_id=preset_id)
        async with db.execute("SELECT name FROM presets WHERE id = ?", (preset_id,)) as cur:
            row = await cur.fetchone()
        preset_name = row["name"] if row else ""
    return templates.TemplateResponse(
        request,
        "modals/regex-list.html",
        {
            "global_scripts": global_scripts,
            "preset_scripts": preset_scripts,
            "preset_id": preset_id,
            "preset_name": preset_name,
        },
    )


@router.get("/partials/regex-scripts/item/{script_id}", response_class=HTMLResponse)
async def regex_script_item_partial(
    request: Request,
    script_id: str,
    open: bool = Query(False),
    db: aiosqlite.Connection = Depends(get_db),
):
    from fastapi import HTTPException

    script = await regex_db.get_script(db, script_id)
    if not script:
        raise HTTPException(404, "Regex script not found")
    return templates.TemplateResponse(
        request, "modals/regex-item.html", {"script": script, "open": open}
    )


@router.get("/partials/structured-responses", response_class=HTMLResponse)
async def structured_responses_partial(
    request: Request, preset_id: str = Query(None), db: aiosqlite.Connection = Depends(get_db)
):
    global_responses = await structured_db.list_responses(db, scope="global")
    preset_responses: list[dict] = []
    preset_name = ""
    if preset_id:
        preset_responses = await structured_db.list_responses(
            db, scope="preset", scope_id=preset_id
        )
        async with db.execute("SELECT name FROM presets WHERE id = ?", (preset_id,)) as cur:
            row = await cur.fetchone()
        preset_name = row["name"] if row else ""
    return templates.TemplateResponse(
        request,
        "modals/structured-list.html",
        {
            "global_responses": global_responses,
            "preset_responses": preset_responses,
            "preset_id": preset_id,
            "preset_name": preset_name,
        },
    )


@router.get("/partials/chat-search", response_class=HTMLResponse)
async def chat_search_partial(
    request: Request,
    q: str = Query(""),
    character_id: str | None = Query(None),
    db: aiosqlite.Connection = Depends(get_db),
):
    query = q.strip()[:120]
    rows = await crud.search_messages(db, query, character_id) if query else []
    return templates.TemplateResponse(
        request,
        "modals/chat-search-lane.html",
        {"query": query, "results": rows, "max_results": MAX_RESULTS},
    )


@router.get("/partials/chat-list", response_class=HTMLResponse)
async def chat_list_partial(
    request: Request,
    character_id: str = Query(None),
    current_chat_id: str = Query(None),
    page: int = Query(1),
    db: aiosqlite.Connection = Depends(get_db),
):
    chat_list = await crud.get_chats_sidebar(db, character_id, page=page, page_size=_chat_page_size(request))
    has_chars = await crud.has_characters(db)

    return templates.TemplateResponse(
        request,
        "chat/chat-list.html",
        {
            "chats": chat_list["chats"],
            "pagination": chat_list,
            "current_chat_id": current_chat_id,
            "has_characters": has_chars,
            "oob_pager": True,
        },
    )


@router.get("/partials/selection-state", response_class=HTMLResponse)
async def selection_state_partial(
    request: Request,
    chat_id: str = Query(None),
    preset_id: str = Query(None),
    character_id: str = Query(None),
    persona_id: str = Query(None),
    page: int = Query(1),
    setup: int = Query(0),
    db: aiosqlite.Connection = Depends(get_db),
):
    """Render every selection-dependent pane as one OOB-swap response.

    Selection ids come from the client's StateManager (single source of
    truth) as query params. applyX awaits the persist PATCH before calling
    this, so the chat list reads the committed chats.persona_id.
    """
    presets = await crud.get_presets(db)
    preset = await crud.get_preset(db, preset_id) if preset_id else None
    blocks = preset["blocks"] if preset else []
    _, regular_blocks, var_groups = partition_blocks(blocks)

    character = None
    persona = None
    if setup:
        character = await crud.get_character(db, character_id) if character_id else None
        persona = await crud.get_persona(db, persona_id) if persona_id else None
        if persona is None:
            persona = await crud.get_persona(db)
        if persona:
            await crud.attach_images([persona], db)
    counts = await crud.get_counts(db, character_id or None, persona_id or None)
    chat_list = await crud.get_chats_sidebar(db, character_id or None, page=page, page_size=_chat_page_size(request))
    providers = await crud.get_providers(db)
    has_chars = await crud.has_characters(db)
    active_provider = await crud.get_active_provider(db)

    return templates.TemplateResponse(
        request,
        "chat/selection-state.html",
        {
            "chat_id": chat_id,
            "current_chat_id": chat_id,
            "character": character,
            "persona": persona,
            "presets": presets,
            "current_preset_id": preset_id,
            "preset": preset,
            "preset_blocks": regular_blocks,
            "var_groups": var_groups,
            "counts": counts,
            "providers": providers,
            "chats": chat_list["chats"],
            "pagination": chat_list,
            "has_characters": has_chars,
            "active_provider_id": active_provider["provider_id"],
            "active_provider_type": active_provider["provider_type"],
            "include_setup": bool(setup),
            **_summary_ctx(preset),
        },
    )


@router.get("/partials/preset-selector", response_class=HTMLResponse)
async def preset_selector_partial(request: Request, chat_id: str, db: aiosqlite.Connection = Depends(get_db)):
    presets = await crud.get_presets(db)
    current_preset_id = None
    async with db.execute("SELECT preset_id FROM chats WHERE id = ?", (chat_id,)) as cur:
        row = await cur.fetchone()
        if row:
            current_preset_id = row["preset_id"]
    return templates.TemplateResponse(
        request,
        "presets/preset-selector.html",
        {
            "presets": presets,
            "chat_id": chat_id,
            "current_preset_id": current_preset_id,
        },
    )


@router.get("/partials/presets-modal", response_class=HTMLResponse)
async def presets_modal_partial(
    request: Request, chat_id: str = "", db: aiosqlite.Connection = Depends(get_db)
):
    presets = await crud.get_presets(db)
    current_preset_id = None
    if chat_id:
        async with db.execute("SELECT preset_id FROM chats WHERE id = ?", (chat_id,)) as cur:
            row = await cur.fetchone()
        if row:
            current_preset_id = row["preset_id"]
    return templates.TemplateResponse(
        request,
        "modals/presets.html",
        {"presets": presets, "current_preset_id": current_preset_id},
    )


@router.get("/partials/preset-variables/{preset_id}", response_class=HTMLResponse)
async def preset_variables_partial(request: Request, preset_id: str, db: aiosqlite.Connection = Depends(get_db)):
    blocks = await crud.get_preset_blocks(db, preset_id)

    var_groups = {}
    for b in blocks:
        if b["block_type"] == "variable":
            group_name = variable_group_name(b["name"])
            var_groups.setdefault(group_name, []).append(b)

    return templates.TemplateResponse(
        request, "presets/preset-variables.html", {"preset_id": preset_id, "var_groups": var_groups}
    )


@router.get("/partials/preset-variables/{preset_id}/group/{group_name}", response_class=HTMLResponse)
async def preset_variables_group_partial(
    request: Request, preset_id: str, group_name: str, db: aiosqlite.Connection = Depends(get_db)
):
    blocks = await crud.get_preset_blocks(db, preset_id)

    vblocks = [
        b for b in blocks
        if b["block_type"] == "variable" and variable_group_name(b["name"]) == group_name
    ]

    return templates.TemplateResponse(
        request,
        "presets/var-group.html",
        {"preset_id": preset_id, "vname": group_name, "vblocks": vblocks},
    )


@router.get("/partials/prompt-arranger/{preset_id}", response_class=HTMLResponse)
async def prompt_arranger_partial(
    request: Request,
    preset_id: str,
    character_id: str = Query(None),
    persona_id: str = Query(None),
    db: aiosqlite.Connection = Depends(get_db),
):
    blocks = await crud.get_preset_blocks(db, preset_id)

    counts = await crud.get_counts(db, character_id or None, persona_id or None)

    regular_blocks = [b for b in blocks if b["block_type"] != "variable"]

    async with db.execute(
        "SELECT settings_json FROM presets WHERE id = ?", (preset_id,)
    ) as cur:
        preset_row = await cur.fetchone()
    summary_settings = summary_config(
        blocks, preset_row["settings_json"] if preset_row else None
    )

    return templates.TemplateResponse(
        request,
        "presets/prompt-arranger.html",
        {
            "blocks": regular_blocks,
            "preset_id": preset_id,
            "counts": counts,
            "providers": await crud.get_providers(db),
            "macro_definitions": MACRO_DEFINITIONS,
            "special_tokens": SPECIAL_TOKENS,
            "summary_settings": summary_settings,
            "default_summary_instruction": DEFAULT_SUMMARY_INSTRUCTION,
            "default_summary_template": DEFAULT_SUMMARY_TEMPLATE,
        },
    )


@router.get("/partials/prompt-arranger/{preset_id}/block/{block_id}", response_class=HTMLResponse)
async def prompt_arranger_block_partial(
    request: Request,
    preset_id: str,
    block_id: str,
    character_id: str = Query(None),
    persona_id: str = Query(None),
    db: aiosqlite.Connection = Depends(get_db),
):
    blocks = await crud.get_preset_blocks(db, preset_id)
    block = next((b for b in blocks if b["id"] == block_id), None)
    if not block:
        from fastapi import HTTPException
        raise HTTPException(404, "Block not found")

    counts = await crud.get_counts(db, character_id or None, persona_id or None)

    return templates.TemplateResponse(
        request,
        "presets/prompt-block.html",
        {"block": block, "preset_id": preset_id, "counts": counts},
    )


@router.get("/partials/providers-modal", response_class=HTMLResponse)
async def providers_modal_partial(request: Request, db: aiosqlite.Connection = Depends(get_db)):
    providers = await crud.get_providers(db)
    active_provider = await crud.get_active_provider(db)
    from .providers import BALANCE_CONFIG

    # Also fetch whether global secrets exist (just boolean presence, never the raw key)
    secrets_present = {}
    async with db.execute("SELECT name FROM secrets") as cur:
        for row in await cur.fetchall():
            secrets_present[row["name"]] = True

    return templates.TemplateResponse(
        request,
        "modals/providers.html",
        {
            "request": request,
            "providers": providers,
            "secrets": secrets_present,
            "balance_types": tuple(BALANCE_CONFIG),
            "active_provider_id": active_provider["provider_id"],
            **(await _sort_modes(db)),
        },
    )


@router.get("/partials/secrets", response_class=HTMLResponse)
async def secrets_partial(request: Request, pick: bool = False, db: aiosqlite.Connection = Depends(get_db)):
    async with db.execute("SELECT name, value FROM secrets ORDER BY name") as cur:
        secrets = [{"name": r["name"], "preview": secret_preview(r["value"])} for r in await cur.fetchall()]
    return templates.TemplateResponse(
        request,
        "modals/secrets.html",
        {"request": request, "secrets": secrets, "pick": pick},
    )


@router.get("/partials/characters-modal", response_class=HTMLResponse)
async def characters_modal_partial(
    request: Request, current_character_id: str = "", db: aiosqlite.Connection = Depends(get_db)
):
    characters = await crud.get_characters(db)
    return templates.TemplateResponse(
        request,
        "modals/characters.html",
        {
            "request": request,
            "characters": characters,
            "current_character_id": current_character_id,
            **(await _sort_modes(db)),
        },
    )


@router.get("/partials/personas-modal", response_class=HTMLResponse)
async def personas_modal_partial(
    request: Request, current_persona_id: str = "", db: aiosqlite.Connection = Depends(get_db)
):
    personas = await crud.get_personas(db)
    return templates.TemplateResponse(
        request,
        "modals/personas.html",
        {
            "request": request,
            "personas": personas,
            "current_persona_id": current_persona_id,
            **(await _sort_modes(db)),
        },
    )


@router.get("/partials/export-entities", response_class=HTMLResponse)
async def export_entities_partial(
    request: Request,
    type: str = Query(...),
    filter: str = Query(""),
    db: aiosqlite.Connection = Depends(get_db),
):
    if type == "characters":
        entities = await crud.get_characters(db)
    elif type == "personas":
        entities = await crud.get_personas(db)
    elif type == "presets":
        entities = await crud.get_presets(db)
    else:
        entities = []

    f = filter.lower()
    if f:
        entities = [e for e in entities if f in (e.get("name") or "").lower()]

    return templates.TemplateResponse(
        request,
        "modals/export-entities.html",
        {
            "request": request,
            "entities": entities,
            "etype": type,
        },
    )


@router.get("/partials/character-card/{char_id}", response_class=HTMLResponse)
async def character_card_partial(
    request: Request,
    char_id: str,
    current_character_id: str = "",
    db: aiosqlite.Connection = Depends(get_db),
):
    from fastapi import HTTPException

    char = await crud.get_character(db, char_id)
    if not char:
        raise HTTPException(status_code=404)
    await crud.attach_images([char], db)
    return templates.TemplateResponse(
        request,
        "modals/character-card.html",
        {
            "char": char,
            "current_character_id": current_character_id,
            "request": request,
        },
    )


@router.post("/partials/character-greeting/{char_id}", response_class=HTMLResponse)
async def character_greeting_partial(
    request: Request,
    char_id: str,
    action: str = Form("render"),
    greeting: str = Form(""),
    greetings_json: str | None = Form(None),
    greeting_idx: int = Form(0),
    db: aiosqlite.Connection = Depends(get_db),
):
    from fastapi import HTTPException

    if greetings_json is None:
        char = await crud.get_character(db, char_id)
        if not char:
            raise HTTPException(status_code=404)
        greetings = greetings_from_card(char.get("card"))
        idx = 0
    else:
        greetings = parse_greetings_json(greetings_json) or []
        idx = max(0, greeting_idx)
        greetings = merge_greeting_into_list(greetings, idx, greeting)

    focus = False
    if action == "prev":
        idx = max(0, min(idx, len(greetings) - 1) - 1)
    elif action == "next":
        idx = min(len(greetings) - 1, idx + 1)
    elif action == "add":
        greetings.append("")
        idx = len(greetings) - 1
        focus = True
    elif action == "delete":
        if greetings:
            greetings.pop(min(idx, len(greetings) - 1))
        idx = min(idx, len(greetings) - 1)
        idx = max(0, idx)

    return templates.TemplateResponse(
        request,
        "modals/greeting-section.html",
        {
            "prefix": "char",
            "char_id": char_id,
            "greetings": greetings,
            "greeting_idx": idx,
            "focus": focus,
            "entity_name": "Character",
            "request": request,
        },
    )


@router.get("/partials/char-blocks/{char_id}", response_class=HTMLResponse)
async def char_blocks_partial(
    request: Request, char_id: str, db: aiosqlite.Connection = Depends(get_db)
):
    blocks = await crud.load_entity_blocks(db, "char_blocks", "character_id", char_id)
    return templates.TemplateResponse(
        request,
        "modals/char-blocks-list.html",
        {"char_id": char_id, "blocks": blocks},
    )


@router.get("/partials/char-block/{char_id}/{block_id}", response_class=HTMLResponse)
async def char_block_partial(
    request: Request,
    char_id: str,
    block_id: str,
    db: aiosqlite.Connection = Depends(get_db),
):
    from fastapi import HTTPException

    async with db.execute(
        "SELECT * FROM char_blocks WHERE id = ? AND character_id = ?", (block_id, char_id)
    ) as cur:
        row = await cur.fetchone()
    if not row:
        raise HTTPException(404, "Block not found")
    block = dict(row)
    await crud.attach_images([block], db)
    return templates.TemplateResponse(
        request,
        "modals/char-block-item.html",
        {"char_id": char_id, "block": block},
    )


@router.get("/partials/persona-modal-card/{persona_id}", response_class=HTMLResponse)
async def persona_modal_card_partial(
    request: Request,
    persona_id: str,
    current_persona_id: str = "",
    db: aiosqlite.Connection = Depends(get_db),
):
    from fastapi import HTTPException

    p = await crud.get_persona(db, persona_id)
    if not p:
        raise HTTPException(status_code=404)
    await crud.attach_images([p], db)
    return templates.TemplateResponse(
        request,
        "modals/persona-card.html",
        {
            "p": p,
            "current_persona_id": current_persona_id,
            "request": request,
        },
    )
