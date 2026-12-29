import asyncio
import base64
import json
import logging
import os
import sys
from io import BytesIO
from pathlib import Path

import aiosqlite
import pytest
from PIL import Image

import focus.db.plugins as plugin_db
import focus.plugins.loader as loader
from focus.plugins import (
    ConfigField,
    PatchOp,
    PluginAction,
    PluginFile,
    PluginLog,
    PluginResult,
    PluginSpec,
    PluginTool,
    ToolArg,
    ToolCall,
)
from focus.plugins.actions import apply_patches, apply_result, create_swipe, validate_patch
from focus.plugins.builtin import (
    execute_shell,
    get_builtin_plugins,
    list_dir,
    read_file,
    read_image,
)
from focus.plugins.loader import find_plugin, get_all_plugins, load_plugins, reload_plugins
from focus.plugins.runner import (
    build_envelope,
    collect_secrets,
    resolve_config,
    run_plugin,
    synthetic_envelope,
)
from focus.plugins.tools import (
    active_plugins,
    clamp_tool_iterations,
    coerce_array_args,
    to_provider_tools,
    truncate,
    validate_tool_args,
)
from focus.plugins.triggers import run_trigger_sync, schedule_trigger
from tests.helpers import create_character, create_chat, create_persona, create_preset


def _write_plugin(root: Path, folder: str, manifest: dict, script: str | None = None) -> Path:
    d = root / folder
    d.mkdir(parents=True)
    (d / "plugin.json").write_text(json.dumps(manifest))
    if script is not None:
        (d / "run.py").write_text(script)
    return d


def _spec_with_script(tmp_path: Path, source: str, name: str = "probe", **kwargs) -> PluginSpec:
    folder = tmp_path / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "run.py").write_text(source)
    spec = PluginSpec(name=name, command=[sys.executable, "run.py"], **kwargs)
    spec.directory = folder.resolve()
    return spec


async def _chat_and_db(client, tmp_test_dir, *, first_mes: str = "Hello"):
    char = await create_character(client, "Char", first_mes=first_mes)
    persona = await create_persona(client, "Pers")
    preset = await create_preset(client, "Pre")
    chat = await create_chat(client, char["id"], persona["id"], preset["id"])
    detail = await client.get(f"/api/chats/{chat['id']}")
    messages = detail.json()["messages"]
    db_path = os.path.join(tmp_test_dir, "test.db")
    return chat, messages, db_path


class TestManifestValidation:
    def test_valid_manifest_defaults(self):
        spec = PluginSpec.model_validate(
            {
                "name": "x",
                "description": "desc",
                "command": "python3 script.py --flag",
            }
        )
        assert spec.name == "x"
        assert spec.command == ["python3", "script.py", "--flag"]
        assert spec.roles == ["assistant"]
        assert spec.needs == []
        assert spec.triggers == ["manual"]
        assert spec.category == "General"
        assert spec.timeout == 30
        assert spec.icon == ""
        assert spec.secrets == []
        assert spec.config == []
        assert spec.tool is None

    def test_config_fields_and_tool_args(self):
        spec = PluginSpec.model_validate(
            {
                "name": "x",
                "command": ["true"],
                "config": [
                    {"name": "mode", "type": "string", "default": "a", "enum": ["a", "b"]},
                    {"name": "count", "type": "integer", "required": True},
                ],
                "tool": {
                    "description": "tool desc",
                    "writes": True,
                    "multimodal": True,
                    "args": [
                        {"name": "q", "type": "string", "description": "query"},
                        {
                            "name": "tags",
                            "type": "array",
                            "required": False,
                            "items": {"type": "string"},
                        },
                    ],
                },
            }
        )
        assert [f.name for f in spec.config] == ["mode", "count"]
        assert spec.config[0].enum == ["a", "b"]
        assert spec.config[1].required is True
        assert spec.tool.description == "tool desc"
        assert spec.tool.writes is True
        assert spec.tool.multimodal is True
        assert spec.tool.args[0].required is True
        assert spec.tool.args[1].required is False
        assert spec.tool.args[1].items == {"type": "string"}

    def test_tool_description_defaults_empty(self):
        spec = PluginSpec.model_validate(
            {"name": "x", "command": "true", "tool": {"args": []}}
        )
        assert spec.tool is not None
        assert spec.tool.description == ""

    def test_rejects_invalid_roles_needs_triggers_and_types(self):
        for bad in (
            {"roles": ["system"]},
            {"needs": ["bogus"]},
            {"triggers": ["nope"]},
            {"config": [{"name": "p", "type": "weird"}]},
            {"tool": {"description": "d", "args": [{"name": "a", "type": "weird"}]}},
        ):
            with pytest.raises(Exception):
                PluginSpec.model_validate({"name": "x", "command": ["true"], **bad})

    def test_command_required_for_external_but_not_for_handler(self):
        with pytest.raises(Exception):
            PluginSpec(name="x")
        with pytest.raises(Exception):
            PluginSpec(name="x", command=[])
        spec = PluginSpec(name="x", handler=lambda env: "ok")
        assert spec.command is None

    def test_action_validation(self):
        action = PluginAction(type="patch", patches=[{"old": "a", "new": "b"}])
        assert action.activate is True
        assert action.patches[0].old == "a"
        with pytest.raises(Exception):
            PluginAction(type="patch")
        with pytest.raises(Exception):
            PluginAction(type="patch", patches=[])
        with pytest.raises(Exception):
            PatchOp(old="", new="x")
        with pytest.raises(Exception):
            PluginAction(type="unknown")

    def test_result_file_and_log_validation(self):
        f = PluginFile(name="a.txt", data="AA==")
        assert f.attach is True
        assert f.send_to_model is False
        log = PluginLog(message="hi")
        assert log.level == "info"
        with pytest.raises(Exception):
            PluginLog(level="bogus", message="x")
        with pytest.raises(Exception):
            PluginResult(status="bogus")
        with pytest.raises(Exception):
            PluginFile(name="a", data="AA==", mime="image/png", attach="maybe")

    def test_tool_call_dataclass(self):
        call = ToolCall(id="c1", name="read_file", arguments={"path": "/x"})
        assert call.id == "c1"
        assert call.arguments["path"] == "/x"


class TestLoader:
    def test_scans_immediate_folders_and_skips_hidden_and_malformed(self, tmp_path, caplog):
        root = tmp_path / "plugins"
        root.mkdir()
        good = _write_plugin(root, "good", {"name": "good", "command": "true"})
        _write_plugin(root, ".hidden", {"name": "hidden", "command": "true"})
        _write_plugin(root, "broken", {"name": "broken", "command": "true"})
        (root / "broken" / "plugin.json").write_text("{not json")
        (root / "no_manifest").mkdir()
        _write_plugin(root, "nested/deep", {"name": "deep", "command": "true"})
        (root / "file.txt").write_text("x")

        with caplog.at_level(logging.WARNING):
            specs = load_plugins(root)

        assert [s.name for s in specs] == ["good"]
        assert specs[0].directory == good.resolve()
        assert any(r.levelno >= logging.WARNING for r in caplog.records)

    def test_loads_examples_and_top_level_wins_name_conflict(self, tmp_path):
        root = tmp_path / "plugins"
        root.mkdir()
        _write_plugin(root, "examples/shipped", {"name": "shipped", "command": ["true"]})
        _write_plugin(root, "examples/override", {"name": "override", "command": ["example"]})
        _write_plugin(root, "override", {"name": "override", "command": ["user"]})

        specs = {s.name: s for s in load_plugins(root)}
        assert set(specs) == {"shipped", "override"}
        assert specs["shipped"].directory == (root / "examples" / "shipped").resolve()
        assert specs["override"].command == ["user"]

    def test_missing_directory_is_empty(self, tmp_path):
        assert load_plugins(tmp_path / "missing") == []

    def test_get_all_plugins_combines_builtins_and_reload_picks_changes(self, tmp_path, monkeypatch):
        root = tmp_path / "plugins"
        root.mkdir()
        _write_plugin(root, "a", {"name": "a", "command": "true"})
        monkeypatch.setattr(loader, "PLUGINS_DIR", root)
        monkeypatch.setattr(loader, "_cache", None)

        names = {s.name for s in get_all_plugins()}
        assert {"read_file", "list_dir", "read_image", "execute_shell", "a"} <= names
        assert find_plugin("read_file") is not None
        assert find_plugin("a") is not None
        assert find_plugin("missing") is None

        _write_plugin(root, "b", {"name": "b", "command": "true"})
        assert "b" not in {s.name for s in get_all_plugins()}
        assert "b" in {s.name for s in reload_plugins()}
        assert find_plugin("b") is not None


class TestRunner:
    async def test_subprocess_cwd_stdin_and_json_output(self, tmp_path):
        source = (
            "import json, os, sys\n"
            "req = json.load(sys.stdin)\n"
            "print(json.dumps({'output': req['args']['x'] + '@' + os.getcwd()}))\n"
        )
        spec = _spec_with_script(tmp_path, source)
        result = await run_plugin(spec, {"args": {"x": "hi"}})
        assert result.status == "done"
        assert result.output == f"hi@{spec.directory}"

    async def test_error_key_marks_error(self, tmp_path):
        spec = _spec_with_script(
            tmp_path, "import json, sys; json.load(sys.stdin); print(json.dumps({'error': 'boom'}))"
        )
        result = await run_plugin(spec, {})
        assert result.status == "error"
        assert "boom" in result.error

    async def test_error_key_without_status_preserves_payload(self):
        result = await run_plugin(
            PluginSpec(
                name="h",
                handler=lambda e: {
                    "error": "boom",
                    "output": "partial",
                    "action": {"type": "create_swipe", "content": "rewritten"},
                    "files": [{"name": "a.txt", "data": "YQ==", "mime": "text/plain"}],
                    "logs": [{"level": "warning", "message": "careful"}],
                },
            ),
            {},
        )
        assert result.status == "error"
        assert result.error == "boom"
        assert result.output == "partial"
        assert result.action is not None
        assert result.action.content == "rewritten"
        assert [f.name for f in result.files] == ["a.txt"]
        assert [log.message for log in result.logs] == ["careful"]

    async def test_status_error_marks_error(self, tmp_path):
        spec = _spec_with_script(
            tmp_path,
            "import json, sys; json.load(sys.stdin); "
            "print(json.dumps({'status': 'error', 'error': 'bad'}))",
        )
        result = await run_plugin(spec, {})
        assert result.status == "error"
        assert "bad" in result.error

    async def test_nonzero_exit_surfaces_stderr(self, tmp_path):
        spec = _spec_with_script(
            tmp_path, "import sys; print('nope', file=sys.stderr); sys.exit(3)"
        )
        result = await run_plugin(spec, {})
        assert result.status == "error"
        assert "nope" in result.error

    async def test_plain_stdout_becomes_output(self, tmp_path):
        spec = _spec_with_script(tmp_path, "import sys; sys.stdin.read(); print('raw text')")
        result = await run_plugin(spec, {})
        assert result.status == "done"
        assert result.output == "raw text\n"

    async def test_invalid_json_shape_is_error(self, tmp_path):
        list_out = _spec_with_script(
            tmp_path / "list", "import sys; sys.stdin.read(); print('[1, 2]')", name="l"
        )
        result = await run_plugin(list_out, {})
        assert result.status == "error"
        bad_status = _spec_with_script(
            tmp_path / "status",
            'import sys; sys.stdin.read(); print(\'{"status": "weird"}\')',
            name="s",
        )
        result = await run_plugin(bad_status, {})
        assert result.status == "error"

    async def test_timeout_is_error(self, tmp_path):
        spec = _spec_with_script(tmp_path, "import time; time.sleep(2)")
        spec.timeout = 0.2
        result = await run_plugin(spec, {})
        assert result.status == "error"
        assert result.error

    async def test_python_handler_runtimes(self):
        assert (await run_plugin(PluginSpec(name="h", handler=lambda e: "hello"), {})).output == "hello"

        dict_result = await run_plugin(
            PluginSpec(name="h", handler=lambda e: {"output": "dict", "status": "done"}), {}
        )
        assert dict_result.output == "dict"

        result_obj = PluginResult(status="done", output="obj")
        assert (await run_plugin(PluginSpec(name="h", handler=lambda e: result_obj), {})).output == "obj"

        assert (await run_plugin(PluginSpec(name="h", handler=lambda e: None), {})).status == "done"

        def boom(env):
            raise RuntimeError("handler boom")

        failed = await run_plugin(PluginSpec(name="h", handler=boom), {})
        assert failed.status == "error"
        assert "handler boom" in failed.error

    def test_array_coercion_and_required_args(self):
        spec = PluginSpec(
            name="x",
            handler=lambda e: "",
            tool=PluginTool(
                args=[
                    ToolArg(name="q", type="string"),
                    ToolArg(name="loras", type="array", required=False, items={"type": "object"}),
                    ToolArg(name="count", type="integer", required=False),
                ]
            ),
        )
        assert coerce_array_args(spec, {"loras": [{"name": "a"}]})["loras"] == [{"name": "a"}]
        assert coerce_array_args(spec, {"loras": '[{"name": "a"}]'})["loras"] == [{"name": "a"}]
        assert coerce_array_args(spec, {"loras": "my_lora"})["loras"] == ["my_lora"]
        assert coerce_array_args(spec, {"loras": 5})["loras"] == [5]
        assert coerce_array_args(spec, {"loras": None})["loras"] is None
        assert coerce_array_args(spec, {"count": "5"})["count"] == "5"

        assert validate_tool_args(spec, {"q": "ok"}) is None
        err = validate_tool_args(spec, {})
        assert err and "q" in err


class TestEnvelope:
    async def test_needs_gating_target_macros_and_chat_context(self, client, tmp_test_dir):
        chat, messages, db_path = await _chat_and_db(
            client, tmp_test_dir, first_mes="Hi {{user}} from {{char}}"
        )
        msg = messages[0]
        assert msg["role"] == "assistant"

        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            target_spec = PluginSpec(name="p", handler=lambda e: "", needs=["target"])
            env, target, chat_ctx = await build_envelope(
                db, target_spec, invocation="manual", chat_id=chat["id"], message_id=msg["id"]
            )
            assert "target" in env
            assert "chat" not in env
            assert "transcript" not in env
            assert env["args"] == {}
            assert target["message_id"] == msg["id"]
            assert target["content"] == "Hi Pers from Char"
            assert target["raw_content"] == "Hi {{user}} from {{char}}"
            assert target["segments"][0]["type"] == "text"
            assert "{{user}}" in target["segments"][0]["content"]
            assert chat_ctx["id"] == chat["id"]

            chat_spec = PluginSpec(name="p", handler=lambda e: "", needs=["chat", "transcript"])
            env, _, _ = await build_envelope(
                db, chat_spec, invocation="manual", chat_id=chat["id"], message_id=msg["id"]
            )
            assert "target" not in env
            assert env["chat"]["id"] == chat["id"]
            assert env["chat"]["character"] == "Char"
            assert env["chat"]["persona"] == "Pers"
            assert env["chat"]["preset"] == "Pre"
            assert any(
                t["role"] == "assistant" and t["content"] == "Hi Pers from Char"
                for t in env["transcript"]
            )
            assert all(set(t) == {"role", "content"} for t in env["transcript"])

    async def test_args_only_for_llm_invocation(self, client, tmp_test_dir):
        chat, messages, db_path = await _chat_and_db(client, tmp_test_dir)
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            spec = PluginSpec(name="p", handler=lambda e: "", needs=["target"])
            manual, _, _ = await build_envelope(
                db, spec, invocation="manual", chat_id=chat["id"], message_id=messages[0]["id"],
                args={"old": "a"},
            )
            assert manual["args"] == {}
            llm, _, _ = await build_envelope(
                db, spec, invocation="llm", chat_id=chat["id"], message_id=messages[0]["id"],
                args={"old": "a"},
            )
            assert llm["args"] == {"old": "a"}

    async def test_config_defaults_stored_overrides_and_listed_secrets(self, client, tmp_test_dir):
        chat, messages, db_path = await _chat_and_db(client, tmp_test_dir)
        spec = PluginSpec(
            name="p",
            handler=lambda e: "",
            needs=["target"],
            secrets=["API_KEY"],
            config=[
                ConfigField(name="a", type="integer", default=1),
                ConfigField(name="b", type="integer", default=2),
            ],
        )
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            await plugin_db.set_config(db, "p", {"b": 20})
            await db.execute("INSERT INTO secrets (name, value) VALUES ('API_KEY', 'secret')")
            await db.execute("INSERT INTO secrets (name, value) VALUES ('OTHER', 'nope')")
            await db.commit()

            env, _, _ = await build_envelope(
                db, spec, invocation="manual", chat_id=chat["id"],
                message_id=messages[0]["id"], config_overrides={"b": 30, "ignored": 1},
            )
            assert env["config"] == {"a": 1, "b": 30}
            assert env["secrets"] == {"API_KEY": "secret"}
            assert await collect_secrets(db, ["API_KEY"]) == {"API_KEY": "secret"}

    def test_resolve_config_and_synthetic_envelope(self):
        spec = PluginSpec(
            name="p",
            handler=lambda e: "",
            needs=["chat", "target", "transcript"],
            config=[ConfigField(name="a", type="integer", default=1)],
        )
        assert resolve_config(spec, {"a": 2}, {"a": 3}) == {"a": 3}
        env = synthetic_envelope(spec, "text", {"a": 1}, {"S": "v"})
        assert env["invocation"] == "manual"
        assert env["target"]["content"] == "text"
        assert env["transcript"] == [{"role": "assistant", "content": "text"}]
        assert env["config"] == {"a": 1}
        assert env["secrets"] == {"S": "v"}
        assert env["args"] == {}

        plain = PluginSpec(name="plain", handler=lambda e: "")
        env = synthetic_envelope(plain, "text", {})
        assert "chat" not in env and "target" not in env and "transcript" not in env


class TestPatches:
    def _segments(self):
        return [
            {"type": "text", "content": "Hello world"},
            {"type": "reasoning", "html": "thinking Hello"},
            {"type": "tool_boundary", "tool_calls": [{"id": "c1", "result": "Hello"}]},
            {"type": "text", "content": "Bye"},
        ]

    def test_patches_only_text_segments_and_does_not_mutate_input(self):
        segments = self._segments()
        patched, err = apply_patches(segments, [PatchOp(old="Hello", new="Hi")])
        assert err is None
        assert patched[0]["content"] == "Hi world"
        assert patched[1] == segments[1]
        assert patched[2] == segments[2]
        assert patched[3] == segments[3]
        assert segments[0]["content"] == "Hello world"

    def test_reasoning_and_tool_boundary_are_never_matched(self):
        segments = self._segments()
        _, err = apply_patches(segments, [PatchOp(old="thinking", new="x")])
        assert err is not None
        _, err = apply_patches(segments, [PatchOp(old="c1", new="x")])
        assert err is not None

    def test_missing_and_ambiguous_rejected(self):
        segments = self._segments()
        _, err = apply_patches(segments, [PatchOp(old="absent", new="x")])
        assert err is not None
        _, err = apply_patches(segments, [PatchOp(old="Hello", new="x"), PatchOp(old="Hello", new="y")])
        assert err is not None
        ambiguous = [{"type": "text", "content": "aa"}, {"type": "text", "content": "aa"}]
        _, err = apply_patches(ambiguous, [PatchOp(old="a", new="b")])
        assert err is not None
        assert validate_patch(ambiguous, [PatchOp(old="a", new="b")]) is not None
        assert validate_patch(segments, [PatchOp(old="world", new="there")]) is None

    def test_sequential_stacking(self):
        segments = [{"type": "text", "content": "Hello world"}]
        patched, err = apply_patches(
            segments,
            [PatchOp(old="Hello", new="Hi"), PatchOp(old="Hi world", new="Hey there")],
        )
        assert err is None
        assert patched[0]["content"] == "Hey there"

    async def test_create_swipe_activate_flag(self, client, tmp_test_dir):
        chat, messages, db_path = await _chat_and_db(client, tmp_test_dir)
        msg_id = messages[0]["id"]
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            first = await create_swipe(db, chat["id"], msg_id, content="Inactive", activate=False)
            await db.commit()
            assert first["variant_index"] == 1
            async with db.execute(
                "SELECT active_index FROM messages WHERE id = ?", (msg_id,)
            ) as cur:
                assert (await cur.fetchone())["active_index"] == 0
            async with db.execute(
                "SELECT content FROM message_variants WHERE message_id = ? AND variant_index = 1",
                (msg_id,),
            ) as cur:
                assert (await cur.fetchone())["content"] == "Inactive"

            second = await create_swipe(db, chat["id"], msg_id, content="Active", activate=True)
            await db.commit()
            assert second["variant_index"] == 2
            async with db.execute(
                "SELECT active_index FROM messages WHERE id = ?", (msg_id,)
            ) as cur:
                assert (await cur.fetchone())["active_index"] == 2


class TestApplyResult:
    async def _setup(self, client, tmp_test_dir):
        chat, messages, db_path = await _chat_and_db(client, tmp_test_dir, first_mes="Hello world")
        msg = messages[0]
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT id FROM message_variants WHERE message_id = ? AND variant_index = 0",
                (msg["id"],),
            )
            variant_id = (await cur.fetchone())["id"]
        return chat, msg, variant_id, db_path

    async def test_files_attach_default_and_opt_out_and_logs(self, client, tmp_test_dir):
        chat, msg, variant_id, db_path = await self._setup(client, tmp_test_dir)
        target = {
            "message_id": msg["id"],
            "variant_id": variant_id,
            "role": "assistant",
            "segments": [{"type": "text", "content": "Hello world"}],
        }
        attached = base64.b64encode(b"note").decode()
        result = PluginResult(
            status="done",
            output="done",
            files=[
                PluginFile(name="note.txt", data=attached, mime="text/plain"),
                PluginFile(
                    name="play.png", data=attached, mime="image/png",
                    attach=False, send_to_model=True,
                ),
            ],
            logs=[PluginLog(level="success", message="attached note")],
        )
        spec = PluginSpec(name="p", handler=lambda e: "")
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            summary = await apply_result(
                db, spec, result, {"id": chat["id"]}, target
            )
            await db.commit()
            assert summary["status"] == "done"
            assert summary["output"] == "done"
            assert summary["attachments_added"] == 1
            assert len(summary["files"]) == 2
            assert any(log["message"] == "attached note" for log in summary["logs"])
            async with db.execute(
                "SELECT COUNT(*) FROM message_attachments WHERE message_id = ?", (msg["id"],)
            ) as cur:
                assert (await cur.fetchone())[0] == 1
            async with db.execute(
                "SELECT COUNT(*) FROM messages WHERE chat_id = ?", (chat["id"],)
            ) as cur:
                assert (await cur.fetchone())[0] == 1, "send_to_model is ignored for non-llm runs"

    async def test_error_and_invalid_base64(self, client, tmp_test_dir):
        chat, msg, variant_id, db_path = await self._setup(client, tmp_test_dir)
        target = {"message_id": msg["id"], "variant_id": variant_id, "role": "assistant", "segments": []}
        spec = PluginSpec(name="p", handler=lambda e: "")
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            failed = await apply_result(
                db,
                spec,
                PluginResult(status="error", error="boom"),
                {"id": chat["id"]},
                target,
            )
            assert failed["status"] == "error"
            assert failed["error"] == "boom"

            bad_file = await apply_result(
                db,
                spec,
                PluginResult(files=[PluginFile(name="bad.bin", data="!!!")]),
                {"id": chat["id"]},
                target,
            )
            assert bad_file["files"] == []
            assert any(log["level"] == "error" for log in bad_file["logs"])

    async def test_create_swipe_and_patch_actions(self, client, tmp_test_dir):
        chat, msg, variant_id, db_path = await self._setup(client, tmp_test_dir)
        spec = PluginSpec(name="p", handler=lambda e: "")
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            target = {
                "message_id": msg["id"],
                "variant_id": variant_id,
                "role": "assistant",
                "segments": [{"type": "text", "content": "Hello world"}],
            }
            swiped = await apply_result(
                db,
                spec,
                PluginResult(action=PluginAction(type="create_swipe", content="Swiped")),
                {"id": chat["id"]},
                target,
            )
            await db.commit()
            assert swiped["swipe_created"] is True
            assert swiped["variant_index"] == 1
            async with db.execute(
                "SELECT content FROM message_variants WHERE message_id = ? AND variant_index = 1",
                (msg["id"],),
            ) as cur:
                assert (await cur.fetchone())["content"] == "Swiped"

            patched = await apply_result(
                db,
                spec,
                PluginResult(
                    action=PluginAction(
                        type="patch", patches=[PatchOp(old="world", new="there")]
                    )
                ),
                {"id": chat["id"]},
                {**target, "variant_id": swiped["variant_id"]},
            )
            await db.commit()
            assert patched["swipe_created"] is True
            async with db.execute(
                "SELECT content FROM message_variants WHERE message_id = ? AND variant_index = ?",
                (msg["id"], patched["variant_index"]),
            ) as cur:
                assert (await cur.fetchone())["content"] == "Hello there"

            failed = await apply_result(
                db,
                spec,
                PluginResult(
                    action=PluginAction(
                        type="patch", patches=[PatchOp(old="absent", new="x")]
                    )
                ),
                {"id": chat["id"]},
                target,
            )
            assert failed["status"] == "error"
            assert failed["swipe_created"] is False


class TestToolsHelpers:
    def _spec(self, name, *, writes=False, multimodal=False, tool=True):
        return PluginSpec(
            name=name,
            handler=lambda e: "",
            tool=PluginTool(writes=writes, multimodal=multimodal) if tool else None,
        )

    def test_active_plugins_filtering(self):
        specs = [
            self._spec("read"),
            self._spec("write", writes=True),
            self._spec("multi", multimodal=True),
            self._spec("plain", tool=False),
        ]
        assert {p.name for p in active_plugins(specs, read_only=False)} == {
            "read",
            "write",
            "multi",
        }
        assert {p.name for p in active_plugins(specs, read_only=True)} == {"read", "multi"}
        assert {p.name for p in active_plugins(specs, read_only=False, disable_multimodal=True)} == {
            "read",
            "write",
        }
        assert {
            p.name
            for p in active_plugins(specs, read_only=False, enabled_names={"read", "plain"})
        } == {"read"}

    def test_to_provider_tools_sorted_and_schema_shape(self):
        specs = [
            PluginSpec(
                name="zeta",
                handler=lambda e: "",
                tool=PluginTool(
                    description="Z",
                    args=[ToolArg(name="q", type="string", description="query", enum=["a", "b"])],
                ),
            ),
            PluginSpec(
                name="alpha",
                handler=lambda e: "",
                tool=PluginTool(
                    description="A",
                    args=[
                        ToolArg(name="loras", type="array", required=False, items={"type": "object"})
                    ],
                ),
            ),
        ]
        payload = to_provider_tools(specs)
        assert [p["function"]["name"] for p in payload] == ["alpha", "zeta"]
        alpha = payload[0]["function"]
        assert alpha["description"] == "A"
        assert alpha["parameters"]["properties"]["loras"]["type"] == "array"
        assert alpha["parameters"]["properties"]["loras"]["items"] == {"type": "object"}
        assert alpha["parameters"]["required"] == []
        zeta = payload[1]["function"]
        assert zeta["parameters"]["properties"]["q"]["enum"] == ["a", "b"]
        assert zeta["parameters"]["required"] == ["q"]

    def test_truncate_and_iteration_clamp(self):
        text = "x" * 40000
        cut = truncate(text)
        assert cut.startswith("x" * 32000)
        assert len(cut) < len(text)
        assert truncate("short") == "short"
        assert truncate("abcdef", max_chars=3).startswith("abc")
        assert clamp_tool_iterations(0) == 0
        assert clamp_tool_iterations(-5) == 0
        assert clamp_tool_iterations(9999) == 100
        assert clamp_tool_iterations(25) == 25
        assert clamp_tool_iterations("abc") == 25
        assert clamp_tool_iterations("5") == 5


class TestBuiltins:
    def test_execute_shell_timeout_clamp_floor_default(self, monkeypatch):
        captured = {}

        class FakeResult:
            stdout = ""
            stderr = ""
            returncode = 0

        def fake_run(cmd, **kwargs):
            captured["timeout"] = kwargs["timeout"]
            return FakeResult()

        monkeypatch.setattr("focus.plugins.builtin.subprocess.run", fake_run)
        execute_shell("echo hi", timeout_s=99999)
        assert 10 < captured["timeout"] <= 60
        execute_shell("echo hi", timeout_s=-5)
        assert captured["timeout"] == 1
        execute_shell("echo hi")
        assert captured["timeout"] == 10

    def test_execute_shell_output_stderr_and_exit_code(self):
        out = execute_shell("echo out; echo err >&2")
        assert "out" in out
        assert "err" in out
        assert "7" in execute_shell("exit 7")

    def test_read_file_limits_truncation_and_errors(self, tmp_path):
        big = tmp_path / "big.txt"
        big.write_text("x" * 100000)
        assert len(read_file(str(big))) <= 32000

        lines = tmp_path / "lines.txt"
        lines.write_text("\n".join(f"line {i}" for i in range(100)))
        out = read_file(str(lines), lines=5)
        assert out.count("\n") == 5
        assert out.startswith("line 0")
        assert read_file(str(lines), lines=0) == ""
        with pytest.raises(ValueError):
            read_file(str(lines), lines=-1)
        with pytest.raises(FileNotFoundError):
            read_file(str(tmp_path / "missing.txt"))
        exact = tmp_path / "exact.txt"
        exact.write_text("y" * 32000)
        assert len(read_file(str(exact))) == 32000
        with pytest.raises(ValueError):
            read_file(str(tmp_path))

    def test_list_dir(self, tmp_path):
        (tmp_path / "b.txt").write_text("x")
        (tmp_path / "a").mkdir()
        assert list_dir(str(tmp_path)).split("\n") == ["a\tdir", "b.txt\tfile"]
        empty = tmp_path / "empty"
        empty.mkdir()
        assert list_dir(str(empty)) == "(empty directory)"
        with pytest.raises(FileNotFoundError):
            list_dir(str(tmp_path / "missing"))

    def test_read_image_local(self, tmp_path):
        buf = BytesIO()
        Image.new("RGB", (4, 4)).save(buf, format="PNG")
        path = tmp_path / "img.png"
        path.write_bytes(buf.getvalue())
        out = read_image(str(path))
        assert out["image"]["mime"] == "image/png"
        assert base64.b64decode(out["image"]["base64"]) == buf.getvalue()
        with pytest.raises(FileNotFoundError):
            read_image(str(tmp_path / "missing.png"))

    def test_read_image_url_safety_blocks_non_global_targets(self):
        for url in (
            "http://127.0.0.1:8080/x.png",
            "http://localhost/x.png",
            "http://169.254.169.254/latest/meta-data/",
            "http://10.0.0.1/x.png",
            "http://[::1]/x.png",
            "http:///x.png",
        ):
            with pytest.raises(RuntimeError):
                read_image(url)
        with pytest.raises(FileNotFoundError):
            read_image("file:///etc/passwd")

    def test_read_image_url_dns_and_unparsable(self, monkeypatch):
        def fail(host, port=None):
            raise OSError("no such host")

        monkeypatch.setattr("focus.plugins.builtin.socket.getaddrinfo", fail)
        with pytest.raises(RuntimeError):
            read_image("http://does-not-exist.example/x.png")

        monkeypatch.setattr(
            "focus.plugins.builtin.socket.getaddrinfo",
            lambda host, port=None: [((2, 1, 6, "", ("not-an-ip", 0)))],
        )
        with pytest.raises(RuntimeError):
            read_image("http://weird.example/x.png")

    def test_read_image_url_fetch_and_redirect_safety(self, monkeypatch):
        raw = b"\x89PNG fake"

        class Resp:
            headers = {"Content-Type": "image/png"}

            def read(self, n):
                return raw

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        class Opener:
            def open(self, req, timeout=30):
                return Resp()

        monkeypatch.setattr("focus.plugins.builtin.build_opener", lambda *a, **k: Opener())
        out = read_image("https://8.8.8.8/x.png")
        assert out["image"]["mime"] == "image/png"
        assert base64.b64decode(out["image"]["base64"]) == raw

        class RedirectOpener:
            def __init__(self, handler):
                self.handler = handler

            def open(self, req, timeout=30):
                from urllib.request import Request

                self.handler.redirect_request(
                    Request("https://example.com/start"), None, 302, "moved", {},
                    "http://127.0.0.1/target",
                )
                return Resp()

        captured = {}

        def capture_opener(*args, **kwargs):
            handler = args[0]
            captured["handler"] = handler
            return RedirectOpener(handler)

        monkeypatch.setattr("focus.plugins.builtin.build_opener", capture_opener)
        with pytest.raises(RuntimeError):
            read_image("https://8.8.8.8/start")

        monkeypatch.setattr("focus.plugins.builtin._MAX_URL_FETCH_BYTES", 4)
        monkeypatch.setattr("focus.plugins.builtin.build_opener", lambda *a, **k: Opener())
        with pytest.raises(RuntimeError):
            read_image("https://8.8.8.8/x.png")

    async def test_builtins_listed_as_plugins_and_handlers_run(self, tmp_path):
        specs = {s.name: s for s in get_builtin_plugins()}
        assert {"read_file", "list_dir", "read_image", "execute_shell"} <= set(specs)
        for spec in specs.values():
            assert spec.tool is not None
            assert "manual" not in spec.triggers

        f = tmp_path / "a.txt"
        f.write_text("hello")
        res = await run_plugin(specs["read_file"], {"args": {"path": str(f)}})
        assert res.status == "done" and "hello" in res.output

        res = await run_plugin(specs["list_dir"], {"args": {"path": str(tmp_path)}})
        assert "a.txt" in res.output

        res = await run_plugin(specs["execute_shell"], {"args": {"command": "echo hi"}})
        assert "hi" in res.output

        buf = BytesIO()
        Image.new("RGB", (2, 2)).save(buf, format="PNG")
        img = tmp_path / "i.png"
        img.write_bytes(buf.getvalue())
        res = await run_plugin(specs["read_image"], {"args": {"path": str(img)}})
        assert res.status == "done"
        assert len(res.files) == 1
        assert res.files[0].mime == "image/png"
        assert res.files[0].send_to_model is True
        assert res.files[0].attach is False


class TestTriggers:
    async def _setup(self, client, tmp_test_dir):
        chat, messages, db_path = await _chat_and_db(
            client, tmp_test_dir, first_mes="Hello world"
        )
        return chat, messages[0], db_path

    async def test_sync_trigger_applies_result_and_reports_plugin_name(
        self, client, tmp_test_dir, monkeypatch
    ):
        chat, msg, db_path = await self._setup(client, tmp_test_dir)
        calls = []

        def handler(env):
            calls.append(env["target"]["content"])
            return {
                "status": "done",
                "action": {"type": "create_swipe", "content": env["target"]["content"].upper()},
                "logs": [{"level": "success", "message": "rewrote"}],
            }

        spec = PluginSpec(
            name="rewriter", handler=handler, triggers=["generation_end"], roles=["assistant"],
            needs=["target"],
        )
        monkeypatch.setattr(loader, "_cache", [spec])
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            await plugin_db.set_chat_states(db, chat["id"], {"rewriter": True})
            await db.commit()
            summaries = await run_trigger_sync(db, chat["id"], "generation_end", msg["id"])
            assert len(summaries) == 1
            assert summaries[0]["plugin"] == "rewriter"
            assert summaries[0]["status"] == "done"
            assert summaries[0]["swipe_created"] is True
            assert calls == ["Hello world"]
            async with db.execute(
                "SELECT content FROM message_variants WHERE message_id = ? AND variant_index = 1",
                (msg["id"],),
            ) as cur:
                assert (await cur.fetchone())["content"] == "HELLO WORLD"

    async def test_trigger_gating_enabled_event_and_role(self, client, tmp_test_dir, monkeypatch):
        chat, msg, db_path = await self._setup(client, tmp_test_dir)
        calls = []

        def handler(env):
            calls.append(env)
            return {"status": "done"}

        spec = PluginSpec(
            name="p", handler=handler, triggers=["generation_end"], roles=["assistant"],
            needs=["target"],
        )
        monkeypatch.setattr(loader, "_cache", [spec])
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            assert await run_trigger_sync(db, chat["id"], "generation_end", msg["id"]) == []
            await plugin_db.set_chat_states(db, chat["id"], {"p": True})
            await db.commit()
            assert await run_trigger_sync(db, chat["id"], "edit", msg["id"]) == []
            assert calls == []

            user_spec = PluginSpec(
                name="user_only", handler=handler, triggers=["generation_end"],
                roles=["user"], needs=["target"],
            )
            monkeypatch.setattr(loader, "_cache", [user_spec])
            await plugin_db.set_chat_states(db, chat["id"], {"user_only": True})
            await db.commit()
            assert await run_trigger_sync(db, chat["id"], "generation_end", msg["id"]) == []
            assert calls == []

    async def test_fire_and_forget_trigger_runs_in_background(
        self, client, tmp_test_dir, monkeypatch
    ):
        chat, msg, db_path = await self._setup(client, tmp_test_dir)

        def handler(env):
            return {
                "status": "done",
                "action": {"type": "create_swipe", "content": "Async"},
            }

        spec = PluginSpec(
            name="async_plugin", handler=handler, triggers=["generation_end"],
            roles=["assistant"], needs=["target"],
        )
        monkeypatch.setattr(loader, "_cache", [spec])
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            await plugin_db.set_chat_states(db, chat["id"], {"async_plugin": True})
            await db.commit()
            await schedule_trigger(db, chat["id"], "generation_end", msg["id"])

        count = 0
        for _ in range(80):
            await asyncio.sleep(0.05)
            async with aiosqlite.connect(db_path) as db:
                async with db.execute(
                    "SELECT COUNT(*) FROM message_variants WHERE message_id = ?", (msg["id"],)
                ) as cur:
                    count = (await cur.fetchone())[0]
            if count >= 2:
                break
        assert count >= 2
