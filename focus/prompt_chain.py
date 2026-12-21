from __future__ import annotations

import re
from typing import Any

from focus.core.macros import MACRO_MAX_PASSES, apply_macros, variable_group_name, with_macro_time
from focus.core.media import load_media
from focus.core.regex_scripts import apply_to_prompt_history
from focus.core.tracked_fields import TRACKED_FIELDS

MEDIA_PATTERN = re.compile(r"\{\{media:(\d+)\}\}")


async def build_content(text: str, images: list[dict]) -> str | list:
    """
    Return plain string if no images, or a multimodal content array if images present.

    If the text contains {{media:x}} markers (1-based index), images are
    interleaved at the marker positions instead of being appended at the end.
    Out-of-range indices leave the raw marker in the text as a visible error.
    """
    if not images:
        return text

    matches = list(MEDIA_PATTERN.finditer(text))
    if not matches:
        parts: list[dict] = []
        if text:
            parts.append({"type": "text", "text": text})
        for img in images:
            m = await load_media(img)
            if m is not None:
                parts.append(m)
        return parts

    parts: list[dict] = []
    last_end = 0

    for match in matches:
        raw_before = text[last_end : match.start()]
        text_before = raw_before.rstrip("\n") if images else raw_before
        if text_before:
            parts.append({"type": "text", "text": text_before})

        index = int(match.group(1))
        if 1 <= index <= len(images):
            img = images[index - 1]
            media_block = await load_media(img)
            if media_block:
                parts.append(media_block)
        else:
            parts.append({"type": "text", "text": match.group(0)})

        last_end = match.end()

    raw_after = text[last_end:]
    text_after = raw_after.lstrip("\n") if images else raw_after
    if text_after:
        parts.append({"type": "text", "text": text_after})

    return parts


def _has_body(content) -> bool:
    """True when a resolved block actually carries text or media.

    Whitespace is significant inside a block, so an all-whitespace block is
    only empty for the purpose of creating a message.
    """
    if isinstance(content, str):
        return bool(content.strip())
    return bool(content)


def _merge_consecutive(messages: list[dict]) -> list[dict]:
    """
    Merge adjacent messages that share the same role into one.
    Text parts are joined with a single newline, unless one side already ends
    or starts with one — an author's blank line between blocks is theirs.
    If either part has images the result is normalized to a content array.
    Extra metadata keys (non-role, non-content) are preserved from both sides.
    """
    if not messages:
        return []

    def to_parts(content) -> list[dict]:
        if isinstance(content, str):
            return [{"type": "text", "text": content}] if content else []
        return list(content)

    def join_text(a: str, b: str) -> str:
        if not a or not b or a.endswith("\n") or b.startswith("\n"):
            return a + b
        return a + "\n" + b

    def merge_content(a, b):
        all_text = isinstance(a, str) and isinstance(b, str)
        if all_text:
            return join_text(a, b)
        return to_parts(a) + to_parts(b)

    def merge_details(a, b):
        if not isinstance(a, list) or not isinstance(b, list):
            return b
        out: list = []
        by_key: dict = {}
        accumulate = TRACKED_FIELDS["reasoning_details"].get("accumulate_keys", ("text",))
        for item in [*a, *b]:
            if not isinstance(item, dict):
                out.append(item)
                continue
            key = item.get("id") if item.get("id") is not None else item.get("index")
            if key is not None and key in by_key:
                target = by_key[key]
                for acc_key in accumulate:
                    if item.get(acc_key):
                        target[acc_key] = (target.get(acc_key) or "") + item[acc_key]
                for k, v in item.items():
                    if k in accumulate:
                        continue
                    if v:
                        target[k] = v
                continue
            copy = dict(item)
            if key is not None:
                by_key[key] = copy
            out.append(copy)
        return out

    def merge_meta(prev, value, key):
        cfg = TRACKED_FIELDS.get(key)
        if cfg:
            if cfg["merge"] == "append":
                if isinstance(prev, str) and isinstance(value, str):
                    return join_text(prev, value)
                if isinstance(prev, list) and isinstance(value, list):
                    return prev + value
                return value
            if key == "reasoning_details":
                return merge_details(prev, value)
            return value
        if key in ("_pinned", "_greeting", "internal"):
            return bool(prev) or bool(value)
        return value

    result = [dict(messages[0])]
    for msg in messages[1:]:
        last = result[-1]
        if msg["role"] == last["role"]:
            # Never merge assistant messages that have tool_calls
            if msg.get("tool_calls") or last.get("tool_calls"):
                result.append(dict(msg))
                continue
            # Never merge tool-role messages (they have distinct tool_call_ids)
            if msg.get("role") == "tool" or last.get("role") == "tool":
                result.append(dict(msg))
                continue
            # Never merge internal (tool-injected) user messages with real ones
            if msg.get("internal") or last.get("internal"):
                result.append(dict(msg))
                continue
            if (
                msg.get("thought_signature")
                and last.get("thought_signature")
                and msg["thought_signature"] != last["thought_signature"]
            ):
                result.append(dict(msg))
                continue
            merged_extra = {}
            for k, v in last.items():
                if k not in ("role", "content"):
                    merged_extra[k] = v
            for k, v in msg.items():
                if k in ("role", "content"):
                    continue
                if k in merged_extra:
                    merged_extra[k] = merge_meta(merged_extra[k], v, k)
                else:
                    merged_extra[k] = v
            result[-1] = {
                "role": last["role"],
                "content": merge_content(last["content"], msg["content"]),
                **merged_extra,
            }
        else:
            result.append(dict(msg))
    return result


def partition_blocks(blocks: list[dict]) -> tuple[list[dict], list[dict], dict[str, list[dict]]]:
    """Split preset blocks into variable and non-variable buckets.

    Returns (var_blocks, regular_blocks, var_groups). var_groups maps each
    group name (everything before the first ':' in a block's name) to the
    list of variable blocks in that group.
    """
    var_blocks: list[dict] = []
    regular_blocks: list[dict] = []
    var_groups: dict[str, list[dict]] = {}
    for b in blocks:
        if b["block_type"] == "variable":
            var_blocks.append(b)
            var_groups.setdefault(variable_group_name(b["name"]), []).append(b)
        else:
            regular_blocks.append(b)
    return var_blocks, regular_blocks, var_groups


def resolve_variable_blocks(variable_blocks: list[dict], macros: dict[str, str]) -> None:
    """Resolve {{macro}} references inside variable blocks, mutating `macros`.

    Variables may reference each other (e.g. {{nickname}} -> {{user}}); iterates
    until the macros dict stabilises or MACRO_MAX_PASSES is reached.
    Resolved content is stripped of leading/trailing whitespace before being stored.
    """
    if not variable_blocks:
        return

    var_map: dict[str, str] = {}
    for v in variable_blocks:
        var_key = variable_group_name(v["name"])
        var_map[var_key] = v["content"]

    for _ in range(MACRO_MAX_PASSES):
        changed = False
        for key, content in var_map.items():
            resolved = apply_macros(content, macros).strip()
            if macros.get(key) != resolved:
                macros[key] = resolved
                changed = True
        if not changed:
            break


SECTION_TOKEN_RE = re.compile(r"\x00section:([a-z_]+)\x00")


def section_token(name: str) -> str:
    """Opaque placeholder for a prebuilt summary section.

    A plain string macro can't carry multipart content, so the ``{{summary_*}}``
    macros resolve to these tokens and the assembler splices the section's
    parts in at that position. Tokens are internal markers: anything that
    can't splice them must strip them (see ``strip_section_tokens``).
    """
    return f"\x00section:{name}\x00"


def strip_section_tokens(text: str) -> str:
    """Remove summary section tokens from a plain-text field.

    For fields that cannot carry multipart splices (reasoning); an
    unresolved marker must never reach the provider.
    """
    return SECTION_TOKEN_RE.sub("", text)


def merge_text_parts(parts: list[dict]) -> list[dict]:
    merged: list[dict] = []
    for part in parts:
        if part.get("type") == "text" and merged and merged[-1].get("type") == "text":
            merged[-1] = {"type": "text", "text": merged[-1]["text"] + part["text"]}
        else:
            merged.append(part)
    return merged


def _splice_sections(content, sections: dict) -> str | list:
    """Replace section tokens in *content* with their prebuilt parts.

    A token whose section is missing or empty is dropped, never left in place:
    an unresolved marker must not reach the provider (e.g. ``{{summary}}`` used
    in a chat that has no summary).
    """
    if not content:
        return content
    parts = content if isinstance(content, list) else [{"type": "text", "text": content}]
    if not any(
        p.get("type") == "text" and SECTION_TOKEN_RE.search(p.get("text") or "")
        for p in parts
    ):
        return content
    sections = sections or {}

    out: list[dict] = []
    for part in parts:
        if part.get("type") != "text":
            out.append(part)
            continue
        text = part["text"]
        idx = 0
        for match in SECTION_TOKEN_RE.finditer(text):
            if match.start() > idx:
                out.append({"type": "text", "text": text[idx : match.start()]})
            out.extend(sections.get(match.group(1)) or [])
            idx = match.end()
        if idx < len(text):
            out.append({"type": "text", "text": text[idx:]})

    out = merge_text_parts([p for p in out if p.get("type") != "text" or p["text"]])
    if not out:
        return ""
    if len(out) == 1 and out[0].get("type") == "text":
        return out[0]["text"]
    return out


async def build_block_content(text: str, images: list[dict], sections: dict | None = None):
    """Build a block's content and splice any summary sections in place."""
    content = await build_content(text, images)
    return _splice_sections(content, sections or {})


async def assemble_prompt(
    preset_blocks: list[dict[str, Any]],
    chat_history: list[dict[str, str]],
    char_data: dict[str, str],
    char_own_blocks: list[dict[str, Any]],
    macros: dict[str, str],
    block_images: dict[str, list[dict]] | None = None,
    summary_sections: dict[str, list[dict]] | None = None,
    summary_fallback: dict | None = None,
    include_post_history: bool = True,
    regex_scripts: list[dict] | None = None,
) -> list[dict[str, str]]:
    """
    Returns the full messages list ready to send to the provider.

    preset_blocks:    rows from preset_blocks ordered by position.
    chat_history:     list of {"role": ..., "content": ...} from the DB.
    char_data:        normalised character card fields.
    char_own_blocks:  rows from char_blocks for the active character, ordered by position.
    macros:           substitution dict built from char_data + persona.
    block_images:     mapping of block_id → list of image rows, for multimodal blocks.
    summary_sections: prebuilt content arrays for a forked chat, referenced from
                      blocks via the ``{{summary*}}`` macros.
    summary_fallback: default wrapped summary message, injected before the chat
                      history when the preset doesn't reference the macros.
    """
    if block_images is None:
        block_images = {}
    sections = summary_sections or {}
    has_summary = any(sections.values())

    active = [b for b in preset_blocks if b["enabled"]]
    active.sort(key=lambda b: b["position"])

    summary_injected = False

    in_chat_blocks = [
        b for b in active
        if b.get("injection_depth") is not None and b["block_type"] == "text"
    ]
    active = [
        b for b in active
        if not (b.get("injection_depth") is not None and b["block_type"] == "text")
    ]

    # Two-pass variable resolution (order-independent, handles chains)
    variables = [b for b in active if b["block_type"] == "variable"]
    active = [b for b in active if b["block_type"] != "variable"]
    resolve_variable_blocks(variables, macros)

    # The character card has one media pool but two fields that can render it
    # (description/personality). Attach the pool to exactly one block — a
    # `{{media:N}}` marker picks its home, otherwise the first card block
    # carries it — so the same images are never injected twice.
    char_media_block_id: str | None = None
    card_blocks = [
        b for b in active if b["block_type"] in ("char_description", "char_personality")
    ]
    for b in card_blocks:
        field = "description" if b["block_type"] == "char_description" else "personality"
        if MEDIA_PATTERN.search(char_data.get(field, "") or ""):
            char_media_block_id = b["id"]
            break
    if char_media_block_id is None and card_blocks:
        char_media_block_id = card_blocks[0]["id"]

    pre_history: list[dict] = []
    post_history: list[dict] = []
    history_seen = False

    for block in active:
        btype = block["block_type"]
        target = post_history if history_seen else pre_history

        if btype == "chat_history":
            # Presets that don't reference the summary macros still get the
            # default context, injected adjacent to history.
            if summary_fallback and not summary_injected:
                target.append(summary_fallback)
                summary_injected = True
            history_seen = True
            continue

        images = block_images.get(block["id"], [])

        # The summary sentinel is an ordinary text block that only exists for
        # chats carrying a summary. The explicit branch is the conditional —
        # no content sniffing.
        if btype == "summary" and not has_summary:
            continue

        if btype in ("text", "summary"):
            text = apply_macros(block["content"], macros)
            content = await build_block_content(text, images, sections)
            if _has_body(content) or any(
                block.get(cfg["history_key"]) for cfg in TRACKED_FIELDS.values() if cfg.get("preserve_thinking")
            ):
                msg = {"role": block["role"], "content": content}
                if block["role"] == "assistant" and block.get("reasoning"):
                    msg["reasoning"] = strip_section_tokens(apply_macros(block["reasoning"], macros))
                target.append(msg)

        elif btype == "char_description":
            char_images = (
                block_images.get(char_data.get("id"), [])
                if block["id"] == char_media_block_id else []
            )
            text = apply_macros(char_data.get("description", ""), macros)
            content = await build_block_content(text, char_images, sections)
            if _has_body(content):
                target.append({"role": block["role"], "content": content})

        elif btype == "char_personality":
            char_images = (
                block_images.get(char_data.get("id"), [])
                if block["id"] == char_media_block_id else []
            )
            text = apply_macros(char_data.get("personality", ""), macros)
            content = await build_block_content(text, char_images, sections)
            if _has_body(content):
                target.append({"role": block["role"], "content": content})

        elif btype == "user_persona":
            persona_id = macros.get("persona_id", "")
            persona_images = block_images.get(persona_id, []) if persona_id else []
            text = apply_macros(macros.get("persona", ""), macros)
            content = await build_block_content(text, persona_images, sections)
            if _has_body(content):
                target.append({"role": block["role"], "content": content})

        elif btype == "char_blocks":
            enabled = [b for b in char_own_blocks if b["enabled"]]
            enabled.sort(key=lambda b: b["position"])
            for cb in enabled:
                text = apply_macros(cb["content"], macros)
                cb_images = block_images.get(cb["id"], [])
                content = await build_block_content(text, cb_images, sections)
                if _has_body(content):
                    target.append({"role": cb["role"], "content": content})

    # Extract reasoning from assistant messages
    cleaned_history = []
    for msg in chat_history:
        cleaned_msg = dict(msg)
        msg_macros = with_macro_time(macros, cleaned_msg.pop("_macro_time", None))
        if isinstance(cleaned_msg.get("content"), str):
            # History text is macro-expanded like block text, so summary
            # section macros splice here too; with no section they resolve to
            # nothing instead of leaking the internal token.
            cleaned_msg["content"] = _splice_sections(
                apply_macros(cleaned_msg["content"], msg_macros), sections
            )
        if cleaned_msg.get("role") == "assistant" and isinstance(cleaned_msg.get("content"), str):
            content = cleaned_msg["content"]

            if not cleaned_msg.get("reasoning"):
                signature_match = re.search(
                    r"<thought_signature>(.*?)</thought_signature>", content, flags=re.DOTALL
                )
                if signature_match:
                    cleaned_msg["thought_signature"] = signature_match.group(1).strip()
                    content = re.sub(
                        r"<thought_signature>.*?</thought_signature>", "", content, flags=re.DOTALL
                    ).strip()
                cleaned_msg["content"] = content

        cleaned_history.append(cleaned_msg)

    # Prompt-side regex runs on macro-resolved history (the text the model will
    # actually read) and after every real turn is present, so depth windows
    # count genuine messages. In-chat block injection below is synthetic and
    # must not shift depths, hence this runs before it.
    if regex_scripts:
        await apply_to_prompt_history(cleaned_history, regex_scripts)

    # Inject in-chat blocks into cleaned_history at their specified depths
    if in_chat_blocks:
        from collections import defaultdict

        by_depth: dict[int, list] = defaultdict(list)
        for block in in_chat_blocks:
            by_depth[block["injection_depth"]].append(block)

        for depth in sorted(by_depth.keys(), reverse=True):
            blocks = sorted(by_depth[depth], key=lambda b: b.get("injection_order", 0))
            injected: list[dict] = []
            for block in blocks:
                text = apply_macros(block["content"], macros)
                images = block_images.get(block["id"], [])
                content = await build_block_content(text, images, sections)
                if _has_body(content) or any(
                    block.get(cfg["history_key"]) for cfg in TRACKED_FIELDS.values() if cfg.get("preserve_thinking")
                ):
                    msg = {"role": block["role"], "content": content}
                    if block["role"] == "assistant" and block.get("reasoning"):
                        msg["reasoning"] = strip_section_tokens(apply_macros(block["reasoning"], macros))
                    injected.append(msg)
            if not injected:
                continue
            injected = _merge_consecutive(injected)
            insert_at = max(0, len(cleaned_history) - depth)
            cleaned_history[insert_at:insert_at] = injected

    messages = _merge_consecutive(
        pre_history + cleaned_history + (post_history if include_post_history else [])
    )
    return messages
