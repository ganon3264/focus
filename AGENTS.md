# Focus

Single-user local chat front end for LLM characters. FastAPI (async) + aiosqlite,
Jinja2, HTMX 2 + Alpine 3, Tailwind v4, uv + hatchling. Python tests are pytest;
JS tests are plain Node scripts.

Companions — read the owner of the area instead of re-deriving it here:

- `UI.md` — CSS layers, modal chassis/bands, geometry, layout traps. Wins over this
  file if they disagree.
- `PLUGINS.md` — unified plugin manifest, stdin/stdout contract, actions, triggers.

## Run and test

    ./start.sh                          # vendor sync -> tailwind build -> uv run main.py
    ./test.sh                           # uv sync --locked --group dev, then pytest
    ./test.sh tests/units/test_cache.py # one Python test file
    ./test.sh --cov=focus --cov-report=term-missing  # optional coverage report
    node tests/frontend/test-x.js       # one JS test; helpers.js has DOM mocks

`.venv` belongs to the user — never delete/rebuild it. Use
`UV_PROJECT_ENVIRONMENT=/workspace/.venv-agent` for every `uv sync`/`uv run`/pytest/
server command; run `UV_PROJECT_ENVIRONMENT=/workspace/.venv-agent uv sync --locked
--group dev` first if `.venv-agent` is missing/stale. Don't call
`.venv-agent/bin/python` directly.

`static/tailwind.css` is generated and gitignored — rebuild after CSS/template changes.
`tests/frontend/grid-audit.js` is Playwright against a running server; not part of
`./test.sh`.

## Tests

Assert outcome, never implementation: a test that breaks when a helper is renamed, a
file moves, a class is reordered or a table is edited — while behaviour is unchanged —
is worse than no test. `tests/api/` drives HTTP + DB state; `tests/units/` calls public
entry points; `tests/frontend/` evals modules and reads DOM/requests.

Banned: mirror tests (hand-copied production tables/constants/paths asserted back),
`_private_helper(...)` when a public path reaches the same outcome, `typeof fn ===
'function'` smoke, spies on stubs, `class="a b c"`/`style="display: …"` substring
asserts (parse the node or use `data-ui` hooks), source-position/py_compile checks,
and log/toast/error copy (assert the record/event/toast fired). Don't copy upstream
API payloads into tests — map incoming shape, assert our output; only generated
fixture-sync copies are allowed.

USER'S NOTE: If a test needs a mirror of the code to function, it is not a valid
test; it asserts incorrect behaviour and discourages refactors.

## Layout

    main.py             app entry; serves /assets (check_dir=False) and /static
    focus/core/         database, models, macros, media, message_render, paths,
                        card_parser, segments, tracked_fields, prefs, retry,
                        progress_stream, request_transforms, regex_scripts, summary,
                        search, usage_stats, cache, clock, sse, uploads, greetings,
                        logger
    focus/generation/   registry, accumulator, context, provider, persistence,
                        engine, hooks, transport
    focus/db/           CRUD per domain, _core, settings, prefs, cleanup
    focus/providers/    base, registry, profile, quirks, schema, config, adapters
    focus/routers/      pages, chats, stream(+_utils), presets, providers, settings,
                        themes, plugins, backup, exchange, regex_scripts,
                        characters, personas, share
    focus/plugins/      models, loader, runner, actions, triggers, builtin, tools, executor
    focus/              crud.py, exchange*.py, prompt_chain.py, backup.py, share.py
    templates/          full pages
    partials/           HTMX fragments; every modal owns its shell in partials/modals/
    static/css/         variables, tokens, base, animations, surfaces/*, primitives
    static/js/          core/ messages/ modals/ ui/ features/ utils/
    static/fonts/ static/vendor/            self-hosted faces; vendor libs
    assets/ data/ plugins/                  media, focus.db/backups, plugin folders
    tests/              api/ units/ frontend/ e2e/

## Frontend core

State — `core/state-manager.js` owns `character_id`, `persona_id`, `preset_id`,
`provider_id`, `provider_type`. Setters `.setCharacter/.setPersona/.setPreset/
.setProvider(id, type)` accept null. Ids persist to the chat row, except no-op with no
chat (chatless greeter) and provider, which persists via
`PUT /api/settings/active-provider`. `getAll()` returns those five keys only;
`chat_id`/`multimodal_enabled` need `.get()`. `.on` gets `{prev, value}` for entities
and `{prevId, prevType, id, type}` for provider.

Refresh — `core/refresh.js` maps resources to surfaces; mutation sites declare what
they wrote. `Refresh.changed(...resources)` coalesces per tick, skips surfaces already
`covers`-ed, runs the rest; `Refresh.mutate(url, opts, {changed})` writes through
`hxFetch` and invalidates only on `res.ok`; `Refresh.load(surface)` forces one. A
surface is `{deps, load, guard?, when?, covers?}`; `guard: 'not-streaming'` is applied
centrally. Never call `changed()` from a loader. In-place list editors update their own
row; backup restore/import replace arbitrary entities and hard-reload.

Actions — `core/actions.js` delegates `data-action="fnName"` (globals/dotted paths)
over click/submit/change/input; on `<form>` it fires for submit only. Message toolbar
buttons read context from `closest('.message')` data attributes.

Modals — `ui/modal.js` owns lifecycle as `ModalController`
(`open/close/closeTop/isOpen/isDirty/setDirty/refresh/onOpen`; `openModal`/
`closeModal` wrappers) over `modal_shell`. Toggle `hidden`, never `style.display`.
Every modal owns its shell in `partials/modals/`; `partials/chat/modals.html` only
includes them. Lazy list modals keep a thin shell beside their body partial. z-index:
`--z-modal` 50 → `--z-modal-sub` 100 → `--z-overlay` 10000 → `--z-max` 10010; a shell
stacking over its opener passes explicit `z_index` (`modal-text-expander` 2000 over
`modal-summary-settings` 1000). Dirty tracking is opt-in via
`modal_shell(dirty_fields=…, dirty_label=…)`; save handlers close with
`closeModal(id, {discard: true})`.

Prefs — `focus/core/prefs.py` is the closed set (`DEFAULTS`, `CHOICES`, `normalize`),
`focus/db/prefs.py` stores one JSON blob; `GET/PUT /api/settings/prefs`, `DELETE`
restores defaults. `window.PREFS` is embedded in the page; `core/prefs.js` loads in
`base.html`'s head before paint. `Prefs.get/set/reset()` is the only client API: `set`
applies optimistically, adopts the server's normalized answer, rolls back/toasts on
failure, fires `prefs-changed` once per settled key. Tab is server-rendered
(`data-pref` + `actionSetPref`), no Save verb, one Restore Defaults in foot. New prefs
need a default in `DEFAULTS` plus a row — no reset branch/per-row sync. Prefs are
display/input only; anything changing provider input belongs to preset/chat.

Toasts — `ui/notifications.js` over `#toast-container` in `base.html`.
`showToast(msg, {type, duration|id, maxChars})`, `showInfoToast`,
`showSuccessToast`, `showErrorToast` (persists, Copy/Close), `showImportToast`,
`hideToast`, `hideErrorToast`, `hideInfoToast`, `hideAllToasts`. Dedup by id or
type+message, five visible max, never block with `alert()`.

SSE — `core/sse.js::readEventStream(response, onPayload)` is the only read loop
(return `true` to stop/cancel); `streamProgress(url, opts, onEvent)` interprets
`progress | done | error` for maintenance work with one id-keyed live toast. Server
side is `focus/core/progress_stream.py::progress_stream(run)`; work takes
`async progress(label, current=0, total=0)`.

## Messages

Identity — `messages/message-identity.js` maps bare id ↔ node `#message-<id>`
(`domId()`/`node()`) and pruned stub `.message-placeholder[data-msg-id]`
(`placeholder()`). Pruner `_pruned` map is keyed by bare id; `_forgetPruned(id)` drops
stale entries. Never write either form by hand.

List — `message-refresh.js::refreshMessageList(chatId, changedIds)` fetches the server
partial and reconciles in place (reuse/reorder/insert/drop), keeping scroll, open
reasoning and pruned stubs. `refreshMessagesAfterStream`/`refreshChatMessages`
delegate; `refreshSingleMessage` is the one-node path.
`post-process.js::processMessageList(container)` is the single post-render pass
(markdown, reasoning buttons, timestamps, delete-mode chrome, send/continue state,
`ChatScroll.init()`). Fetch partials with `hxFetch`. Never htmx-swap `#message-list`.

Segments — message is `text | reasoning | tool_boundary` (`segments_json`). Chrome has
one markup source: macros in `templates/macros.html` → inert `<template>`s in
`partials/chat/message-templates.html`; JS builders only clone/fill. Fixture
`tests/frontend/fixtures/message-templates.html` is guarded by
`test_message_template.py`. Use `preserveOpenStates()` for in-place re-renders; fresh
server nodes start folded.

Scroll — `ui/scroll-manager.js` (`ChatScroll`) is the only writer. It measures
`distance()` from scroller bottom (1px subpixel slack) and `pin()`s; steady state is
pinned. Growth is the only signal: `ResizeObserver` on `#message-list` calls
`onGrowth()`, so no SSE handler scrolls. `follows()` is the one predicate ("may growth
move the view": mode `always` / `pinned` at bottom / `disabled`); every pin site asks
it. `unpin()` is called from a synchronous `scroll` listener and when an older
reasoning block unfolds. First observer callback is the landing scroll and stands down
when `?at=` names a search hit. `init()` is idempotent and re-arms on a replaced list
node. (`ui/chat-controls.js` also calls `scrollIntoView` once on a fresh skeleton —
the only other writer.) Mode comes from `follow_stream`.

Reasoning — `messages/reasoning-utils.js::setReasoningOpen(msg, open)` is the one
writer of the first (headless) block: message class `reasoning-open` + `hidden` on
body. `reasoning_open` gates it: `reasoningOpensOnStream()` opens the live block once
when it appears (later blocks are `details`); `reasoningStaysOpen()` makes the
post-stream refresh re-open the server node (server-rendered folded).

Streaming — `core/generation-session.js` owns AbortController, active flag, streaming
id, SSE read loop and stop ladder. API `Generation.begin(chatId, asstDiv, opts)`,
`.stop()`, `.cancel()` (silent, on provider change), `.isActive()`, `.streamingId()`.
Stop POSTs `/api/stop-generation/{id}` with 4s timeout and waits for normal `done`;
POST failure or 8s silence hard-aborts (Starlette cancels generator; server persists
partial). A 404 means already finished. `messages/stream-events.js` holds `StreamState`
per run and `HANDLERS` behind `dispatchStreamEvent()`; handlers record outcomes on
state and never throw. Token renders are rAF-coalesced and throttled past 4KB
(`renderInterval()`). `finalizeStreamRender()` force-flushes before post-stream refresh
and calls `syncStreamingView` — buffered `token`+`done` land in one tick.
`generation-ui.js` owns send/stop buttons and `clearStaleContent()`; pending rail is
markup-side (`showMessagePending`/`hideMessagePending`); ticker phase changes
`--tick-color`/`--tick-rate` (`playbackRate` via `applyTickRate`).

## Chat surfaces

Search is a modal (`features/chat-search.js`, ids `#chat-search-field`,
`#chat-search-scope`, `#chat-search-lane`, `[data-ui="search-readout"]`; 180 ms
debounce). Matching is FTS5: `message_fts` (porter + unicode61, `variant_id`
UNINDEXED) fed by triggers on `message_variants`; only update/delete triggers delete
by `variant_id` (full scan would make import quadratic). `core/search.py::match_query()`
builds quoted prefix tokens ANDed; `crud.search_messages` ranks by `bm25` (best first,
40 max, active variant, live chats only). FTS5 snippets carry `\x02`/`\x03` markers
that `render_snippet()` escapes into `<mark>`. `init_db` backfills pre-trigger DBs. A
hit links to `/chat/{id}?at={message_id}`; that param owns the landing position.

Usage — `core/usage_stats.py`: `summarize_usage(rows)` for one message (a bubble can
sum several provider calls; per-call rows are a disclosure) and
`summarize_lifetime(rows)` grouped per provider/model for System → Usage. Read-only
tallies of what DB still holds; `cost` only covers providers that report it.

Custom character blocks are prompt-side only (preset `char_blocks` sentinel splices
them), so editing doesn't invalidate messages. Server-rendered
(`GET /partials/char-blocks/{char_id}`, row `GET /partials/char-block/{char_id}/
{block_id}`, order `POST /api/characters/{char_id}/blocks/reorder`); every edit saves
immediately, no Save verb. Wire Sortable and count from `htmx:afterSwap`; scope count
to `#modal-edit-character` (same `data-ui` hook on editor door).

First launch — chatless greeter is setup checklist until an active provider, preset
and character exist, then welcome pane. Only those three are rows (`data-setup-step`);
persona is a note under CTA; nothing matches on copy. It is a Refresh surface,
OOB-swapped on every resource change, so a create must declare what it created or the
guide keeps claiming unstarted.

Option picker — `ui/option-picker.js` `openOptionPicker(options, title, cb)`, one
searchable list for OpenRouter route/quant, character theme, etc.; value lands in a
hidden input + display span.

## Generation server side

`/api/stream` always answers `text/event-stream`; payloads are `{"type": …}`: `start |
token | meta | retry | tool_calls | tool_result | plugin | debug | done | error`.
Reasoning rides `meta` with `field: "reasoning"`. `usage`/`superseded` stay internal;
superseded runs close silently. `done` carries `finish_reason`, canonicalised by
`finish_reason()` in `focus/generation/engine.py` (OpenAI `length` + Gemini `MAX_TOKENS` → `length`, one info toast).
Dispatch is `HANDLERS[type]`; unknown types warn.

- `focus/generation/registry.py` tracks active generations: `_active_generations`
  maps `message_id → ActiveGeneration` (`chat_id`, `provider_id`, stop event,
  `superseded`). New generation supersedes any other in chat; editing/deleting a
  provider stops its runs (`stop_generations_for_provider`).
- Buffered mode: with `stream_enabled` off, `run_generation` makes a non-streaming
  call and replays finished text as one `token` before `done` — retry/error feedback
  still reaches client, no partial content shown.
- Auto-retry (`focus/core/retry.py`): failures before first token retry with backoff +
  `Retry-After`, per tool iteration; after any token failure is surfaced. Config
  `config_json["retry"]`; defaults 5 retries, 2s base, 20s max delay, 120s hard cap per
  delay, 180s budget per generation; 429s retry only with `on_rate_limit` (off).
  Each attempt emits `retry` (`attempt`, `max`, `delay`, `kind`, `status`, `reason`) as
  one live `gen-retry` toast. Empty completion is an error, never a retry.
  `error_reason()` prefers SDK `.message`.
- Checkpoints (`focus/generation/persistence.py`): `maybe_checkpoint()` at most once
  per `CHECKPOINT_INTERVAL_SECS` (wall clock), forced at tool boundaries;
  `done`/`error` run final save; disconnect persists via `finalize_detached`
  (shielded cancel scope, own connection).
- Plugins: `run_generation` loops up to `max_tool_iterations` (default 25, `0` =
  unlimited, else clamp 1–100). Stream → detect `tool_calls` → execute → emit
  `tool_result` → loop. Finite cap still emits `done`. Unified plugin system under
  `focus/plugins/` (`PLUGINS.md`): folders under `plugins/` with `plugin.json`, plus
  Python-registered builtins (`read_file`, `list_dir`, `read_image`, `execute_shell`).
  A plugin with a `tool` block is LLM-callable; triggers/manual/llm share one envelope
  and result contract. Tool actions (`create_swipe`, `patch`) are deferred to finalize;
  `stop: true` ends with `finish_reason: "plugin_stop"`. Plugin results surface as
  `plugin` SSE events. `triggers: ["stream"]` plugins observe a live generation via a
  long-lived NDJSON subprocess (`focus/plugins/stream.py`), observer-only, buffered mode
  feeds the full text as one token.
- Continue: `prepare_generation_messages()` appends prefill to API context;
  `run_generation_with_prefill()` synthesizes existing text as events for providers
  that don't echo it, so stream carries full text and client never seeds content
  (binds existing `.message-content` as first segment). `echoes_prefill` is a per-type
  default.
- Meta fields use `focus/core/tracked_fields.py::TRACKED_FIELDS`; each has `merge`
  (`append`/`index`) and `stream_to_sse`; only flagged fields reach the wire.

## Prompt pipeline

`focus/prompt_chain.py::assemble_prompt` builds preset blocks, applies macros, runs
prompt-side regex on resolved history before in-chat block injection (so depth counts
real turns), splices compaction sections, then `{{media:…}}`. Wire quirks run after in
`providers/quirks.py`.

Macros — `focus/core/macros.py`: `build_base_macros()` and `MACRO_DEFINITIONS` stay in
sync (`test_keys_match_build_base_macros`). `apply_macros` walks document order in one
pass, repeated up to `MACRO_MAX_PASSES` for chained output: setvars apply where they
appear, `{{if}}` uses values in force there, only winning branch evaluates. ST block
syntax supported (`{{setvar k}}…{{/setvar}}`, `{{if}}…{{else}}…{{/if}}`, `{{#if}}`
preserves whitespace); falsy is ST's five strings (`""`, `false`, `0`, `off`, `no`),
never Python truthiness. `{{pick}}`/`{{roll}}` seed from `_chat_id`. Macros 2.0
operators unsupported on purpose. Compaction sections pre-seeded as
`\x00section:<name>\x00` (`section_token()`), spliced by `_splice_sections`, stripped
from plain text (`strip_section_tokens`) — never reach provider.

Regex — `focus/core/regex_scripts.py`, Python on both sides: prompt assembly and
display render (`pages._apply_display_regex`, after macros). Stored content never
mutated. Targets `apply_prompt`, `apply_display`, `as_block` (forces display +
collapsible block); no bake mode. Order: global scripts then preset scripts,
drag-ordered within scope (`resolve_for_chat`). `min_depth`/`max_depth` count from
newest real message (`-1` unlimited), skip synthetic turns; `placement` gates segment.
Each text runs in a thread under `REGEX_TIMEOUT` (`MAX_INPUT_LENGTH` caps input,
including Test via `POST /api/regex-scripts/preview`). `scope_id` is polymorphic and
in `exchange_remap.POLYMORPHIC_FK_COLUMNS`.

Compaction — `focus/core/summary.py` + `focus/routers/chats.py`.
`summary_config(preset_blocks, settings)` is the single resolver (`active`,
`instruction`, `keep`, `max_tokens`, `provider_id`) from
`presets.settings_json["summary"]`; resolve `active` with blocks (disabled Summary
block turns compaction off). `POST /api/chats/{id}/summarize` runs one ephemeral
generation and forks a child (`chat_summaries.covered_to_position`,
`chats.parent_chat_id`/`summary_id`); `GET`/`PUT` read/edit chunks; cancel is
`POST …/summarize/stop`, one run per chat. Sections `{{summary}}`, `{{summary_pins}}`
(pinned turns verbatim), `{{summary_messages}}` (last `keep` turns),
`{{summary_media}}`; no summary block → `_default_summary_message` next to chat
history. Pins are manual (`PUT /api/chats/{id}/messages/{id}/pin`), travel as
`_pinned`, stripped before wire with `_greeting` + `internal` tool flag. Export carries
lineage.

## Providers

Adapters subclass `BaseProvider`, declare `type`/`profile`, self-register via
`__init_subclass__`; `create_provider` is registry lookup + `from_row()`.
`stream_complete(self, messages, **kwargs)` always yields the same event stream;
`stream` selects upstream mode — `stream=False` replays one complete call as
`token`/`meta`/`tool_calls`/`usage`/`done` (`openai_compat` branches inline,
`google_base` dispatches `_do_stream` vs `_do_generate`). `to_provider_tools()`
converts `ToolSpec` to OpenAI shape.

Catalogue — adapters own cached raw model lists: `fetch_models()` raw call,
`cached_models(refresh=False)` shared cache behind `POST /api/providers/fetch_models`
(manual refresh sends `refresh: true`), `model_entry()` reads same entry
stale-while-refresh for capabilities/quirks. `shared_catalogue = True` for public
key-independent catalogues (OpenRouter, NanoGPT); else key by type, base_url, key
(Vertex adds project/region). `TTLCache` single-flights in-flight fetches;
`MODEL_CACHE_TTL` 24h. Never add a second model cache.

Quirks/caching — `providers/quirks.py` owns ordered `QUIRKS` (predicate + transform)
run by `apply_request_quirks()` before each call. Add a function + entry, never an
`if type ==` ladder; pure transforms in `focus/core/request_transforms.py`.
`stream_utils.prepare_generation_messages` delegates. `supports_ephemeral_cache` says
caching exists; `cache_breakpoint_models` says how — `ephemeral_cache` injects
`cache_control` only for model prefixes the transport profile lists (OpenRouter relays
Anthropic + Gemini, NanoGPT only Anthropic). Request-body flag caching leaves messages
alone (`FIXED_CACHE_TTL_MODELS` drops `ttl` for Gemini, which honours only last
breakpoint and fixed 5-minute TTL). Native Google providers use Gemini implicit
caching, no breakpoints.

Schema — `providers/schema.py::provider_schema()` (lru-cached per process) is embedded
as `window.PROVIDER_SCHEMA` for `core/provider-schema.js`: defaults, effort options,
forward/visible fields, capabilities, form config, labels. Ordered types from
`provider_type_options()`. Sampler getters, `sampler-defaults.js`, form visibility,
continue-button visibility and prompt-cache predicate read it — add per-type UI facts
there, not JS conditionals. `capability_filtered_keys()` filters sampler keys.

Provider records — `core/provider-store.js` (`ProviderStore`) is client SSOT, seeded in
page and refreshed after CRUD. Selection ids stay in `StateManager`; store owns only
records. Never reintroduce a page-load snapshot.

Keys — `secrets` is a reusable library (`GET/POST /api/providers/secrets`,
`DELETE /api/providers/secrets/{name}`). Provider stores ordered refs (`SECRET:<name>`)
or raw values in `config.api_keys`, `config.active_key` names the one in use
(`provider_key_refs`/`active_key_ref`, switched by
`POST /api/providers/{id}/active-key`); legacy `api_key` is a one-element fallback.
Values never leave server — list carries masked preview only. Picker is
`partials/modals/secrets.html` via `GET /partials/secrets?pick=1`; new key is its own
stacked form.

Shared payloads live in a shared module delivered through the adapter
(`google_safety.py` used by both Google adapters and OpenRouter quirk) rather than
importing another SDK.

## Themes and assets

Themes are rows in `themes` (built-ins `is_system` with fixed `builtin-*` ids, editable
in place; custom CRUD `/api/themes`; only custom delete;
`POST /api/themes/{id}/reset` restores built-in seed). `migrate_builtin_themes`
repaints a built-in only while it matches old seed. Two global slots,
`dark_theme_id`/`light_theme_id`, via `PUT /api/settings/theme {slot, theme_id}`. App
follows `prefers-color-scheme`; effective theme is `characters.theme_id ?? (dark ? dark
slot : light slot)`. `window.THEMES` + `window.THEME_STATE` embedded server-side;
`base.html` paints before first paint (localStorage only fallback).
`core/theme-palette.js` is the one palette resolver behind pre-paint and
`ui/theme-manager.js`: derives `--text-on-accent` from accent luminance, sets
`html[data-tone]` from palette `--bg`. `variables.css` reads tone to swap material
recipes (light plates outline + cast line, recesses darken, scrim 42%).
`--text-on-danger` is separate and fixed white. Theme preview never saved — dirty state
enables Save and prompts before switching. `--text-faint` seeded in built-ins but not
offered by customizer.

Assets — `core/media.py::asset_url` and client twin `ui/media-utils.js::assetUrl` are
the only URL builders. Rows store filesystem paths (`assets/…` or `FOCUS_ASSETS_DIR`);
tree served at `/assets`. Templates use `asset_url`; API payloads carry `url` beside
path; `data-*` image attrs (`data-char-image`, `data-persona-avatar`,
`data-persona-image`) carry URL. Avatars go through `avatar()` — never
`src="/{{ path }}"`. Filesystem access (`Path(row["image_path"])`) uses stored value
unchanged.

## UI conventions

Full story is `UI.md`; three rules decide most arguments:

- Primitives in `static/css/primitives.css` are the closed vocabulary and only file
  styling a control. Compose primitives + macros (`row_label`, `toggle_row`,
  `slider_row`, `reload_key`, `search_toolbar`, `modal_footer`, `tab_bar`,
  `role_select`); `test_css_ownership.py` enforces the split. Sizes `.sm`/`.lg`.
- Button colour follows verb: green `.create` for new entity; indigo `.primary` for
  commit (Save/Apply/Done/Rename/Select/Export); plain `.btn`/`.link` to
  navigate/dismiss; red `.danger` to destroy; amber `.favorite-active` to flag. Save
  never green, import neutral, opening a picker is navigation. `.create` is tinted
  plate, never solid.
- List modal = banded chassis, form = not. Bands need `overlay_class='modal-bands-shell'`;
  rhythm/inset/traps in `UI.md`. Counts live in rail outside swap target, updated from
  `htmx:afterSwap`, never from `hxGet` promise.

## Gotchas

- A `<script>` in a partial runs on every swap; moving it to host page runs init once
  before swapped content exists. Post-swap wiring goes in `htmx:afterSwap` keyed on
  target id (`providers.js` → `#providers-modal-body-inner`).
- Writes go through `hxFetch`/`hxJson`/`Refresh.mutate` — raw fetches can commit out of
  order.
- `x-show` needs `x-cloak`; Alpine loads deferred. `:last-of-type` isn't "last with
  this class": `#message-list` holds data + placeholders, so query
  `[data-ui="message"]`.
- `#message-list` is never htmx-swapped. Pruner replaces off-screen messages with
  `.message-placeholder`; resolve pruned ids via `MessageIdentity.placeholder()` and
  keep them out of delete-mode `selectedIds` handling.
- Duplicated `data-ui` hooks (`data-ui="char-block-count"` on editor door and blocks
  modal head) — scope queries to the modal you mean.
- Two `hxGet`s in flight are unordered; `hxFetch` queue is the only serializer.
