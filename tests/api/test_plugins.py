import asyncio
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import aiosqlite
import pytest

import focus.plugins.loader as plugin_loader
from tests.helpers import create_character, create_chat, create_persona, parse_html


@pytest.fixture(scope="module", autouse=True)
def _use_test_fixture_plugins():
    original = plugin_loader.PLUGINS_DIR
    plugin_loader.PLUGINS_DIR = Path("tests/fixtures/plugins").resolve()
    plugin_loader._cache = None
    yield
    plugin_loader.PLUGINS_DIR = original
    plugin_loader._cache = None


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class _FakeProvider:
    supports_prefill = True
    echoes_prefill = True
    supports_tools = True

    def __init__(self, events):
        self.events = list(events)
        self.calls = 0

    async def supported_modalities(self, model):
        return None

    async def stream_complete(self, messages, **kwargs):
        self.calls += 1
        for e in self.events:
            yield e


def _db_path(tmp_test_dir):
    return os.path.join(tmp_test_dir, "test.db")


async def _assistant_variants(db_path, chat_id):
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(
            "SELECT mv.content FROM message_variants mv "
            "JOIN messages m ON mv.message_id = m.id "
            "WHERE m.chat_id = ? AND m.role = 'assistant' "
            "ORDER BY mv.variant_index",
            (chat_id,),
        )
        return [dict(r) for r in await cur.fetchall()]


async def _insert_message(db_path, chat_id, role, position, content):
    msg_id = str(uuid.uuid4())
    now = _now_iso()
    async with aiosqlite.connect(db_path) as db:
        await db.execute(
            "INSERT INTO messages (id, chat_id, role, position, active_index, created_at)"
            " VALUES (?, ?, ?, ?, 0, ?)",
            (msg_id, chat_id, role, position, now),
        )
        await db.execute(
            "INSERT INTO message_variants (id, message_id, variant_index, content, created_at)"
            " VALUES (?, ?, 0, ?, ?)",
            (str(uuid.uuid4()), msg_id, content, now),
        )
        await db.commit()
    return msg_id


def _sse_events(resp):
    events = []
    for line in resp.text.splitlines():
        line = line.strip()
        if not line.startswith("data: "):
            continue
        try:
            events.append(json.loads(line[6:]))
        except json.JSONDecodeError:
            pass
    return events


async def _greeting_message(client, *, first_mes="Hello world"):
    char = await create_character(client, "Char", first_mes=first_mes)
    chat = await create_chat(client, character_id=char["id"])
    msg = (await client.get(f"/api/chats/{chat['id']}")).json()["messages"][0]
    return chat, msg


class TestPluginsApi:
    async def test_create_swipe_rewrite(self, client):
        char = await create_character(client, "Char", first_mes="Hello world")
        chat = await create_chat(client, character_id=char["id"])
        msg = (await client.get(f"/api/chats/{chat['id']}")).json()["messages"][0]

        resp = await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"caps_rewrite": True}},
        )
        assert resp.status_code == 200

        resp = await client.post(
            "/api/plugins/caps_rewrite/run",
            json={"chat_id": chat["id"], "message_id": msg["id"]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["swipe_created"] is True
        assert data["variant_index"] == 1
        assert data["status"] == "done"
        assert data["logs"]

        resp = await client.get(f"/api/chats/{chat['id']}/messages/{msg['id']}")
        assert resp.json()["content"] == "HELLO WORLD"

    async def test_rewrite_preserves_reasoning_and_tool_calls(self, client, tmp_test_dir):
        char = await create_character(client, "Char", first_mes="Hello world")
        chat = await create_chat(client, character_id=char["id"])
        msg = (await client.get(f"/api/chats/{chat['id']}")).json()["messages"][0]

        db_path = _db_path(tmp_test_dir)
        async with aiosqlite.connect(db_path) as db:
            db.row_factory = aiosqlite.Row
            cur = await db.execute(
                "SELECT id FROM message_variants WHERE message_id = ? AND variant_index = 0",
                (msg["id"],),
            )
            variant_id = (await cur.fetchone())["id"]
            await db.execute(
                """INSERT INTO tool_calls
                   (id, chat_id, message_id, variant_id, tool_name, arguments, result, is_error, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (
                    str(uuid.uuid4()), chat["id"], msg["id"], variant_id, "read_file",
                    '{"path": "/x"}', "contents", 0, _now_iso(),
                ),
            )
            await db.execute(
                "UPDATE message_variants SET segments_json = ?, variant_meta = ? WHERE id = ?",
                (
                    json.dumps(
                        [
                            {"type": "text", "content": "before"},
                            {
                                "type": "tool_boundary",
                                "tool_calls": [
                                    {
                                        "id": "call_1",
                                        "type": "function",
                                        "function": {
                                            "name": "read_file",
                                            "arguments": '{"path": "/x"}',
                                        },
                                        "result": "contents",
                                        "is_error": False,
                                    }
                                ],
                            },
                            {"type": "reasoning", "html": "source thinking", "index": 0},
                            {"type": "text", "content": "after"},
                        ]
                    ),
                    json.dumps({"reasoning": "source thinking"}),
                    variant_id,
                ),
            )
            await db.commit()

        await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"caps_rewrite": True}},
        )
        resp = await client.post(
            "/api/plugins/caps_rewrite/run",
            json={"chat_id": chat["id"], "message_id": msg["id"]},
        )
        assert resp.status_code == 200
        assert resp.json()["swipe_created"] is True

        got = (await client.get(f"/api/chats/{chat['id']}/messages/{msg['id']}")).json()
        assert got["reasoning"] == "source thinking"
        assert got["tool_calls"]
        assert got["tool_calls"][0]["function"]["name"] == "read_file"
        seg_types = [s["type"] for s in got["segments"]]
        assert "tool_boundary" in seg_types
        assert "reasoning" in seg_types

    async def test_read_text_returns_output(self, client):
        chat, msg = await _greeting_message(client, first_mes="Speak this")
        resp = await client.post(
            "/api/plugins/read_text/run",
            json={"chat_id": chat["id"], "message_id": msg["id"]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["swipe_created"] is False
        assert data["output"] == "Speak this"
        assert data["status"] == "done"
        assert data["logs"]

    async def test_attach_file(self, client):
        chat, msg = await _greeting_message(client, first_mes="hi")
        resp = await client.post(
            "/api/plugins/attach_note/run",
            json={"chat_id": chat["id"], "message_id": msg["id"]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["attachments_added"] == 1
        assert data["swipe_created"] is False
        assert data["logs"]

        got = await client.get(f"/api/chats/{chat['id']}/messages/{msg['id']}")
        assert len(got.json()["attachments"]) == 1
        assert got.json()["attachments"][0]["mime_type"] == "text/plain"

    async def test_play_only_file_not_attached(self, client):
        chat, msg = await _greeting_message(client, first_mes="hi")
        resp = await client.post(
            "/api/plugins/play_note/run",
            json={"chat_id": chat["id"], "message_id": msg["id"]},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "done"
        assert data["attachments_added"] == 0
        assert len(data["files"]) == 1
        assert data["files"][0]["mime"] == "text/plain"
        assert data["files"][0]["length"] > 0

        got = await client.get(f"/api/chats/{chat['id']}/messages/{msg['id']}")
        assert got.json()["attachments"] == []

    async def test_list_plugins_includes_metadata_and_builtins(self, client):
        resp = await client.get("/api/plugins")
        assert resp.status_code == 200
        by_name = {p["name"]: p for p in resp.json()}
        assert {"caps_rewrite", "read_text", "attach_note", "play_note"} <= set(by_name)
        assert {"read_file", "list_dir", "read_image", "execute_shell"} <= set(by_name)

        caps = by_name["caps_rewrite"]
        assert caps["needs"] == ["target"]
        assert caps["roles"] == ["assistant"]
        assert "generation_end" in caps["triggers"]
        assert caps["config"] == []
        assert caps["tool"] is None

        read_file = by_name["read_file"]
        assert read_file["tool"] is not None
        assert read_file["tool"]["writes"] is False
        assert [a["name"] for a in read_file["tool"]["args"]] == ["path", "lines"]
        assert read_file["tool"]["args"][0]["required"] is True
        assert read_file["tool"]["args"][1]["required"] is False

        shell = by_name["execute_shell"]
        assert shell["tool"]["writes"] is True

    async def test_plugin_with_tool_block_serializes_config_and_tool_metadata(
        self, client, tmp_path, monkeypatch
    ):
        folder = tmp_path / "demo"
        folder.mkdir()
        (folder / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "demo",
                    "description": "demo plugin",
                    "command": ["true"],
                    "category": "Testing",
                    "config": [
                        {
                            "name": "mode",
                            "type": "string",
                            "description": "Mode",
                            "default": "fast",
                            "enum": ["fast", "slow"],
                        }
                    ],
                    "tool": {
                        "description": "does demo things",
                        "writes": True,
                        "multimodal": True,
                        "args": [
                            {"name": "prompt", "type": "string", "description": "text"},
                            {"name": "n", "type": "integer", "required": False},
                        ],
                    },
                }
            )
        )
        monkeypatch.setattr(plugin_loader, "PLUGINS_DIR", tmp_path)
        monkeypatch.setattr(plugin_loader, "_cache", None)

        reload_resp = await client.post("/api/plugins/reload")
        assert reload_resp.status_code == 200
        assert reload_resp.json()["ok"] is True

        resp = await client.get("/api/plugins")
        by_name = {p["name"]: p for p in resp.json()}
        assert {"read_file", "execute_shell", "demo"} <= set(by_name)
        demo = by_name["demo"]
        assert demo["category"] == "Testing"
        assert demo["config"] == [
            {
                "name": "mode",
                "type": "string",
                "description": "Mode",
                "default": "fast",
                "required": False,
                "enum": ["fast", "slow"],
                "items": None,
            }
        ]
        assert demo["tool"]["description"] == "does demo things"
        assert demo["tool"]["writes"] is True
        assert demo["tool"]["multimodal"] is True
        assert [a["name"] for a in demo["tool"]["args"]] == ["prompt", "n"]
        assert demo["tool"]["args"][0]["required"] is True
        assert demo["tool"]["args"][1]["required"] is False

    async def test_reload_endpoint_picks_up_new_plugin_folder(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(plugin_loader, "PLUGINS_DIR", tmp_path)
        monkeypatch.setattr(plugin_loader, "_cache", None)
        await client.get("/api/plugins")

        folder = tmp_path / "late"
        folder.mkdir()
        (folder / "plugin.json").write_text(
            json.dumps({"name": "late_plugin", "command": ["true"]})
        )
        resp = await client.post("/api/plugins/reload")
        assert resp.status_code == 200
        assert resp.json()["count"] >= 5
        names = {p["name"] for p in (await client.get("/api/plugins")).json()}
        assert "late_plugin" in names

    async def test_enable_state_roundtrip(self, client):
        char = await create_character(client, "Char")
        chat = await create_chat(client, character_id=char["id"])
        await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"read_text": True, "caps_rewrite": False}},
        )
        resp = await client.get(f"/api/chats/{chat['id']}/plugins")
        states = resp.json()["states"]
        assert states["read_text"] is True
        assert states["caps_rewrite"] is False

    async def test_unknown_plugin_state_rejected(self, client):
        char = await create_character(client, "Char")
        chat = await create_chat(client, character_id=char["id"])
        resp = await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"nope": True}},
        )
        assert resp.status_code == 400
        states = (await client.get(f"/api/chats/{chat['id']}/plugins")).json()["states"]
        assert "nope" not in states

    async def test_config_save_and_list(self, client):
        resp = await client.put(
            "/api/plugins/caps_rewrite/config",
            json={"greeting": "hello", "count": 2},
        )
        assert resp.status_code == 200
        configs = (await client.get("/api/plugins/config")).json()
        assert configs["caps_rewrite"] == {"greeting": "hello", "count": 2}
        resp = await client.put("/api/plugins/nope/config", json={"x": 1})
        assert resp.status_code == 404

    async def test_run_unknown_plugin_404(self, client):
        chat, msg = await _greeting_message(client, first_mes="hi")
        resp = await client.post(
            "/api/plugins/nope/run",
            json={"chat_id": chat["id"], "message_id": msg["id"]},
        )
        assert resp.status_code == 404

    async def test_test_endpoint_read_text(self, client):
        resp = await client.post("/api/plugins/read_text/test", json={})
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "done"
        assert data["output"] == "Hello from the audio.cpp TTS test."
        assert data["files"] == []

    async def test_test_endpoint_custom_text(self, client):
        resp = await client.post(
            "/api/plugins/read_text/test", json={"text": "Custom test phrase"}
        )
        assert resp.status_code == 200
        assert resp.json()["output"] == "Custom test phrase"

    async def test_test_endpoint_reports_files_without_writing(self, client):
        chat, msg = await _greeting_message(client, first_mes="hi")
        resp = await client.post("/api/plugins/attach_note/test", json={"text": "probe"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "done"
        assert len(data["files"]) == 1
        assert data["files"][0]["mime"] == "text/plain"
        assert data["files"][0]["length"] > 0

        got = await client.get(f"/api/chats/{chat['id']}/messages/{msg['id']}")
        assert got.json()["attachments"] == []

    async def test_test_endpoint_unknown_plugin_404(self, client):
        resp = await client.post("/api/plugins/nope/test", json={})
        assert resp.status_code == 404

    async def test_generation_end_trigger_auto_rewrites(self, client, tmp_test_dir, monkeypatch):
        char = await create_character(client, "Char")
        persona = await create_persona(client, "P")
        chat = await create_chat(client, character_id=char["id"], persona_id=persona["id"])
        resp = await client.post(
            "/api/providers/", json={"name": "T", "type": "openai_compat", "model": "m"}
        )
        prov_id = resp.json()["id"]

        await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"caps_rewrite": True}},
        )

        fake = _FakeProvider(
            [
                {"type": "token", "text": "Hello"},
                {
                    "type": "usage",
                    "usage": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                        "cached_tokens": 0,
                        "reasoning_tokens": 0,
                    },
                },
                {"type": "done"},
            ]
        )
        import focus.providers as providers_mod
        from focus.routers import stream as stream_module

        monkeypatch.setattr(providers_mod, "create_provider", lambda row: fake)
        monkeypatch.setattr(stream_module, "create_provider", lambda row: fake)

        resp = await client.post(
            "/api/stream",
            json={
                "chat_id": chat["id"],
                "provider_id": prov_id,
                "user_message": "hi",
                "samplers": {"stream_enabled": True},
                "regenerate": False,
                "attachment_ids": [],
                "tools_enabled": False,
                "tool_read_only": True,
            },
        )
        assert resp.status_code == 200
        events = _sse_events(resp)
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert plugin_events, "generation_end trigger result must be surfaced as a plugin event"
        assert plugin_events[0]["name"] == "caps_rewrite"
        assert plugin_events[0]["invocation"] == "generation_end"
        assert plugin_events[0]["status"] == "done"
        assert plugin_events[0]["logs"]

        variants = []
        for _ in range(60):
            await asyncio.sleep(0.05)
            variants = await _assistant_variants(_db_path(tmp_test_dir), chat["id"])
            if len(variants) >= 2:
                break
        assert len(variants) == 2, f"expected original + rewritten variant, got {variants}"
        assert variants[0]["content"] == "Hello"
        assert variants[1]["content"] == "HELLO"


class TestMessageToolbarsPartial:
    async def test_returns_200_with_message_ids(self, client):
        char = await create_character(client, "Char", first_mes="Hello")
        chat = await create_chat(client, character_id=char["id"])
        msg = (await client.get(f"/api/chats/{chat['id']}")).json()["messages"][0]
        resp = await client.get(f"/partials/message-toolbars/{chat['id']}")
        assert resp.status_code == 200
        tree = parse_html(resp.text)
        assert tree.find(**{"data-ui": "message-toolbars"}) is not None
        assert tree.find(**{"data-message-id": msg["id"]}) is not None

    async def test_plugin_button_when_enabled_only_for_matching_role(self, client, tmp_test_dir):
        char = await create_character(client, "Char", first_mes="Hello")
        chat = await create_chat(client, character_id=char["id"])
        await _insert_message(_db_path(tmp_test_dir), chat["id"], "user", 1, "Hi")
        await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"caps_rewrite": True}},
        )
        resp = await client.get(f"/partials/message-toolbars/{chat['id']}")
        assert resp.status_code == 200
        tree = parse_html(resp.text)
        buttons = tree.find_all(**{"data-action": "actionRunPlugin"})
        assert len(buttons) == 1
        assert buttons[0].get("data-plugin-name") == "caps_rewrite"
        wrappers = [el for el in tree.walk() if el.get("data-message-id")]
        assert len(wrappers) == 2

    async def test_no_plugin_button_when_disabled(self, client):
        char = await create_character(client, "Char", first_mes="Hello")
        chat = await create_chat(client, character_id=char["id"])
        resp = await client.get(f"/partials/message-toolbars/{chat['id']}")
        assert resp.status_code == 200
        tree = parse_html(resp.text)
        assert tree.find_all(**{"data-action": "actionRunPlugin"}) == []

    async def test_plugin_button_absent_for_non_manual_trigger(self, client, tmp_path, monkeypatch):
        folder = tmp_path / "auto_only"
        folder.mkdir()
        (folder / "plugin.json").write_text(
            json.dumps(
                {
                    "name": "auto_only",
                    "command": ["true"],
                    "triggers": ["generation_end"],
                    "roles": ["assistant"],
                }
            )
        )
        monkeypatch.setattr(plugin_loader, "PLUGINS_DIR", tmp_path)
        monkeypatch.setattr(plugin_loader, "_cache", None)
        await client.post("/api/plugins/reload")

        char = await create_character(client, "Char", first_mes="Hello")
        chat = await create_chat(client, character_id=char["id"])
        await client.put(
            f"/api/chats/{chat['id']}/plugins",
            json={"states": {"auto_only": True}},
        )
        resp = await client.get(f"/partials/message-toolbars/{chat['id']}")
        assert resp.status_code == 200
        tree = parse_html(resp.text)
        assert tree.find_all(**{"data-action": "actionRunPlugin"}) == []
