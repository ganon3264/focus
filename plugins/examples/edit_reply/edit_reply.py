#!/usr/bin/env python3
import difflib
import json
import sys


def diff_text(old: str, new: str) -> str:
    lines = list(difflib.unified_diff(
        old.splitlines(), new.splitlines(), lineterm="", n=2,
    ))
    if len(lines) >= 2 and lines[0].startswith("---") and lines[1].startswith("+++"):
        lines = lines[2:]
    return "\n".join(lines) if lines else "No change."


def main() -> None:
    req = json.load(sys.stdin)
    if req.get("invocation") != "llm":
        print(json.dumps({
            "status": "done",
            "output": "edit_reply is an LLM tool; call it with old/new while generating.",
        }))
        return

    args = req.get("args") or {}
    old = args.get("old")
    new = args.get("new")
    if not isinstance(old, str) or not old:
        print(json.dumps({"status": "error", "error": "old must be a non-empty string"}))
        return
    if not isinstance(new, str):
        print(json.dumps({"status": "error", "error": "new must be a string"}))
        return

    config = req.get("config") or {}
    activate = bool(config.get("auto_activate", True))
    print(json.dumps({
        "status": "done",
        "output": diff_text(old, new),
        "action": {
            "type": "patch",
            "patches": [{"old": old, "new": new}],
            "activate": activate,
        },
    }))


if __name__ == "__main__":
    main()
