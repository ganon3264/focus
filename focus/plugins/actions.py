from __future__ import annotations

import base64
import copy
import logging

import aiosqlite

from focus.db.chats import bind_attachments_to_message, create_attachment, edit_message_create_variant
from focus.plugins import PatchOp, PluginFile, PluginResult, PluginSpec

logger = logging.getLogger("focus.plugins")


def _patch_pair(patch: PatchOp | dict) -> tuple[str, str]:
    if isinstance(patch, PatchOp):
        return patch.old, patch.new
    return str(patch.get("old", "")), str(patch.get("new", ""))


def apply_patches(
    segments: list[dict],
    patches: list[PatchOp | dict],
) -> tuple[list[dict], str | None]:
    result = copy.deepcopy(list(segments or []))
    for patch in patches or []:
        old, new = _patch_pair(patch)
        if not old:
            return result, "old text is empty — provide the text to replace"
        matches = [
            seg
            for seg in result
            if seg.get("type") == "text" and old in (seg.get("content") or "")
        ]
        count = sum((seg.get("content") or "").count(old) for seg in matches)
        snippet = old if len(old) <= 120 else old[:120] + "…"
        if count == 0:
            return result, (
                "old text not found in message text — it must match exactly "
                f"(including whitespace and punctuation): {snippet!r}"
            )
        if count > 1:
            return result, (
                f"old text matched {count} times in message text — include more surrounding "
                f"text so it matches exactly once: {snippet!r}"
            )
        seg = matches[0]
        seg["content"] = seg["content"].replace(old, new, 1)
    return result, None


def validate_patch(segments: list[dict], patches: list[PatchOp | dict]) -> str | None:
    _, error = apply_patches(segments, patches)
    return error


async def create_swipe(
    db: aiosqlite.Connection,
    chat_id: str,
    message_id: str,
    *,
    content: str | None = None,
    reasoning: str | None = None,
    segments: list[dict] | None = None,
    activate: bool = True,
) -> dict:
    return await edit_message_create_variant(
        db,
        chat_id,
        message_id,
        content or "",
        reasoning,
        None,
        segments,
        activate=activate,
    )


async def attach_files(
    db: aiosqlite.Connection,
    chat_id: str,
    message_id: str,
    variant_id: str | None,
    files: list[PluginFile],
) -> tuple[int, list[dict]]:
    attached_ids: list[str] = []
    out: list[dict] = []
    for f in files:
        try:
            data = base64.b64decode(f.data, validate=True)
        except Exception:
            logger.error("Invalid base64 in file %s", f.name)
            continue
        out.append({"name": f.name, "mime": f.mime, "data": f.data, "length": len(data)})
        if not f.attach:
            continue
        att = await create_attachment(db, chat_id, f.name, data, f.mime)
        attached_ids.append(att["id"])
    if attached_ids:
        await bind_attachments_to_message(db, chat_id, message_id, variant_id, attached_ids)
    return len(attached_ids), out


def _target_message_id(target: dict) -> str:
    message_id = target.get("message_id") or target.get("id")
    if not message_id:
        raise ValueError("target has no message id")
    return message_id


async def apply_result(
    db: aiosqlite.Connection,
    spec: PluginSpec,
    result: PluginResult,
    chat: dict,
    target: dict,
    *,
    invocation: str = "manual",
    variant_id: str | None = None,
) -> dict:
    logs: list[dict] = []
    for log in result.logs:
        logger.info("plugin[%s] %s: %s", spec.name, log.level, log.message)
        logs.append({"level": log.level, "message": log.message})

    message_id = _target_message_id(target)
    variant_id = variant_id or target.get("variant_id")

    files_out: list[dict] = []
    to_attach: list[PluginFile] = []
    for f in result.files:
        try:
            data = base64.b64decode(f.data, validate=True)
        except Exception:
            logs.append({"level": "error", "message": f"invalid base64 in file {f.name}"})
            continue
        files_out.append({"name": f.name, "mime": f.mime, "data": f.data, "length": len(data)})
        if f.attach:
            to_attach.append(f)

    attachments_added = 0
    if to_attach:
        attachments_added, _ = await attach_files(db, chat["id"], message_id, variant_id, to_attach)
        logs.append({"level": "success", "message": f"attached {attachments_added} file(s)"})

    action = result.action
    action_error: str | None = None
    swipe_created = False
    new_variant: dict | None = None
    if action is not None:
        if action.type == "create_swipe":
            content = action.content if action.content is not None else (result.output or "")
            new_variant = await create_swipe(
                db,
                chat["id"],
                message_id,
                content=content,
                reasoning=action.reasoning,
                segments=action.segments,
                activate=action.activate,
            )
            swipe_created = True
        elif action.type == "patch":
            patched, action_error = apply_patches(target.get("segments") or [], action.patches)
            if action_error:
                logs.append({"level": "error", "message": action_error})
            else:
                new_variant = await create_swipe(
                    db,
                    chat["id"],
                    message_id,
                    content="",
                    segments=patched,
                    activate=action.activate,
                )
                swipe_created = True

    if result.output and not swipe_created and not files_out:
        logs.append({"level": "info", "message": result.output})

    status = "error" if result.status == "error" or action_error else "done"
    error = result.error or action_error
    return {
        "status": status,
        "error": error,
        "output": result.output,
        "message_id": message_id,
        "variant_index": new_variant.get("variant_index") if new_variant else None,
        "variant_id": new_variant.get("variant_id") if new_variant else None,
        "swipe_created": swipe_created,
        "attachments_added": attachments_added,
        "logs": logs,
        "files": files_out,
    }
