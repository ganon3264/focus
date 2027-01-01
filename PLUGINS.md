# Plugin Contract

One folder, one manifest, one stdin/stdout contract. A plugin is LLM-callable if it has
a `tool` block.

## Layout

```
plugins/
  my_plugin/
    plugin.json
    my_plugin.py
  examples/
    edit_reply/
      plugin.json
      edit_reply.py
```

`plugin.json` is the manifest. `command` runs with `cwd` set to the plugin folder, so
relative paths resolve from there. Built-in plugins (`read_file`, `list_dir`,
`read_image`, `execute_shell`) are Python-registered specs with the same envelope and
result contract; they have no JSON manifest and are not user-editable.

Place plugin folders under `plugins/` at the project root. They are loaded on startup
and re-scanned on **Reload**. Malformed manifests are skipped with a warning. Shipped
examples live under `plugins/examples/`; they are loaded too, but excluded from
backups/exports. A top-level plugin with the same `name` overrides an example. Plugin
config and per-chat enable states are still included in backups.

## Manifest

`config` = user settings (form in the Plugins modal), `tool.args` = LLM args:

```json
{
  "name": "edit_reply",
  "description": "UI description",
  "command": ["python3", "edit_reply.py"],
  "timeout": 30,
  "category": "General",
  "icon": "",
  "needs": ["target"],
  "triggers": ["manual"],
  "roles": ["assistant"],
  "secrets": [],
  "config": [
    {"name": "auto_activate", "type": "boolean", "default": true}
  ],
  "tool": {
    "description": "LLM description",
    "writes": true,
    "multimodal": false,
    "args": [
      {"name": "old", "type": "string", "required": true},
      {"name": "new", "type": "string", "required": true}
    ]
  }
}
```

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | `string` | — | Unique plugin name |
| `description` | `string` | `""` | UI description |
| `command` | `string` or `array` | — | Executable + args. A string is split with `shlex.split`. Required unless a builtin handler. |
| `timeout` | `int` | `30` | Subprocess timeout in seconds |
| `category` | `string` | `"General"` | Grouping in the Plugins modal |
| `icon` | `string` | `""` | Raw SVG markup for the toolbar button. **Trusted markup** — same trust level as the script. |
| `needs` | `array` | `[]` | Context included on stdin: `chat`, `target`, `transcript` |
| `triggers` | `array` | `["manual"]` | Events that run this plugin: `manual` (toolbar button) plus any of `generation_start`, `generation_end`, `edit`, `swipe`, `stream`. |
| `roles` | `array` | `["assistant"]` | Message roles the plugin applies to (`assistant`, `user`). Gates toolbar button and auto-triggers. |
| `secrets` | `array` | `[]` | Names of keys from the `secrets` table to inject (hygiene, not a security boundary) |
| `config` | `array` | `[]` | User-config fields (auto-rendered form in the modal) |
| `tool` | `object` | `null` | Present makes the plugin LLM-callable (see below) |

### Config field object

| Field | Type | Default | Description |
|---|---|---|---|
| `name` | `string` | — | Config key |
| `type` | `string` | — | One of: `string`, `integer`, `boolean`, `number`, `array` |
| `description` | `string` | `""` | Label in the form |
| `hint` | `string` | `""` | Tooltip beside the label |
| `default` | any | `null` | Default value |
| `required` | `bool` | `false` | Config field requirement |
| `enum` | `array` | `null` | Restricted choices (dropdown) |
| `items` | `object` | `null` | JSON Schema for array elements |

### Tool block

| Field | Type | Default | Description |
|---|---|---|---|
| `description` | `string` | `""` | LLM-facing description |
| `writes` | `bool` | `false` | Hidden when chat is in read-only tool mode |
| `multimodal` | `bool` | `false` | Hidden when multimodal tools are disabled |
| `args` | `array` | `[]` | Accepted LLM arguments |

Each arg: `name`, `type` (`string`/`integer`/`boolean`/`number`/`array`),
`description` (`""`), `required` (`true`), `enum` (`null`), `items` (`null`).
Array args accept a JSON list; a JSON-array string is parsed and a scalar is wrapped into
a one-element list.

Tool schemas sent to providers are sorted by `name` (keeps the prefix cache intact).

## Invocations

`invocation` is one of `"llm" | "manual" | "generation_start" | "generation_end" | "edit" | "swipe" | "stream"`.

| Invocation | When | `target` |
|---|---|---|
| `llm` | Model calls the plugin's tool mid-generation | The in-progress assistant message |
| `manual` | Toolbar button or Test button | The clicked message (or synthetic test message) |
| `generation_start` | A generation begins | The user message (or the slot being regenerated) |
| `generation_end` | A generation finishes saving a reply | The new assistant message |
| `edit` | A message is edited (new variant) | The edited message |
| `swipe` | Swiping to another variant | The swiped message |
| `stream` | Live text stream during a generation (observer-only, see below) | The in-progress assistant message |

Auto-triggers run **fire-and-forget** on their own DB connection; `generation_end` runs
awaited before `done` in streaming mode so a rewrite lands before the reply finalizes.
An enabled auto-trigger runs on every matching event. The plugin must be enabled for the
chat and declare the event in `triggers`; target role must match `roles`.

## stdin

Focus passes one JSON object on stdin:

```json
{
  "plugin": "edit_reply",
  "invocation": "llm",
  "chat": {
    "id": "...",
    "character": "Ada",
    "persona": "System Prompt",
    "preset": "Default",
    "provider": "openai_compat"
  },
  "target": {
    "message_id": "...",
    "variant_id": "...",
    "role": "assistant",
    "position": 3,
    "content": "The macro-resolved text of the active variant.",
    "raw_content": "Same as content, un-resolved.",
    "segments": [
      {"type": "text", "content": "Only the spoken text..."},
      {"type": "tool_boundary", "tool_calls": []}
    ],
    "reasoning": null,
    "attachments": [{"file_path": "...", "mime_type": "image/png"}],
    "tool_calls": [],
    "model_name": "llama",
    "created_at": "..."
  },
  "transcript": [{"role": "system", "content": "..."}],
  "config": {"auto_activate": true},
  "secrets": {"TTS_API_KEY": "…"},
  "args": {"old": "...", "new": "..."}
}
```

- `chat` / `target` / `transcript` are present **only if listed in `needs`**.
- `args` is `{}` unless `invocation == "llm"`.
- `target.content` is macro-resolved; `target.raw_content` is stored text.
- `target.segments` are typed (`text | reasoning | tool_boundary`).
- For `llm` invocation, `target` is built from the in-memory stream buffer (in-progress
  assistant message), not a stale DB checkpoint.
- `transcript` is the resolved prompt history — what the model actually saw (entries
  `{role, content}`).
- `secrets` contains **only** keys listed in `secrets`.
- `config` is defaults → stored plugin config → per-run overrides.

## stdout

Return one JSON object on stdout. Plain non-JSON stdout is treated as `output`.

```json
{
  "status": "done",
  "output": "text for LLM / chip panel",
  "error": null,
  "action": {
    "type": "create_swipe",
    "content": null,
    "reasoning": null,
    "segments": null,
    "patches": [],
    "activate": true
  },
  "files": [
    {"name": "shot.png", "data": "<b64>", "mime": "image/png", "attach": true, "send_to_model": true}
  ],
  "logs": [{"level": "info", "message": "..."}],
  "stop": false
}
```

- `output` is the tool result fed back to the LLM / the text shown for manual runs.
- `files[].attach` (default `true`) binds the file to the target message as an attachment.
  `files[].send_to_model` (default `false`) is honored **only** for `llm` invocation:
  image files are injected into the model context as a synthetic user message (and
  replayed on later turns). Use `attach: false, send_to_model: true` for ephemeral
  screenshots.
- `stop: true` ends the generation immediately with `finish_reason: "plugin_stop"` — no
  extra LLM round-trip. Works with or without an `action`. Tool call/result is persisted,
  the variant is finalized, then deferred actions are applied and `done` is emitted.
- `logs` are written to the server log and surfaced as toasts. Levels: `info`,
  `success`, `warning`, `error`.

### Actions

Actions always act on `target`. `message_id` is not accepted.

| `action.type` | Effect |
|---|---|
| `create_swipe` | Write a new variant (swipe) of the target. `activate` (default `true`) selects it. |
| `patch` | Rewrite text in a new swipe using exact substring replacements. `activate` defaults `true`. |
| *(none)* | Files with `attach: true` are attached to the target. |

#### Rewriting preserves structure

A rewrite variant is a **clone of the source message**, not a fresh rebuild. The source's
reasoning and tool calls (and their position in the message) are always carried over.

- With `create_swipe` and **`content` only** the rewritten text replaces the source's
  spoken text. If the source interleaves text around a tool call or reasoning block, the
  structure is kept but text is consolidated into the first text slot.
- With **`segments`** you take full control: copy `target.segments`, rewrite each `text`
  segment in place, return them.
- `patch` matches exact substrings inside `text` segments **only** (never reasoning or
  tool_boundary). Each `{old, new}` must match exactly once. Missing or ambiguous
  (`count != 1`) is rejected at call time for `llm` invocation so the tool returns an
  error and the model can retry. Multiple patch calls in one turn stack and apply in
  order onto a single new swipe at finalize. The original variant is never mutated.

`action.message_id` is gone; triggers/manual act on the target they were invoked on, and
`llm` is locked to the in-progress assistant message.

### Errors

Set `"status": "error"` (plus `"error"`), OR return `{"error": "..."}` (without
`status`), OR exit non-zero (stderr is surfaced). Unified across subprocess and Python
handler runtimes. Anything already written (files, swipes) is kept.

`output` is truncated at 32,000 characters only for the copy fed back to the LLM; action,
files, and UI copy are never truncated.

## Files

Decoded base64 is written to the assets dir. `attach: true` binds the file to the target
message as an attachment. The existing message renderer shows `image/*` inline and
`audio/*` as an `<audio>` player. Files with `attach: false` are returned to the client
for immediate consumption (e.g. playing audio) without persistence.

## Streaming plugins (`triggers: ["stream"]`)

A stream plugin observes a generation live. It is observer-only: it cannot edit the
message or change the generation. Focus spawns one long-lived subprocess per enabled
stream plugin when generation starts and speaks **newline-delimited JSON** on stdin:

```json
{"type": "start", "plugin": "sfx_markers", "invocation": "stream", "chat": {}, "target": {}, "transcript": [], "config": {}, "secrets": {}, "args": {}}
{"type": "token", "text": "Hello "}
{"type": "token", "text": "world"}
{"type": "done", "message_id": "...", "variant_id": "...", "finish_reason": null}
```

- The `start` line is the normal envelope plus `"type": "start"`; `needs` gating applies
  (`chat` / `target` / `transcript` only if listed), `args` is `{}`.
- `target` is the in-progress assistant message snapshot at start (empty content).
- `token` lines carry text as it streams (across tool iterations). Reasoning/meta is not
  sent.
- On generation end Focus sends `done`, closes stdin, and waits up to the plugin's
  `timeout` for it to exit/flush before emitting SSE `done`. A timeout or non-zero exit
  surfaces an error event and never breaks the generation. On stop/disconnect/supersede
  the process is terminated.

The plugin writes **newline-delimited JSON** on stdout (use `flush=True`), one event per
line, reusing the result vocabulary:

```json
{"logs": [{"level": "info", "message": "matched marker"}]}
{"files": [{"name": "sfx.wav", "data": "<b64>", "mime": "audio/wav"}]}
{"output": "..."}
```

- Each line becomes an SSE `plugin` event (`invocation: "stream"`) for the client.
- `files` are ephemeral client files delivered in the SSE event; `attach` /
  `send_to_model` are ignored. No `action` or `stop` is honored.
- Plain non-JSON stdout lines are logged and ignored.
- In buffered mode (`stream_enabled` off) the plugin receives one `token` containing the
  full reply before `done`, so TTS still works but nothing is live.

## Runtime

External plugins run as subprocesses with `cwd` = the plugin folder. Built-ins run
in-process as Python handlers receiving the same envelope dict and returning the same
result shape. One loader, two runtimes.
