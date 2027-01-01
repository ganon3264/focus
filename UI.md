# UI layer — reference

Visual system and layout rules. Behaviour lives in `AGENTS.md`; where this file
and `AGENTS.md` disagree, this file wins.

## 1. Run and verify

```bash
UV_PROJECT_ENVIRONMENT=/workspace/.venv-agent uv sync --locked --group dev
UV_PROJECT_ENVIRONMENT=/workspace/.venv-agent uv run python main.py --host 127.0.0.1 --port 8000

./bin/tailwindcss-linux-x64 -i static/tailwind-input.css -o static/tailwind.css --minify
node tests/frontend/grid-audit.js http://127.0.0.1:8000
UV_PROJECT_ENVIRONMENT=/workspace/.venv-agent uv run pytest tests/units tests/api tests/frontend -q
UV_PROJECT_ENVIRONMENT=/workspace/.venv-agent uv run pytest tests/frontend -q -p no:cacheprovider
```

`static/tailwind.css` is generated — rebuild after any CSS or template change.
`grid-audit.js` is Playwright against a running server, so `test.sh` skips it.
Screenshot both schemes with `colorScheme` and clip/zoom the panel; 1–2px drift
is invisible at full-page scale. Scratch files at repo root are the user's.

## 2. Layer model

```
variables.css   grid + material + ink/tint tokens      (single source)
tokens.css      Tailwind @theme
base.css        reset, scroll rule, media slot, sortable ghost
animations.css  keyframes only
surfaces/*      shell · sidebar · messages · forms · modals · editor
primitives.css  THE vocabulary — the only file that styles a control
```

Import order is load-bearing (`static/tailwind-input.css`):
`tailwindcss → variables → tokens → base → animations → surfaces/* → primitives`.
Primitives load last so they win collisions. Surfaces may set **layout** on their
own containers; they may not restyle a primitive. `test_css_ownership.py` enforces
that split (and scans every surface file).

**Tone.** `variables.css` declares material recipes twice: `:root` is dark physics
(lit top edge, shaded bottom), `html[data-tone='light']` is light physics
(outline + cast line, darker recess, 42% scrim). `data-tone` comes from
`core/theme-palette.js` based on the palette's `--bg`, never the OS scheme. A new
`--mat-*` token needs both blocks; a surface overriding one locally needs its own
tone block too (only `.message` does). Don't re-derive a palette elsewhere.

Vocabulary (closed set):

```
controls   .btn .key .nav .link .chip .tab .pager
inputs     .field .check .switch .stepper
structure  .rail .row .well .frame .panel .card .divider .disclosure .grip
feedback   .toast .tooltip .spinner .empty .note .tag .avatar
```

Intents `.primary .create .danger`; sizes `.sm .lg` (`.xl` only on `.key`/`.avatar`);
plates `.raised`, `.scrim`; states `.active .hidden .disabled .expanded .drag-over
.favorite-active …`. `.link` is a sans text action with no underline; `.link.meta`
borrows a readout line's mono/faint voice.

**Type discipline:** engraved type (mono, caps, tracked) is for section headers and
modal titles only. Controls, fields and row values are quiet sans; row readouts
are lowercase mono.

## 3. Geometry and layout

### Banded chassis (`.modal-bands`)

```
.modal-bands-shell (modal_shell overlay_class)  tints head + body chrome
  .modal-band-head        rail: collection readout and verbs
  .modal-band-toolbar     optional search/filter/sort (top pad 0, bottom 20)
  .modal-band-lane        the one scrolling plane, full-bleed groove, own 20 pad
  .modal-band-foot        optional closing band: right-aligned verbs, or the owning tab's global settings
```

`--modal-pad: calc(var(--u) * 5)` = 20. Bands pull out to the panel's inner edges
(`margin-inline: -20; padding-inline: 20`) so grooves run full width while content
keeps the inset. The stack has **no gap**; first/last children carry the panel edge.
Chrome is one tint: the shell paints `--ink-1` on head and body *once*; bands are
transparent over it. Painting `--ink-1` twice steps ~5 RGB and creates a seam.
Shell selectors must be direct-child (`> .modal-panel > .modal-head`); nested modals
otherwise inherit padding/tint. `.modal-head` and an unbanded `.modal-foot` pad 20.

**Tabs live in the head**, not the chassis: `.modal-head-tabs`, `head_extra=tab_bar`.
The strip paints nothing; a tab is a bare label and the selected one is the
`.chip.active` plate recipe. Selection state lives on the overlay (`overlay_attrs`),
shared by head and body. Every tab body keeps its own head band. Per-tab banded
bodies are `.modal-tabs > .modal-tab > .modal-bands`. Never put `.rail` on
`.modal-head` — its 24px height collapses the head.

### Rows and settings columns

| class | height | what it is |
|---|---|---|
| `.row` | 32 | clickable list row: hover band, groove, cursor |
| `.row.sm` | 24 | compact list row |
| `.row.setting` / `.field-row.setting` | 28 | settings line: caption + control, no groove, no hover band, 8px inline padding |
| `.row.readout` | 32 | readout row: no hover band, no groove, no cursor |

Modifiers compose with row kinds: `.labeled` caption 176px (`44u`), `.labeled.tight`
88px (`22u`), `.fit` field fills row, `.row-cell` composite control fills row,
`.grooved` keeps the dark bottom groove on a lone control row. A `.row` that is
not clickable should be `.readout` or `.setting` — hover bands are for interactive
targets only. `.card` is not clickable: no hover highlight, no pointer cursor.

Settings columns (`sampler-group`, `tool-pane`, `tool-category`, `regex-group`,
`prefs-group`, `retry-rows`, `provider-section`, `theme-group`) stack lines with
**one gap: 12** (`--inset`). Sliders are lines too (`slider_row` emits
`.field-row.setting.labeled`). A caption has one voice: `.setting > .row-title`
is 13px/500/82% for both row kinds; use `row_label`, `toggle_row`, `slider_row`.
`hint_tooltip` inherits its caption's size/line height, so keep it inside the
caption's inline flex. Prose captions use `.row-title.wrap` and top-align the row.

Dependent settings live in a `.well` plate directly under their enabling row:
gap 12, `.sampler-children` pad 4px 8px, `.provider-plate` pad 4px 8px 8px.
Prose fields stay stacked (`.form-group`: label above control, 4px gap). A
textarea with controlled height carries `textarea.field.sized` (no native resize;
min-height 96px including padding); never `.fixed`.

### Text modals

The message editor is two panes: a 224px (`56u`) side column (sequence outline —
one `.row.sm` per block, active lit, All/Text filter in its rail — above the
attachments rail and tray) beside `.msg-editor-main`. Only the editor lane scrolls;
it bleeds to the panel's right edge so the modal inset clears the scrollbar. The
lane renders one `.msg-block` per segment. Editable text/reasoning blocks are a
sticky tool-chip strip toggling an inset card; text starts open, reasoning folded.
Tool boundaries reuse the shared tool-group strip + hidden `.disclosure` cards
(open in call order, remaining chips in the footer rail, Close all once >1 open).
The textarea sits flush in the card body and has no resize grip.

Attachments are a rail + `.well` tray (`.well.media-row`); the thumb layer uses
`.contents`, the add tile is last, cells are 48px and the tray hugs up to 176px
before scrolling. `.well` is the drop target (`.well.drag-over`). The text
expander is the same shape with one field and one foot.

### Theme customizer

One column: each theme row carries its palette thumbnail, name, slot chips
(Dark/Light) and verbs; selecting opens `.theme-editor` underneath with the Name
row, a two-column `.theme-board` of `.theme-group` colour lines (all ten tokens),
and the character-theme note.

### Entity editor and provider form

Entity editor: two panes, no vertical divider. Identity rows are
`row.setting.labeled.tight`; extras (Custom blocks, legacy Card fields) are
`.row` buttons, and Card fields opens its own nested modal, not an inline
disclosure. The identity pane is `align-self: start` and scrolls on overflow. The
media gallery is a `.well` grid of 48px cells hugging up to 176px before scrolling.

Provider form: three named groups (Connection, Credentials, Advanced) with gap 16
between groups and 12 within; one caption column across all. Type-specific plates
sit under the Model row: OpenRouter routing, NanoGPT routing, Vertex project/region.
The key list is flat grooved rows (drag handle, label, delete), count/create in the
rail; an empty list is `.provider-keys-empty`, not a `.row`. The retry row carries a
readout (`5× · 2s → 20s`). The key library is its own banded modal at 600px; rows
are readouts that become pick targets in pick mode; adding a key is a separate
stacked form (`modal-secret-new`).

## 4. Which modal is which shape

- **Banded list** (`overlay_class='modal-bands-shell'`): characters, personas,
  providers, presets, trash, char-blocks, itemizer, prompt arranger, saved keys,
  chat search, macro reference, option picker, fetch models.
- **Head strip + one banded chassis per tab**: System (Preferences · Plugins ·
  Regex · Backups · Usage); Samplers shares the head strip.
- **One column: selected row opens into its palette**: Themes.
- **Stacked form + foot**: provider create/edit, auto-retry, new key, new theme,
  edit entity, edit message, summary, summary settings, the preset naming dialog,
  the text expander.
- **Share sheet**: `modal-share` (there is no separate export modal).

Regex items are `.arranger-item` rows inside the System modal's Regex tab, not a
modal of their own.

## 5. Live behaviour invariants

- **Refresh registry** (`core/refresh.js`) maps resources to surfaces. Mutation
  sites declare what they wrote; never hand-wire reloads from a loader. Entity
  grids reload through `reloadCharacterCards`/`reloadPersonaCards`, gated on modal
  open.
- **Presets are a collection modal.** The sidebar preset control is a readout row
  (`#preset-selector .preset-trigger`) that opens `modal-presets`; choosing,
  creating, renaming, duplicating, deleting and importing all happen there. The
  naming dialog (`modal-preset-name`) is one form with `data-mode` `new | rename |
  duplicate`; title and verb follow the mode.
- **hxQueue** (`core/hx-queue.js`) serializes `hxGet`/`hxPost`/`hxFetch` through a
  dedicated `#hx-source` with `hx-sync="this:queue all"`. `hxJson(url, method,
  body)` is the JSON write shape (`jsonOpts` when composed with `Refresh.mutate`).
  Raw `fetch` is only for transports the queue cannot carry (SSE, stop timeout,
  binary download, slow external command) and needs a `// raw: <reason>` marker
  (`test_fetch_guard.py` enforces it).
- **Never short-circuit an htmx request unnecessarily.** `ui/confirm.js` only
  intercepts `htmx:confirm` when there is a question.
- **Streaming DOM**: message markup has one source (macros →
  `partials/chat/message-templates.html` → `message-builder.js` clones; fixture
  guarded by `test_message_template.py`). Never htmx-swap `#message-list`;
  `refreshMessageList` reconciles in place.
- **Modal lifecycle**: everything opens/closes through `ModalController`; dirty
  tracking is opt-in; save handlers close with `{ discard: true }`.

## 6. Traps that have bitten

- A translucent token painted twice is a seam (`--ink-1` and any
  `color-mix(… transparent)`).
- Descendant selectors on a shell class leak into nested modals — scope through
  `> .modal-panel >`.
- An `.hxGet` promise can resolve before the swap; wire post-swap work on
  `htmx:afterSwap` keyed on the target id.
- A partial gets at most one `<script>`; duplicating the block is valid HTML that
  half-runs and loses wiring.
- Writes must be serialized through `hxFetch`/`Refresh.mutate`; two raw PATCHes can
  commit out of order.
- `custom_select`'s `extra_classes` land on the trigger button, not its wrapper;
  wrap in `.row-cell`.
- `x-show` needs `x-cloak`; Alpine is deferred. Prefer it over `style="display:none"`.
- `:has()` is not a substitute for an explicit flag in a swapped body.
- Tailwind utilities lose to unlayered surface/primitives rules.
- `:not(` is banned by convention (ownership module docstring); the current
  `test_css_ownership.py` enforces primitive look ownership only.
- A row missing its last verb reserves the slot (`verb_slot()`).
- A collapsed pane's grip is a flex item, not an overlay — an absolute 40px strip
  eats the chat scrollbar.
- Rows inside a `.well` or `.card` paint no groove.
- A textarea sized with `round(down, …)` to line rows leaves dead space inside its
  flex/grid cell; let it fill the cell so the pane's gap stays the one number.
- Hover bands belong only on interactive targets; non-clickable rows use
  `.readout`/`.setting`, and `.card` has no hover/pointer cursor.
- Don't rename `id`, `data-ui`, `data-action`, `hx-*`, or JS state classes
  (`hidden active disabled expanded drag-over processed ready copied
  favorite-active reasoning-open message-placeholder toast*`).
- Screenshot with a hover applied when touching rows — the hover band exposes
  padding/peek bugs.

## 7. Standing preferences

- Symmetry over cleverness: same air above/below on bands, rows, captions.
- One inset: modal regions pad content 20 on all four sides.
- Hover/focus targets need margins around their text.
- A caption is a caption: same size, weight, colour on every line of a column.
- Don't preserve a bad base — rebuild the structure when the structure is wrong.
- Two lines beat four things on one baseline: title over meta for entity rows.
- The grip carries the role in block lists, not the row's left edge.
- Destructive verbs are ink + edge, not red washes; create is a tinted plate, never
  solid; one create per surface where possible.
- Separators are grooves (dark + lit line), never a lone dark line. Carets and
  separator dots are drawn (`.caret-mark`), never glyphs.
- Hairlines are `inset box-shadow`, never `border`. Geometry on the 4px grid.

## 8. Known debt

1. **New overlays need a ruler hook** — `grid-audit.js` measures panes, chat rows,
   messages, every modal layer, band rhythm, foot symmetry, theme split, toasts,
   hint tooltip and lightbox; add selectors/checks for new surfaces.
2. **Form read/write duplication** — many implementations and hardcoded ids; leave
   unless a feature needs it.
3. **Retry modal booleans are `.check`**, unlike every other toggle; read by id in
   `providers.js`.
4. **Remaining `.link` sites** that could become other primitives: summary boundary
   (`partials/chat/message.html`), extension "Configure", persona note links.
