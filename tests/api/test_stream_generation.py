"""Happy-path tests for the /api/stream generation endpoint.

Uses a fake provider (injected via ``focus.routers.stream.create_provider``)
to exercise the real generation loop end-to-end: SSE streaming, meta/reasoning
accumulation, tool iteration with real builtin tools, graceful stop,
non-stream mode, and the continue/prefill path.

The DB assertions use the same raw aiosqlite helpers as test_stream_abort.py.
"""

import asyncio
import base64
import copy
import json
import logging
import os
import sys
import time
import uuid
from datetime import UTC, datetime
from io import BytesIO

import aiosqlite
import pytest
from PIL import Image

from focus.plugins import ToolCall
from tests.helpers import create_character, create_chat, create_persona, create_preset


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _db_path(tmp_test_dir: str) -> str:
    return os.path.join(tmp_test_dir, "test.db")


async def _consume_sse_events(resp) -> list[dict]:
    """Consume an SSE response and return the list of parsed event payloads."""
    events: list[dict] = []
    for line in resp.text.splitlines():
        line = line.strip()
        if not line.startswith("data: "):
            continue
        payload = line[6:].strip()
        if not payload:
            continue
        try:
            events.append(json.loads(payload))
        except json.JSONDecodeError:
            pass
    return events


async def _fetchone(db_path: str, sql: str, *params):
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, params)
        return await cur.fetchone()


async def _fetchall(db_path: str, sql: str, *params):
    async with aiosqlite.connect(db_path) as db:
        db.row_factory = aiosqlite.Row
        cur = await db.execute(sql, params)
        return await cur.fetchall()


async def _assistant_variant(db_path: str, chat_id: str) -> dict | None:
    row = await _fetchone(
        db_path,
        "SELECT m.id as msg_id, mv.variant_index, mv.content, mv.variant_meta, mv.segments_json, mv.model_name, mv.created_at "
        "FROM messages m JOIN message_variants mv ON mv.message_id = m.id "
        "WHERE m.chat_id = ? AND m.role = 'assistant' AND m.position > 0 ORDER BY m.position LIMIT 1",
        chat_id,
    )
    return dict(row) if row else None


async def _insert_message(db_path, chat_id, role, position, content="") -> str:
    msg_id = str(uuid.uuid4())
    now = _now_iso()
    async with aiosqlite.connect(db_path) as db:
        await db.execute("PRAGMA foreign_keys=ON")
        await db.execute(
            "INSERT INTO messages (id, chat_id, role, position, active_index, created_at)"
            " VALUES (?, ?, ?, ?, 0, ?)",
            (msg_id, chat_id, role, position, now),
        )
        if content is not None:
            await db.execute(
                "INSERT INTO message_variants (id, message_id, variant_index, content, created_at)"
                " VALUES (?, ?, 0, ?, ?)",
                (str(uuid.uuid4()), msg_id, content, now),
            )
        await db.commit()
    return msg_id


async def _message_rows(db_path, chat_id):
    return await _fetchall(
        db_path,
        "SELECT m.role, m.position, m.id,"
        " (SELECT COUNT(*) FROM message_variants mv WHERE mv.message_id = m.id) AS vcount"
        " FROM messages m WHERE m.chat_id = ? ORDER BY m.position",
        chat_id,
    )


class FakeProvider:
    """Provider that replays a scripted list of event rounds.

    Each round is either a list of events to yield or an Exception to raise
    when that round is reached. The number of ``stream_complete`` calls is
    recorded so tests can assert the tool-iteration loop actually re-invoked
    the provider.
    """

    supports_prefill = True
    echoes_prefill = True
    supports_tools = True

    def __init__(
        self,
        rounds,
        *,
        echoes_prefill=True,
        supports_prefill=True,
        supports_tools=True,
    ):
        self.rounds = list(rounds)
        self.echoes_prefill = echoes_prefill
        self.supports_prefill = supports_prefill
        self.supports_tools = supports_tools
        self.calls = 0
        self.all_kwargs: list[dict] = []
        self.all_messages: list[list[dict]] = []
        self.modalities_lookups = 0

    async def stream_complete(self, messages, **kwargs):
        self.calls += 1
        self.all_kwargs.append(kwargs)
        self.all_messages.append(copy.deepcopy(messages))
        if self.calls > len(self.rounds):
            yield {"type": "done"}
            return
        events = self.rounds[self.calls - 1]
        if isinstance(events, BaseException):
            raise events
        for e in events:
            yield e

    async def supported_modalities(self, model):
        self.modalities_lookups += 1
        return None

    async def supported_parameters(self, model):
        return None


@pytest.fixture
def patch_provider(monkeypatch):
    """Redirect provider construction to a fake for the duration of a test."""

    def _patch(provider: FakeProvider):
        import focus.providers as providers_mod
        from focus.routers import stream as stream_module

        monkeypatch.setattr(providers_mod, "create_provider", lambda row: provider)
        monkeypatch.setattr(stream_module, "create_provider", lambda row: provider)

    return _patch


async def _setup(client):
    """Create character/persona/preset/chat + a provider row; return (chat, provider_id)."""
    char = await create_character(client, "Char")
    persona = await create_persona(client, "P")
    preset = await create_preset(client, "Pr")
    chat = await create_chat(client, char["id"], persona["id"], preset["id"])
    resp = await client.post(
        "/api/providers/",
        json={"name": "TestProvider", "type": "openai_compat", "model": "gpt-4"},
    )
    assert resp.status_code == 201
    return chat, resp.json()["id"]


async def _stream(client, chat_id, provider_id, **overrides):
    body = {
        "chat_id": chat_id,
        "provider_id": provider_id,
        "user_message": "Hello",
        "samplers": {"stream_enabled": True},
        "regenerate": False,
        "attachment_ids": [],
        "tools_enabled": False,
        "tool_read_only": True,
    }
    body.update(overrides)
    return await client.post("/api/stream", json=body)


class TestStreamingGeneration:
    async def test_tokens_and_usage_persisted(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello"},
                {"type": "token", "text": " world"},
                {"type": "usage", "usage": {
                    "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15,
                    "cached_tokens": 0, "reasoning_tokens": 0,
                }},
                {"type": "done"},
            ],
        ])
        patch_provider(fake)

        resp = await _stream(client, chat["id"], prov_id)
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")

        events = await _consume_sse_events(resp)
        assert events[0]["type"] == "start"
        assert events[0]["message_id"] is not None
        assert events[0]["user_message_id"] is not None
        tokens = [e["text"] for e in events if e.get("type") == "token"]
        assert tokens == ["Hello", " world"]
        done = [e for e in events if e.get("type") == "done"]
        assert done and done[0]["message_id"] == events[0]["message_id"]

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Hello world"
        assert asst["model_name"] == "gpt-4"
        assert asst["variant_meta"] is None
        segments = json.loads(asst["segments_json"])
        assert [s["type"] for s in segments] == ["text"]

        user = await _fetchone(
            _db_path(tmp_test_dir),
            "SELECT mv.content FROM messages m JOIN message_variants mv ON mv.message_id = m.id "
            "WHERE m.chat_id = ? AND m.role = 'user'",
            chat["id"],
        )
        assert user[0] == "Hello"

        usage = await _fetchone(
            _db_path(tmp_test_dir),
            "SELECT total_tokens, prompt_tokens, completion_tokens, provider_type, model_name, message_id "
            "FROM generation_usage WHERE chat_id = ?",
            chat["id"],
        )
        assert usage[0] == 15 and usage[1] == 10 and usage[2] == 5
        assert usage[3] == "openai_compat" and usage[4] == "gpt-4"
        assert usage[5] == events[0]["message_id"]

    async def test_midstream_checkpoint_saves_variant(self, client, tmp_test_dir, patch_provider):
        """Multi-token streams must produce a correct final save (no checkpoint corruption)."""
        chat, prov_id = await _setup(client)
        fake = FakeProvider([
            [{"type": "token", "text": f"w{i}"} for i in range(7)] + [{"type": "done"}],
        ])
        patch_provider(fake)

        resp = await _stream(client, chat["id"], prov_id)
        events = await _consume_sse_events(resp)
        assert len([e for e in events if e.get("type") == "token"]) == 7

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "".join(f"w{i}" for i in range(7))

    async def test_timed_midstream_checkpoint(self, client, tmp_test_dir, patch_provider, monkeypatch):
        """With the checkpoint interval at zero, partial text must hit the DB
        while the generation is still in flight (wall-clock driven)."""
        from focus.routers import stream as stream_module
        monkeypatch.setattr(stream_module, "_CHECKPOINT_INTERVAL_SECS", 0)

        chat, prov_id = await _setup(client)
        release = asyncio.Event()

        class GatedProvider(FakeProvider):
            async def stream_complete(self, messages, **kwargs):
                yield {"type": "token", "text": "partial-"}
                await release.wait()
                yield {"type": "done"}

        fake = GatedProvider([])
        patch_provider(fake)

        db_path = _db_path(tmp_test_dir)
        task = asyncio.create_task(_stream(client, chat["id"], prov_id))
        deadline = time.monotonic() + 5
        content = None
        while time.monotonic() < deadline:
            row = await _fetchone(
                db_path,
                "SELECT mv.content FROM messages m JOIN message_variants mv ON mv.message_id = m.id "
                "WHERE m.chat_id = ? AND m.role = 'assistant' AND m.position > 0",
                chat["id"],
            )
            if row:
                content = row[0]
                break
            await asyncio.sleep(0.01)
        assert content == "partial-", "timed checkpoint must persist partial text mid-stream"

        release.set()
        await asyncio.wait_for(task, 10)
        asst = await _assistant_variant(db_path, chat["id"])
        assert asst["content"] == "partial-"

    async def test_meta_reasoning_persisted(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([
            [
                {"type": "meta", "field": "reasoning", "value": "thinking "},
                {"type": "meta", "field": "reasoning", "value": "more"},
                {"type": "meta", "field": "reasoning_details", "value": [
                    {"id": "d1", "index": 0, "text": "detail-a", "format": "openai-responses-v1"},
                    {"id": "d2", "index": 1, "text": "detail-b", "format": "openai-responses-v1"},
                ]},
                {"type": "token", "text": "Answer"},
                {"type": "done"},
            ],
        ])
        patch_provider(fake)

        resp = await _stream(client, chat["id"], prov_id)
        events = await _consume_sse_events(resp)
        reasoning_events = [e["text"] for e in events if e.get("type") == "meta" and e.get("field") == "reasoning"]
        assert reasoning_events == ["thinking ", "more"]

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        meta = json.loads(asst["variant_meta"])
        assert meta["reasoning"] == "thinking more"
        assert [d["id"] for d in meta["reasoning_details"]] == ["d1", "d2"]

        segments = json.loads(asst["segments_json"])
        assert [s["type"] for s in segments] == ["reasoning", "text"]

    async def test_tool_loop_executes_builtin_tool(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        target = os.path.join(tmp_test_dir, "notes.txt")
        with open(target, "w") as f:
            f.write("line1\nline2\nline3\n")

        await client.put(
            f"/api/chats/{chat['id']}/plugins", json={"states": {"read_file": True}}
        )

        fake = FakeProvider([
            [
                {"type": "token", "text": "Checking "},
                {"type": "tool_calls", "calls": [
                    ToolCall(id="call_1", name="read_file", arguments={"path": target, "lines": 2}),
                ]},
            ],
            [{"type": "token", "text": "done"}, {"type": "usage", "usage": {
                "prompt_tokens": 20, "completion_tokens": 3, "total_tokens": 23,
            }}, {"type": "done"}],
        ])
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="read the file", tools_enabled=True, tool_read_only=True,
        )
        assert resp.status_code == 200
        events = await _consume_sse_events(resp)

        assert fake.calls == 2, "provider must be re-invoked after the tool round"
        assert "tools" in fake.all_kwargs[0]
        assert fake.all_kwargs[0]["tool_choice"] == "auto"

        calls = [e for e in events if e.get("type") == "tool_calls"]
        assert len(calls) == 1
        assert calls[0]["calls"][0]["id"] == "call_1"
        assert calls[0]["calls"][0]["name"] == "read_file"

        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["call_id"] == "call_1"
        assert results[0]["name"] == "read_file"
        assert results[0]["is_error"] is False
        assert "line1" in results[0]["result"]

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Checking done"
        segments = json.loads(asst["segments_json"])
        types = [s["type"] for s in segments]
        assert types == ["text", "tool_boundary", "text"]
        boundary = segments[1]
        assert boundary["tool_calls"][0]["id"] == "call_1"

        tc_row = await _fetchone(
            _db_path(tmp_test_dir),
            "SELECT tool_name, arguments, result, is_error FROM tool_calls WHERE chat_id = ?",
            chat["id"],
        )
        assert tc_row[0] == "read_file"
        assert json.loads(tc_row[1]) == {"path": target, "lines": 2}
        assert tc_row[3] == 0

        history_resp = await client.get(f"/api/chats/{chat['id']}")
        assert history_resp.status_code == 200
        msgs = history_resp.json()["messages"]
        assert any(m["role"] == "assistant" for m in msgs)

    async def test_next_turn_replays_the_prompt_the_provider_saw(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        target = os.path.join(tmp_test_dir, "notes.txt")
        with open(target, "w") as f:
            f.write("line1\n")
        await client.put(f"/api/chats/{chat['id']}/plugins", json={"states": {"read_file": True}})

        fake = FakeProvider([
            [
                {"type": "token", "text": "Checking "},
                {"type": "tool_calls", "calls": [
                    ToolCall(id="call_1", name="read_file", arguments={"path": target, "lines": 1}),
                ]},
            ],
            [{"type": "token", "text": "done"}, {"type": "done"}],
            [{"type": "token", "text": "second"}, {"type": "done"}],
        ])
        patch_provider(fake)

        for message in ("read the file", "and again"):
            resp = await _stream(
                client, chat["id"], prov_id,
                user_message=message, tools_enabled=True, tool_read_only=True,
            )
            assert resp.status_code == 200
            await _consume_sse_events(resp)

        live = fake.all_messages[1]
        replayed = fake.all_messages[2]
        assert replayed[:len(live)] == live, (
            "a replayed history must reproduce the last live request verbatim, "
            "or every prefix cache in front of it is thrown away"
        )

    async def test_unknown_tool_returns_error_result(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [
                ToolCall(id="c1", name="no_such_tool", arguments={}),
            ]}],
            [{"type": "token", "text": "recovered"}, {"type": "done"}],
        ])
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["is_error"] is True
        assert fake.calls == 2

    async def test_read_only_blocks_writes_tool(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        await client.put(
            f"/api/chats/{chat['id']}/plugins", json={"states": {"execute_shell": True}}
        )
        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [
                ToolCall(id="c1", name="execute_shell", arguments={"command": "echo hi"}),
            ]}],
            [{"type": "done"}],
        ])
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            tools_enabled=True, tool_read_only=True,
        )
        events = await _consume_sse_events(resp)
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["is_error"] is True
        assert results[0]["result"]

    async def test_tool_iteration_cap_still_finalizes(self, client, tmp_test_dir, patch_provider):
        """Hitting the per-chat tool iteration cap must emit done and persist segments.

        Regression: the loop used to fall off the end without a done event, so
        _finalize_gen never ran and the last checkpoint's NULL segments_json
        wiped every tool-call boundary from the re-rendered message.
        """
        chat, prov_id = await _setup(client)
        patch = await client.patch(f"/api/chats/{chat['id']}", json={"max_tool_iterations": 3})
        assert patch.status_code == 200

        rounds = [
            [
                {"type": "token", "text": f"step{i} "},
                {"type": "tool_calls", "calls": [
                    ToolCall(id=f"c{i}", name="no_such_tool", arguments={}),
                ]},
            ]
            for i in range(3)
        ]
        fake = FakeProvider(rounds)
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        assert events[-1]["type"] == "done", "iteration cap must still signal completion"
        assert fake.calls == 3

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "".join(f"step{i} " for i in range(3))
        segments = json.loads(asst["segments_json"])
        boundaries = [s for s in segments if s["type"] == "tool_boundary"]
        assert len(boundaries) == 3
        assert [b["tool_calls"][0]["id"] for b in boundaries] == [f"c{i}" for i in range(3)]

        tool_rows = await _fetchall(
            _db_path(tmp_test_dir),
            "SELECT COUNT(*) FROM tool_calls WHERE chat_id = ?",
            chat["id"],
        )
        assert tool_rows[0][0] == 3

        stored = await _fetchone(
            _db_path(tmp_test_dir),
            "SELECT max_tool_iterations FROM chats WHERE id = ?",
            chat["id"],
        )
        assert stored[0] == 3

    async def test_max_tool_iterations_clamped(self, client, tmp_test_dir):
        chat, _ = await _setup(client)
        db_path = _db_path(tmp_test_dir)

        stored = await _fetchone(
            db_path, "SELECT max_tool_iterations FROM chats WHERE id = ?", chat["id"]
        )
        assert stored[0] == 25, "default cap is 25"

        for sent, expected in ((0, 0), (-5, 0), (9999, 100)):
            await client.patch(f"/api/chats/{chat['id']}", json={"max_tool_iterations": sent})
            stored = await _fetchone(
                db_path, "SELECT max_tool_iterations FROM chats WHERE id = ?", chat["id"]
            )
            assert stored[0] == expected, f"{sent} must clamp to {expected}"

    async def test_zero_tool_iterations_means_unlimited(self, client, tmp_test_dir, patch_provider):
        """0 disables the cap; the loop ends only when the model stops calling tools."""
        chat, prov_id = await _setup(client)
        await client.patch(f"/api/chats/{chat['id']}", json={"max_tool_iterations": 0})

        rounds = [
            [
                {"type": "token", "text": f"step{i} "},
                {"type": "tool_calls", "calls": [
                    ToolCall(id=f"c{i}", name="no_such_tool", arguments={}),
                ]},
            ]
            for i in range(5)
        ]
        rounds.append([{"type": "token", "text": "final"}, {"type": "done"}])
        fake = FakeProvider(rounds)
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        assert events[-1]["type"] == "done"
        assert fake.calls == 6

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        segments = json.loads(asst["segments_json"])
        boundaries = [s for s in segments if s["type"] == "tool_boundary"]
        assert len(boundaries) == 5

    async def test_stop_generation_mid_stream(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        started = asyncio.Event()
        release = asyncio.Event()

        class GatedProvider(FakeProvider):
            async def stream_complete(self, messages, **kwargs):
                yield {"type": "token", "text": "first"}
                started.set()
                await release.wait()
                yield {"type": "token", "text": "second"}
                yield {"type": "done"}

        fake = GatedProvider([])
        patch_provider(fake)

        task = asyncio.create_task(_stream(client, chat["id"], prov_id))
        await asyncio.wait_for(started.wait(), 10)

        db_path = _db_path(tmp_test_dir)
        deadline = time.monotonic() + 5
        asst_id = None
        while time.monotonic() < deadline:
            row = await _fetchone(
                db_path,
                "SELECT id FROM messages WHERE chat_id = ? AND role = 'assistant' AND position > 0",
                chat["id"],
            )
            if row:
                asst_id = row[0]
                break
            await asyncio.sleep(0.01)
        assert asst_id, "assistant slot must exist while generation is in flight"

        stop_resp = await client.post(f"/api/stop-generation/{asst_id}")
        assert stop_resp.status_code == 200
        assert stop_resp.json() == {"ok": True}

        release.set()
        resp = await asyncio.wait_for(task, 10)
        events = await _consume_sse_events(resp)
        assert events[0]["type"] == "start"
        tokens = [e["text"] for e in events if e.get("type") == "token"]
        assert tokens == ["first"], "tokens after the stop request must be dropped"
        assert events[-1]["type"] == "done"

        asst = await _assistant_variant(db_path, chat["id"])
        assert asst["content"] == "first"

    async def test_stop_interrupts_provider_await_and_closes_stream(
        self, client, tmp_test_dir, patch_provider,
    ):
        chat, prov_id = await _setup(client)
        started = asyncio.Event()
        closed = asyncio.Event()

        class BlockingProvider(FakeProvider):
            async def stream_complete(self, messages, **kwargs):
                try:
                    yield {"type": "token", "text": "first"}
                    started.set()
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        patch_provider(BlockingProvider([]))
        task = asyncio.create_task(_stream(client, chat["id"], prov_id))
        await asyncio.wait_for(started.wait(), 10)

        db_path = _db_path(tmp_test_dir)
        deadline = time.monotonic() + 5
        asst_id = None
        while time.monotonic() < deadline:
            row = await _fetchone(
                db_path,
                "SELECT id FROM messages WHERE chat_id = ? AND role = 'assistant' AND position > 0",
                chat["id"],
            )
            if row:
                asst_id = row[0]
                break
            await asyncio.sleep(0.01)
        assert asst_id, "assistant slot must exist while generation is in flight"

        stop_resp = await client.post(f"/api/stop-generation/{asst_id}")
        assert stop_resp.status_code == 200

        resp = await asyncio.wait_for(task, 5)
        events = await _consume_sse_events(resp)
        tokens = [e["text"] for e in events if e.get("type") == "token"]
        assert tokens == ["first"]
        assert events[-1]["type"] == "done"
        assert closed.is_set(), "stopping must close the provider stream"

    async def test_stop_generation_unknown_message_404(self, client):
        resp = await client.post("/api/stop-generation/does-not-exist")
        assert resp.status_code == 404

    async def test_non_stream_generation(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([
            [
                {"type": "token", "text": "Json"},
                {"type": "token", "text": " mode"},
                {"type": "usage", "usage": {
                    "prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5,
                }},
                {"type": "done"},
            ],
        ])
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            samplers={"stream_enabled": False},
        )
        assert resp.status_code == 200
        assert resp.headers["content-type"].startswith("text/event-stream")
        events = await _consume_sse_events(resp)
        assert events[0]["type"] == "start"
        # Buffered mode never emits per-delta tokens; the finished text is
        # replayed as a single token just before done.
        tokens = [e["text"] for e in events if e.get("type") == "token"]
        assert tokens == ["Json mode"]
        assert events[-1]["type"] == "done"

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Json mode"

    async def test_continue_prefill_events(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        db_path = _db_path(tmp_test_dir)
        now = _now_iso()
        original = "2020-01-01T00:00:00+00:00"

        async with aiosqlite.connect(db_path) as db:
            await db.execute(
                "INSERT INTO messages (id, chat_id, role, position, active_index, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), chat["id"], "user", 0, 0, now),
            )
            asst_id = str(uuid.uuid4())
            await db.execute(
                "INSERT INTO messages (id, chat_id, role, position, active_index, created_at) VALUES (?, ?, ?, ?, ?, ?)",
                (asst_id, chat["id"], "assistant", 1, 0, now),
            )
            await db.execute(
                "INSERT INTO message_variants (id, message_id, variant_index, content, created_at) VALUES (?, ?, ?, ?, ?)",
                (str(uuid.uuid4()), asst_id, 0, "Old text", original),
            )
            await db.commit()

        fake = FakeProvider(
            [[{"type": "token", "text": " rest"}, {"type": "done"}]],
            echoes_prefill=False,
        )
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="",
            regenerate=True,
            continue_text="cont",
            continue_reasoning="pre-reason",
        )
        events = await _consume_sse_events(resp)
        reasoning_events = [e["text"] for e in events if e.get("type") == "meta" and e.get("field") == "reasoning"]
        assert reasoning_events == ["pre-reason"]
        tokens = [e["text"] for e in events if e.get("type") == "token"]
        assert tokens == ["cont", " rest"]

        asst = await _assistant_variant(db_path, chat["id"])
        assert asst["content"] == "cont rest", "continue must update the active variant in place"
        assert json.loads(asst["variant_meta"])["reasoning"] == "pre-reason"
        assert asst["created_at"] == original, "in-place update must preserve the variant's creation time"

    async def test_provider_not_found_404(self, client, patch_provider):
        chat, _ = await _setup(client)
        patch_provider(FakeProvider([[{"type": "done"}]]))
        resp = await _stream(client, chat["id"], "missing-provider")
        assert resp.status_code == 404

    async def test_stream_failure_emits_error_event(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([RuntimeError("boom")])
        patch_provider(fake)

        resp = await _stream(client, chat["id"], prov_id)
        events = await _consume_sse_events(resp)
        assert any(e.get("error") for e in events)
        assert await _assistant_variant(_db_path(tmp_test_dir), chat["id"]) is None, (
            "failed empty generation must roll back the assistant slot"
        )


class TestTurnDecision:
    """The server owns whether a request is a new turn or a regenerate."""

    async def test_regenerate_with_user_message_becomes_new_turn(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        patch_provider(FakeProvider([[{"type": "token", "text": "one"}, {"type": "done"}]]))
        await _stream(client, chat["id"], prov_id, user_message="First")
        db_path = _db_path(tmp_test_dir)

        patch_provider(FakeProvider([[{"type": "token", "text": "two"}, {"type": "done"}]]))
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="Second", regenerate=True,
        )
        assert resp.status_code == 200
        await _consume_sse_events(resp)

        rows = await _message_rows(db_path, chat["id"])
        assert [r["role"] for r in rows] == ["user", "assistant", "user", "assistant"]
        assert [r["position"] for r in rows] == [0, 1, 2, 3]
        assert all(r["vcount"] == 1 for r in rows), (
            "a user message must never be turned into a variant of the previous turn"
        )

    async def test_empty_send_replies_to_pending_user_turn(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        db_path = _db_path(tmp_test_dir)
        await _insert_message(db_path, chat["id"], "assistant", 0, "Greeting")
        await _insert_message(db_path, chat["id"], "user", 1, "Pending")

        patch_provider(FakeProvider([[{"type": "token", "text": "reply"}, {"type": "done"}]]))
        resp = await _stream(client, chat["id"], prov_id, user_message="", regenerate=False)
        assert resp.status_code == 200
        await _consume_sse_events(resp)

        rows = await _message_rows(db_path, chat["id"])
        assert [r["role"] for r in rows] == ["assistant", "user", "assistant"]
        assert rows[-1]["position"] == 2
        assert rows[0]["vcount"] == 1, "the greeting must not receive a variant"

    async def test_regenerate_with_pending_user_turn_becomes_reply(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        db_path = _db_path(tmp_test_dir)
        await _insert_message(db_path, chat["id"], "assistant", 0, "Greeting")
        await _insert_message(db_path, chat["id"], "user", 1, "Pending")

        patch_provider(FakeProvider([[{"type": "token", "text": "reply"}, {"type": "done"}]]))
        resp = await _stream(client, chat["id"], prov_id, user_message="", regenerate=True)
        assert resp.status_code == 200
        await _consume_sse_events(resp)

        rows = await _message_rows(db_path, chat["id"])
        assert [r["role"] for r in rows] == ["assistant", "user", "assistant"]
        assert rows[0]["vcount"] == 1, "the greeting must not receive a variant"

    async def test_empty_send_with_assistant_last_is_rejected(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        db_path = _db_path(tmp_test_dir)
        await _insert_message(db_path, chat["id"], "assistant", 0, "Greeting")
        await _insert_message(db_path, chat["id"], "user", 1, "Hi")
        await _insert_message(db_path, chat["id"], "assistant", 2, "Hello")

        patch_provider(FakeProvider([[{"type": "token", "text": "nope"}, {"type": "done"}]]))
        resp = await _stream(client, chat["id"], prov_id, user_message="", regenerate=False)
        assert resp.status_code == 400


class TestItemize:
    async def test_itemize_text(self, client):
        chat, _ = await _setup(client)
        resp = await client.post(
            "/api/itemize",
            json={"chat_id": chat["id"], "user_message": "Hello world", "attachment_ids": []},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total_tokens"] > 0
        user = next(m for m in data["messages"] if m["role"] == "user")
        assert user["parts"][0]["type"] == "text"

    async def test_itemize_image_attachment(self, client):
        chat, _ = await _setup(client)
        buf = BytesIO()
        Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(buf, format="PNG")
        upload = await client.post(
            f"/api/chats/{chat['id']}/attachments",
            files=[("files", ("pixel.png", buf.getvalue(), "image/png"))],
        )
        assert upload.status_code == 201
        att = upload.json()["attachments"][0]

        resp = await client.post(
            "/api/itemize",
            json={"chat_id": chat["id"], "user_message": "what is this", "attachment_ids": [att["id"]]},
        )
        assert resp.status_code == 200
        data = resp.json()
        user = next(m for m in data["messages"] if m["role"] == "user")
        parts = user["parts"]
        assert [p["type"] for p in parts] == ["text", "text", "image"]
        assert parts[-1]["tokens"] > 0


class TestModelFactsAreNotReadPerRequest:
    async def test_text_only_generation_never_asks_for_modalities(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([[{"type": "token", "text": "hi"}, {"type": "done"}]])
        patch_provider(fake)

        resp = await _stream(client, chat["id"], prov_id, user_message="just text")
        assert resp.status_code == 200
        await _consume_sse_events(resp)

        assert fake.modalities_lookups == 0

    async def test_generation_with_an_image_asks_for_modalities(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        buf = BytesIO()
        Image.new("RGBA", (16, 16), (10, 20, 30, 255)).save(buf, format="PNG")
        upload = await client.post(
            f"/api/chats/{chat['id']}/attachments",
            files=[("files", ("pixel.png", buf.getvalue(), "image/png"))],
        )
        attachment_id = upload.json()["attachments"][0]["id"]
        fake = FakeProvider([[{"type": "token", "text": "hi"}, {"type": "done"}]])
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="what is this", attachment_ids=[attachment_id],
        )
        assert resp.status_code == 200
        await _consume_sse_events(resp)

        assert fake.modalities_lookups == 1


class RetryableError(Exception):
    """Provider error carrying an HTTP status for retry classification."""

    def __init__(self, status):
        super().__init__(f"HTTP {status}")
        self.status_code = status


async def _set_retry(client, prov_id, **retry):
    resp = await client.patch(f"/api/providers/{prov_id}", json={"config": {"retry": retry}})
    assert resp.status_code == 200


class TestAutoRetry:
    async def test_retries_before_first_token_then_succeeds(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=0, max_delay=0, on_rate_limit=True)
        fake = FakeProvider([
            RetryableError(429),
            [{"type": "token", "text": "Hi"}, {"type": "done"}],
        ])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        retries = [e for e in events if e.get("type") == "retry"]
        assert len(retries) == 1
        assert retries[0]["attempt"] == 1 and retries[0]["max"] == 5
        assert retries[0]["kind"] == "rate_limit"
        assert retries[0]["status"] == 429
        assert retries[0]["reason"] == "HTTP 429"
        assert [e["text"] for e in events if e.get("type") == "token"] == ["Hi"]
        assert fake.calls == 2

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Hi"

    async def test_disabled_retry_surfaces_error_immediately(self, client, patch_provider):
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, enabled=False)
        fake = FakeProvider([RetryableError(429)])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        assert [e.get("type") for e in events if e.get("type") == "retry"] == []
        assert any(e.get("type") == "error" for e in events)
        assert fake.calls == 1

    async def test_max_retries_exhausted(self, client, patch_provider):
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=0, max_delay=0, max_retries=3)
        fake = FakeProvider([
            RetryableError(503), RetryableError(503),
            RetryableError(503), RetryableError(503),
        ])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        assert len([e for e in events if e.get("type") == "retry"]) == 3
        assert any(e.get("type") == "error" for e in events)
        assert fake.calls == 4

    async def test_no_retry_after_token_emitted(self, client, patch_provider):
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=0, max_delay=0, on_rate_limit=True)

        class FailAfterTokenProvider:
            supports_prefill = True
            echoes_prefill = True
            supports_tools = True

            def __init__(self):
                self.calls = 0

            async def supported_modalities(self, model):
                return None

            async def stream_complete(self, messages, **kwargs):
                self.calls += 1
                yield {"type": "token", "text": "partial"}
                raise RetryableError(429)

        fake = FailAfterTokenProvider()
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        assert [e for e in events if e.get("type") == "retry"] == []
        assert any(e.get("type") == "error" for e in events)
        assert fake.calls == 1

    async def test_non_retryable_status_not_retried(self, client, patch_provider):
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=0, max_delay=0)
        fake = FakeProvider([RetryableError(401)])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        assert [e for e in events if e.get("type") == "retry"] == []
        assert any(e.get("type") == "error" for e in events)
        assert fake.calls == 1

    async def test_error_prefers_provider_message(self, client, patch_provider):
        """The final error surfaces the SDK's clean ``.message``, not its raw
        ``str()`` (which for Google appends the whole JSON body)."""
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, enabled=False)

        class MessageError(Exception):
            message = "This model is busy, try again."

            def __init__(self):
                super().__init__("503 UNAVAILABLE. {'error': {'code': 503}}")
                self.status_code = 503

        fake = FakeProvider([MessageError()])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        errors = [e for e in events if e.get("type") == "error"]
        assert errors and errors[0]["error"] == "This model is busy, try again."

    async def test_extra_status_code_extends_retry_set(self, client, patch_provider):
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=0, max_delay=0, extra_statuses=[418])
        fake = FakeProvider([
            RetryableError(418),
            [{"type": "token", "text": "ok"}, {"type": "done"}],
        ])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        assert len([e for e in events if e.get("type") == "retry"]) == 1
        assert [e["text"] for e in events if e.get("type") == "token"] == ["ok"]
        assert fake.calls == 2

    async def test_empty_response_is_an_error(self, client, tmp_test_dir, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([[{"type": "done"}]])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        errors = [e for e in events if e.get("type") == "error"]
        assert errors and "empty" in errors[0]["error"].lower()

        # The eagerly-inserted assistant row must be rolled back, not left blank.
        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst is None
        assert fake.calls == 1

    async def test_empty_response_reports_safety_finish_reason(self, client, patch_provider):
        chat, prov_id = await _setup(client)
        fake = FakeProvider([[{"type": "done", "finish_reason": "SAFETY"}]])
        patch_provider(fake)

        events = await _consume_sse_events(await _stream(client, chat["id"], prov_id))
        errors = [e for e in events if e.get("type") == "error"]
        assert errors
        assert "safety" in errors[0]["error"].lower()
        assert "SAFETY" in errors[0]["error"]

    async def test_new_generation_supersedes_retrying_one(
        self, client, tmp_test_dir, patch_provider
    ):
        """A newer generation in the same chat must stop an older one that is
        sleeping in a retry backoff, instead of letting it keep retrying on a
        stale provider (e.g. after the user swapped the API key)."""
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=10, max_delay=10, on_rate_limit=True)

        class FirstFailsThenSucceeds:
            supports_prefill = True
            echoes_prefill = True
            supports_tools = True

            def __init__(self):
                self.calls = 0
                self.first_call = asyncio.Event()

            async def supported_modalities(self, model):
                return None

            async def stream_complete(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    self.first_call.set()
                    raise RetryableError(429)
                yield {"type": "token", "text": "second"}
                yield {"type": "done"}

        fake = FirstFailsThenSucceeds()
        patch_provider(fake)

        task1 = asyncio.create_task(_stream(client, chat["id"], prov_id, user_message="One"))
        await asyncio.wait_for(fake.first_call.wait(), 5)
        await asyncio.sleep(0.05)  # settle into the 10s retry backoff

        events2 = await _consume_sse_events(
            await _stream(client, chat["id"], prov_id, user_message="Two")
        )
        assert [e["text"] for e in events2 if e.get("type") == "token"] == ["second"]

        events1 = await _consume_sse_events(await asyncio.wait_for(task1, 10))
        assert [e for e in events1 if e.get("type") in ("done", "error")] == []
        # The superseded run must not have reached the provider again.
        assert fake.calls == 2

        # Only the winning generation's variant exists; the stale run neither
        # saved its (empty) output nor stranded an assistant slot.
        variants = await _fetchall(
            _db_path(tmp_test_dir),
            "SELECT mv.content FROM messages m JOIN message_variants mv ON mv.message_id = m.id"
            " WHERE m.chat_id = ? AND m.role = 'assistant' AND m.position > 0",
            chat["id"],
        )
        assert [v["content"] for v in variants] == ["second"]

    async def test_provider_update_stops_retrying_generation(self, client, patch_provider):
        """Editing a provider's request config (e.g. swapping the API key) must
        stop generations bound to it instead of letting them retry the old key."""
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=10, max_delay=10, on_rate_limit=True)

        class FirstFails:
            supports_prefill = True
            echoes_prefill = True
            supports_tools = True

            def __init__(self):
                self.calls = 0
                self.first_call = asyncio.Event()

            async def supported_modalities(self, model):
                return None

            async def stream_complete(self, messages, **kwargs):
                self.calls += 1
                if self.calls == 1:
                    self.first_call.set()
                    raise RetryableError(429)
                yield {"type": "token", "text": "should not happen"}
                yield {"type": "done"}

        fake = FirstFails()
        patch_provider(fake)

        task = asyncio.create_task(_stream(client, chat["id"], prov_id))
        await asyncio.wait_for(fake.first_call.wait(), 5)
        await asyncio.sleep(0.05)  # settle into the retry backoff

        resp = await client.patch(f"/api/providers/{prov_id}", json={"model": "gpt-4o"})
        assert resp.status_code == 200

        events = await _consume_sse_events(await asyncio.wait_for(task, 10))
        assert fake.calls == 1, "the changed provider must not be retried again"
        assert events[-1]["type"] == "done"

    async def test_buffered_mode_emits_retry_events(self, client, tmp_test_dir, patch_provider):
        """Non-stream (buffered) mode still surfaces retry events, while only
        replaying the finished text once so nothing partial is ever rendered."""
        chat, prov_id = await _setup(client)
        await _set_retry(client, prov_id, base_delay=0, max_delay=0, on_rate_limit=True)
        fake = FakeProvider([
            RetryableError(429),
            [{"type": "token", "text": "Recovered"}, {"type": "done"}],
        ])
        patch_provider(fake)

        resp = await _stream(client, chat["id"], prov_id, samplers={"stream_enabled": False})
        events = await _consume_sse_events(resp)
        assert len([e for e in events if e.get("type") == "retry"]) == 1
        assert [e["text"] for e in events if e.get("type") == "token"] == ["Recovered"]
        assert events[-1]["type"] == "done"
        assert fake.calls == 2

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Recovered"


@pytest.fixture
def plugin_factory(tmp_path, monkeypatch):
    import focus.plugins.loader as plugin_loader

    root = tmp_path / "plugins"
    root.mkdir()
    monkeypatch.setattr(plugin_loader, "PLUGINS_DIR", root)
    monkeypatch.setattr(plugin_loader, "_cache", None)

    def make(name, manifest, script):
        folder = root / name
        folder.mkdir(parents=True, exist_ok=True)
        full = {"name": name, "command": [sys.executable, "run.py"], **manifest}
        (folder / "plugin.json").write_text(json.dumps(full))
        (folder / "run.py").write_text(script)
        plugin_loader.reload_plugins()
        return folder

    yield make
    plugin_loader._cache = None


async def _enable(client, chat_id, name):
    resp = await client.put(
        f"/api/chats/{chat_id}/plugins", json={"states": {name: True}}
    )
    assert resp.status_code == 200


async def _variants_for(db_path, message_id):
    rows = await _fetchall(
        db_path,
        "SELECT id, variant_index, content, segments_json, variant_meta FROM message_variants"
        " WHERE message_id = ? ORDER BY variant_index",
        message_id,
    )
    return [dict(r) for r in rows]


async def _active_index(db_path, message_id):
    row = await _fetchone(db_path, "SELECT active_index FROM messages WHERE id = ?", message_id)
    return row["active_index"]


def _png_b64(color=(255, 0, 0)):
    buf = BytesIO()
    Image.new("RGB", (4, 4), color).save(buf, format="PNG")
    return base64.b64encode(buf.getvalue()).decode()


class TestPluginToolsIntegration:
    async def test_llm_tool_receives_envelope(self, client, tmp_test_dir, patch_provider, plugin_factory, tmp_path):
        chat, prov_id = await _setup(client)
        capture = tmp_path / "capture.json"
        script = f"""
import json, sys
req = json.load(sys.stdin)
open({json.dumps(str(capture))}, "w").write(json.dumps(req))
print(json.dumps({{"status": "done", "output": "probe-ok:" + req["args"]["value"]}}))
"""
        plugin_factory(
            "probe",
            {
                "needs": ["target", "chat", "transcript"],
                "config": [
                    {"name": "greeting", "type": "string", "default": "default"},
                    {"name": "n", "type": "integer", "default": 1},
                ],
                "tool": {
                    "description": "probe tool",
                    "args": [
                        {"name": "value", "type": "string"},
                        {"name": "items", "type": "array", "required": False},
                    ],
                },
            },
            script,
        )
        await client.put("/api/plugins/probe/config", json={"greeting": "stored"})
        await _enable(client, chat["id"], "probe")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Checking "},
                {"type": "tool_calls", "calls": [
                    ToolCall(
                        id="c1", name="probe",
                        arguments={"value": "abc", "items": ["x", "y"]},
                    ),
                ]},
            ],
            [{"type": "token", "text": "done"}, {"type": "done"}],
        ])
        patch_provider(fake)

        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="read the file", tools_enabled=True, tool_read_only=False,
        )
        assert resp.status_code == 200
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]

        env = json.loads(capture.read_text())
        assert env["plugin"] == "probe"
        assert env["invocation"] == "llm"
        assert env["args"] == {"value": "abc", "items": ["x", "y"]}
        assert env["config"] == {"greeting": "stored", "n": 1}
        assert env["chat"]["id"] == chat["id"]
        assert env["chat"]["character"] == "Char"
        assert env["chat"]["persona"] == "P"
        assert env["chat"]["preset"] == "Pr"
        target = env["target"]
        assert target["message_id"] == done["message_id"]
        assert target["role"] == "assistant"
        assert target["content"] == "Checking "
        text_segments = [s for s in target["segments"] if s["type"] == "text"]
        assert any(s["content"] == "Checking" for s in text_segments)
        boundaries = [s for s in target["segments"] if s["type"] == "tool_boundary"]
        assert boundaries and boundaries[0]["tool_calls"][0]["id"] == "c1"

        expected_transcript = [
            {"role": m.get("role"), "content": m.get("content")}
            for m in fake.all_messages[0]
        ]
        assert env["transcript"] == expected_transcript
        assert any("read the file" in (t["content"] or "") for t in env["transcript"]), env["transcript"]

        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["result"] == "probe-ok:abc"
        assert results[0]["is_error"] is False

    async def test_large_output_truncated_only_for_llm_copy(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
sys.stdin.read()
print(json.dumps({
    "status": "done",
    "output": "x" * 40000,
    "action": {"type": "create_swipe", "content": "y" * 40000},
    "logs": [{"level": "info", "message": "big output"}],
}))
"""
        plugin_factory(
            "big",
            {"tool": {"description": "big tool", "args": []}},
            script,
        )
        await _enable(client, chat["id"], "big")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Start"},
                {"type": "tool_calls", "calls": [ToolCall(id="c1", name="big", arguments={})]},
            ],
            [{"type": "token", "text": "End"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["is_error"] is False
        assert results[0]["result"].startswith("x" * 100)
        assert 32000 <= len(results[0]["result"]) < 40000

        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2
        assert variants[0]["content"] == "StartEnd"
        assert len(variants[1]["content"]) == 40000
        assert variants[1]["content"] == "y" * 40000
        assert await _active_index(db_path, done["message_id"]) == 1

        row = await _fetchone(
            db_path,
            "SELECT result FROM tool_calls WHERE chat_id = ?",
            chat["id"],
        )
        assert 32000 <= len(row["result"]) < 40000

        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert len(plugin_events) == 1
        assert len(plugin_events[0]["output"]) == 40000

    async def test_patch_action_rewrites_in_new_swipe(self, client, tmp_test_dir, patch_provider, plugin_factory):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
req = json.load(sys.stdin)
a = req["args"]
action = {"type": "patch", "patches": [{"old": a["old"], "new": a["new"]}]}
if a.get("activate") is not None:
    action["activate"] = a["activate"]
print(json.dumps({"status": "done", "output": "patched", "action": action}))
"""
        plugin_factory(
            "patcher",
            {"tool": {"description": "patch", "args": [
                {"name": "old", "type": "string"},
                {"name": "new", "type": "string"},
                {"name": "activate", "type": "boolean", "required": False},
            ]}},
            script,
        )
        await _enable(client, chat["id"], "patcher")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello world, this is a test."},
                {"type": "tool_calls", "calls": [
                    ToolCall(id="c1", name="patcher", arguments={"old": "world", "new": "there"}),
                ]},
            ],
            [{"type": "token", "text": " Done."}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2, "exactly one new swipe"
        assert variants[0]["content"] == "Hello world, this is a test. Done."
        assert "world" in variants[0]["content"]
        assert "there" in variants[1]["content"]
        assert "world" not in variants[1]["content"]
        patched_text = "".join(
            seg["content"]
            for seg in json.loads(variants[1]["segments_json"])
            if seg["type"] == "text"
        )
        assert patched_text == "Hello there, this is a test.Done."
        assert await _active_index(db_path, done["message_id"]) == 1

    async def test_multiple_patches_stack_into_one_swipe(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
req = json.load(sys.stdin)
a = req["args"]
action = {"type": "patch", "patches": [{"old": a["old"], "new": a["new"]}]}
if a.get("activate") is not None:
    action["activate"] = a["activate"]
print(json.dumps({"status": "done", "output": "patched", "action": action}))
"""
        plugin_factory(
            "patcher",
            {"tool": {"description": "patch", "args": [
                {"name": "old", "type": "string"},
                {"name": "new", "type": "string"},
                {"name": "activate", "type": "boolean", "required": False},
            ]}},
            script,
        )
        await _enable(client, chat["id"], "patcher")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello world"},
                {"type": "tool_calls", "calls": [
                    ToolCall(id="c1", name="patcher", arguments={"old": "Hello", "new": "Hi"}),
                    ToolCall(id="c2", name="patcher", arguments={"old": "world", "new": "there"}),
                ]},
            ],
            [{"type": "token", "text": "!"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2
        patched_text = "".join(
            seg["content"]
            for seg in json.loads(variants[1]["segments_json"])
            if seg["type"] == "text"
        )
        assert patched_text == "Hi there!"
        assert await _active_index(db_path, done["message_id"]) == 1

    async def test_invalid_patch_returns_error_and_model_can_retry(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
req = json.load(sys.stdin)
a = req["args"]
action = {"type": "patch", "patches": [{"old": a["old"], "new": a["new"]}]}
if a.get("activate") is not None:
    action["activate"] = a["activate"]
print(json.dumps({"status": "done", "output": "patched", "action": action}))
"""
        plugin_factory(
            "patcher",
            {"tool": {"description": "patch", "args": [
                {"name": "old", "type": "string"},
                {"name": "new", "type": "string"},
                {"name": "activate", "type": "boolean", "required": False},
            ]}},
            script,
        )
        await _enable(client, chat["id"], "patcher")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello"},
                {"type": "tool_calls", "calls": [
                    ToolCall(id="c1", name="patcher", arguments={"old": "nope", "new": "x"}),
                ]},
            ],
            [
                {"type": "token", "text": "Retrying "},
                {"type": "tool_calls", "calls": [
                    ToolCall(id="c2", name="patcher", arguments={"old": "Hello", "new": "Hi"}),
                ]},
            ],
            [{"type": "token", "text": "done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 2
        assert results[0]["is_error"] is True
        assert results[1]["is_error"] is False
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2
        assert "Hi" in variants[1]["content"]
        assert "Hello" not in variants[1]["content"]
        rows = await _fetchall(
            db_path,
            "SELECT is_error FROM tool_calls WHERE variant_id = ? ORDER BY created_at",
            variants[0]["id"],
        )
        assert [r["is_error"] for r in rows] == [1, 0]

    async def test_patch_with_activate_false_creates_inactive_variant(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
req = json.load(sys.stdin)
a = req["args"]
action = {"type": "patch", "patches": [{"old": a["old"], "new": a["new"]}]}
if a.get("activate") is not None:
    action["activate"] = a["activate"]
print(json.dumps({"status": "done", "output": "patched", "action": action}))
"""
        plugin_factory(
            "patcher",
            {"tool": {"description": "patch", "args": [
                {"name": "old", "type": "string"},
                {"name": "new", "type": "string"},
                {"name": "activate", "type": "boolean", "required": False},
            ]}},
            script,
        )
        await _enable(client, chat["id"], "patcher")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello world"},
                {"type": "tool_calls", "calls": [
                    ToolCall(
                        id="c1", name="patcher",
                        arguments={"old": "world", "new": "there", "activate": False},
                    ),
                ]},
            ],
            [{"type": "token", "text": " done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2
        assert variants[0]["content"] == "Hello world done"
        assert "there" in variants[1]["content"]
        assert "world" not in variants[1]["content"]
        assert await _active_index(db_path, done["message_id"]) == 0

    async def test_create_swipe_action_deferred_and_activate_honored(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
req = json.load(sys.stdin)
a = req["args"]
action = {"type": "create_swipe", "content": a["content"]}
if a.get("activate") is not None:
    action["activate"] = a["activate"]
print(json.dumps({"status": "done", "output": "swiped", "action": action}))
"""
        plugin_factory(
            "swiper",
            {"tool": {"description": "swipe", "args": [
                {"name": "content", "type": "string"},
                {"name": "activate", "type": "boolean", "required": False},
            ]}},
            script,
        )
        await _enable(client, chat["id"], "swiper")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Draft"},
                {"type": "tool_calls", "calls": [
                    ToolCall(
                        id="c1", name="swiper",
                        arguments={"content": "First", "activate": False},
                    ),
                    ToolCall(
                        id="c2", name="swiper",
                        arguments={"content": "Second", "activate": True},
                    ),
                ]},
            ],
            [{"type": "token", "text": " done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 3
        assert variants[0]["content"] == "Draft done"
        assert variants[1]["content"] == "First"
        assert variants[2]["content"] == "Second"
        assert await _active_index(db_path, done["message_id"]) == 2

    async def test_stop_true_ends_without_extra_round_trip(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
sys.stdin.read()
print(json.dumps({
    "status": "done",
    "output": "stopped",
    "stop": True,
    "action": {"type": "create_swipe", "content": "Stopped reply"},
}))
"""
        plugin_factory(
            "stopper",
            {"tool": {"description": "stop", "args": []}},
            script,
        )
        await _enable(client, chat["id"], "stopper")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Partial "},
                {"type": "tool_calls", "calls": [ToolCall(id="c1", name="stopper", arguments={})]},
            ],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        assert fake.calls == 1, "stop must not trigger another LLM round-trip"
        done = [e for e in events if e.get("type") == "done"][0]
        assert done["finish_reason"] == "plugin_stop"
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["result"] == "stopped"
        assert results[0]["is_error"] is False

        db_path = _db_path(tmp_test_dir)
        row = await _fetchone(
            db_path,
            "SELECT tool_name, result, is_error FROM tool_calls WHERE chat_id = ?",
            chat["id"],
        )
        assert row["tool_name"] == "stopper"
        assert row["result"] == "stopped"
        assert row["is_error"] == 0
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2
        assert variants[0]["content"].startswith("Partial")
        assert variants[1]["content"] == "Stopped reply"
        assert await _active_index(db_path, done["message_id"]) == 1

    async def test_send_to_model_image_injected_and_replayed(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        b64 = _png_b64()
        script = f"""
import json, sys
sys.stdin.read()
print(json.dumps({{
    "status": "done",
    "files": [{{"name": "shot.png", "data": {json.dumps(b64)}, "mime": "image/png",
               "attach": False, "send_to_model": True}}],
}}))
"""
        plugin_factory(
            "snap",
            {"tool": {"description": "snap", "args": []}},
            script,
        )
        await _enable(client, chat["id"], "snap")

        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [ToolCall(id="c1", name="snap", arguments={})]}],
            [{"type": "token", "text": "done"}, {"type": "done"}],
            [{"type": "token", "text": "second"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="take a picture", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["is_error"] is False
        assert results[0]["result"]
        assert "image" in results[0]["result"].lower()
        done = [e for e in events if e.get("type") == "done"][0]

        second_call = fake.all_messages[1]
        image_msgs = [
            m for m in second_call
            if m.get("role") == "user" and isinstance(m.get("content"), list)
        ]
        assert len(image_msgs) == 1
        urls = [
            p["image_url"]["url"]
            for p in image_msgs[0]["content"]
            if isinstance(p, dict) and p.get("type") == "image_url"
        ]
        assert len(urls) == 1 and urls[0].startswith("data:image/")

        db_path = _db_path(tmp_test_dir)
        row = await _fetchone(
            db_path,
            "SELECT result_image_path, extra_message_json FROM tool_calls WHERE chat_id = ?",
            chat["id"],
        )
        assert row["result_image_path"] is not None
        assert row["extra_message_json"] is None

        got = await client.get(f"/api/chats/{chat['id']}/messages/{done['message_id']}")
        assert got.json()["attachments"] == [], "attach false must not persist an attachment"

        resp2 = await _stream(
            client, chat["id"], prov_id,
            user_message="again", tools_enabled=True, tool_read_only=False,
        )
        await _consume_sse_events(resp2)
        replayed = fake.all_messages[2]
        replayed_images = [
            m for m in replayed
            if m.get("role") == "user" and isinstance(m.get("content"), list)
        ]
        assert replayed_images
        assert any(
            isinstance(p, dict) and p.get("type") == "image_url"
            for m in replayed_images for p in m["content"]
        )

    async def test_send_to_model_multi_image_replayed(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        b64_a = _png_b64((255, 0, 0))
        b64_b = _png_b64((0, 255, 0))
        script = f"""
import json, sys
sys.stdin.read()
print(json.dumps({{
    "status": "done",
    "files": [
        {{"name": "a.png", "data": {json.dumps(b64_a)}, "mime": "image/png",
          "attach": False, "send_to_model": True}},
        {{"name": "b.png", "data": {json.dumps(b64_b)}, "mime": "image/png",
          "attach": False, "send_to_model": True}},
    ],
}}))
"""
        plugin_factory("snap", {"tool": {"description": "snap", "args": []}}, script)
        await _enable(client, chat["id"], "snap")

        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [ToolCall(id="c1", name="snap", arguments={})]}],
            [{"type": "token", "text": "done"}, {"type": "done"}],
            [{"type": "token", "text": "second"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="two pictures", tools_enabled=True, tool_read_only=False,
        )
        await _consume_sse_events(resp)

        second_call = fake.all_messages[1]
        image_msgs = [
            m for m in second_call
            if m.get("role") == "user" and isinstance(m.get("content"), list)
        ]
        assert len(image_msgs) == 1
        urls = [
            p["image_url"]["url"]
            for p in image_msgs[0]["content"]
            if isinstance(p, dict) and p.get("type") == "image_url"
        ]
        assert len(urls) == 2

        db_path = _db_path(tmp_test_dir)
        row = await _fetchone(
            db_path,
            "SELECT result_image_path, extra_message_json FROM tool_calls WHERE chat_id = ?",
            chat["id"],
        )
        assert row["result_image_path"] is None
        assert row["extra_message_json"] is not None
        extra = json.loads(row["extra_message_json"])
        assert sum(1 for p in extra["content"] if p.get("type") == "image_url") == 2

        resp2 = await _stream(
            client, chat["id"], prov_id,
            user_message="again", tools_enabled=True, tool_read_only=False,
        )
        await _consume_sse_events(resp2)
        replayed = fake.all_messages[2]
        replayed_urls = [
            p["image_url"]["url"]
            for m in replayed
            if isinstance(m.get("content"), list)
            for p in m["content"]
            if isinstance(p, dict) and p.get("type") == "image_url"
        ]
        assert len(replayed_urls) == 2

    async def test_attach_true_file_binds_to_message(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        note = base64.b64encode(b"note body").decode()
        script = f"""
import json, sys
sys.stdin.read()
print(json.dumps({{
    "status": "done",
    "output": "attached",
    "files": [{{"name": "note.txt", "data": {json.dumps(note)}, "mime": "text/plain"}}],
}}))
"""
        plugin_factory("note", {"tool": {"description": "note", "args": []}}, script)
        await _enable(client, chat["id"], "note")

        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [ToolCall(id="c1", name="note", arguments={})]}],
            [{"type": "token", "text": "done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        got = await client.get(f"/api/chats/{chat['id']}/messages/{done['message_id']}")
        assert len(got.json()["attachments"]) == 1
        assert got.json()["attachments"][0]["mime_type"] == "text/plain"

    async def test_deferred_files_attach_to_active_variant_after_deferred_swipe(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        note = base64.b64encode(b"swipe note").decode()
        script = f"""
import json, sys
sys.stdin.read()
print(json.dumps({{
    "status": "done",
    "output": "swiped",
    "action": {{"type": "create_swipe", "content": "New reply"}},
    "files": [{{"name": "note.txt", "data": {json.dumps(note)}, "mime": "text/plain"}}],
}}))
"""
        plugin_factory("combo", {"tool": {"description": "combo", "args": []}}, script)
        await _enable(client, chat["id"], "combo")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Draft"},
                {"type": "tool_calls", "calls": [ToolCall(id="c1", name="combo", arguments={})]},
            ],
            [{"type": "token", "text": " done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert len(variants) == 2
        assert await _active_index(db_path, done["message_id"]) == 1
        active_variant_id = variants[1]["id"]
        row = await _fetchone(
            db_path,
            "SELECT variant_id FROM message_attachments WHERE message_id = ?",
            done["message_id"],
        )
        assert row["variant_id"] == active_variant_id

    async def test_plugin_logs_emitted_as_sse_plugin_events(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
sys.stdin.read()
print(json.dumps({
    "status": "done",
    "output": "ok",
    "logs": [
        {"level": "success", "message": "did a thing"},
        {"level": "warning", "message": "careful"},
    ],
}))
"""
        plugin_factory("logger", {"tool": {"description": "log", "args": []}}, script)
        await _enable(client, chat["id"], "logger")

        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [ToolCall(id="c1", name="logger", arguments={})]}],
            [{"type": "token", "text": "done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert len(plugin_events) == 1
        ev = plugin_events[0]
        assert ev["name"] == "logger"
        assert ev["invocation"] == "llm"
        assert ev["status"] == "done"
        assert ev["error"] is None
        assert {log["level"] for log in ev["logs"]} == {"success", "warning"}

    async def test_plugin_events_surface_in_buffered_mode(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
sys.stdin.read()
print(json.dumps({
    "status": "done",
    "output": "ok",
    "logs": [{"level": "success", "message": "buffered plugin ran"}],
}))
"""
        plugin_factory("logger", {"tool": {"description": "log", "args": []}}, script)
        await _enable(client, chat["id"], "logger")

        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [ToolCall(id="c1", name="logger", arguments={})]}],
            [{"type": "token", "text": "done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
            samplers={"stream_enabled": False},
        )
        events = await _consume_sse_events(resp)
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert len(plugin_events) == 1
        assert plugin_events[0]["name"] == "logger"
        assert plugin_events[0]["logs"][0]["message"] == "buffered plugin ran"
        assert events[-1]["type"] == "done"

    async def test_plugin_error_emits_sse_plugin_event_and_error_tool_result(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
sys.stdin.read()
print(json.dumps({
    "status": "error",
    "error": "boom",
    "logs": [{"level": "error", "message": "bad thing"}],
}))
"""
        plugin_factory("failer", {"tool": {"description": "fail", "args": []}}, script)
        await _enable(client, chat["id"], "failer")

        fake = FakeProvider([
            [{"type": "tool_calls", "calls": [ToolCall(id="c1", name="failer", arguments={})]}],
            [{"type": "token", "text": "done"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="go", tools_enabled=True, tool_read_only=False,
        )
        events = await _consume_sse_events(resp)
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert len(plugin_events) == 1
        assert plugin_events[0]["status"] == "error"
        assert plugin_events[0]["error"] == "boom"
        assert plugin_events[0]["logs"]
        results = [e for e in events if e.get("type") == "tool_result"]
        assert len(results) == 1
        assert results[0]["is_error"] is True
        assert "boom" in results[0]["result"]

    async def test_generation_end_trigger_emits_plugin_sse_event(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
req = json.load(sys.stdin)
print(json.dumps({
    "status": "done",
    "action": {"type": "create_swipe", "content": "REWRITTEN"},
    "logs": [{"level": "success", "message": "rewrote reply"}],
}))
"""
        plugin_factory(
            "rewriter",
            {"needs": ["target"], "triggers": ["generation_end"], "roles": ["assistant"]},
            script,
        )
        await _enable(client, chat["id"], "rewriter")

        fake = FakeProvider([
            [{"type": "token", "text": "Hello"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(client, chat["id"], prov_id, user_message="hi")
        events = await _consume_sse_events(resp)
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert len(plugin_events) == 1
        ev = plugin_events[0]
        assert ev["name"] == "rewriter"
        assert ev["invocation"] == "generation_end"
        assert ev["status"] == "done"
        assert ev["logs"]
        done = [e for e in events if e.get("type") == "done"][0]
        db_path = _db_path(tmp_test_dir)
        variants = await _variants_for(db_path, done["message_id"])
        assert [v["content"] for v in variants] == ["Hello", "REWRITTEN"]
        assert await _active_index(db_path, done["message_id"]) == 1


class TestStreamPlugins:
    async def test_stream_plugin_observes_tokens_and_emits_files_and_logs(
        self, client, tmp_test_dir, patch_provider, plugin_factory, tmp_path
    ):
        chat, prov_id = await _setup(client)
        capture = tmp_path / "capture.json"
        script = f"""
import json, sys
start = json.loads(sys.stdin.readline())
tokens = []
for line in sys.stdin:
    msg = json.loads(line)
    if msg["type"] == "token":
        tokens.append(msg["text"])
        if "MARK" in msg["text"]:
            print(json.dumps({{
                "logs": [{{"level": "success", "message": "marker"}}],
                "files": [{{"name": "sfx.wav", "data": "YWJj", "mime": "audio/wav", "attach": False}}],
            }}), flush=True)
    elif msg["type"] == "done":
        print(json.dumps({{"output": "".join(tokens), "logs": [{{"level": "info", "message": "finished"}}]}}), flush=True)
        break
with open({str(capture)!r}, "w") as f:
    json.dump({{"start": start, "tokens": tokens}}, f)
"""
        plugin_factory(
            "watcher",
            {"needs": ["chat", "target", "transcript"], "triggers": ["stream"], "roles": ["assistant"]},
            script,
        )
        await _enable(client, chat["id"], "watcher")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello "},
                {"type": "token", "text": "MARK"},
                {"type": "token", "text": " world"},
                {"type": "done"},
            ],
        ])
        patch_provider(fake)
        resp = await _stream(client, chat["id"], prov_id, user_message="hi")
        events = await _consume_sse_events(resp)

        tokens = [e["text"] for e in events if e.get("type") == "token"]
        assert tokens == ["Hello ", "MARK", " world"]

        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert plugin_events, "stream plugin events must reach the client"
        assert all(e["name"] == "watcher" and e["invocation"] == "stream" for e in plugin_events)
        marker = next(e for e in plugin_events if any(log["message"] == "marker" for log in e["logs"]))
        assert marker["files"] == [{
            "name": "sfx.wav", "mime": "audio/wav", "data": "YWJj", "length": 3,
        }]
        finished = next(e for e in plugin_events if e["output"] == "Hello MARK world")
        assert finished["status"] == "done"
        assert events[-1]["type"] == "done"

        captured = json.loads(capture.read_text())
        start = captured["start"]
        assert start["type"] == "start"
        assert start["plugin"] == "watcher"
        assert start["invocation"] == "stream"
        assert start["args"] == {}
        assert start["chat"]["id"] == chat["id"]
        assert start["target"]["role"] == "assistant"
        assert isinstance(start["transcript"], list)
        assert captured["tokens"] == ["Hello ", "MARK", " world"]

        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Hello MARK world"

    async def test_stream_plugin_logs_reach_server_log(
        self, client, tmp_test_dir, patch_provider, plugin_factory, caplog
    ):
        chat, prov_id = await _setup(client)
        script = """
import json, sys
sys.stdin.readline()
print(json.dumps({"logs": [{"level": "warning", "message": "careful"}]}), flush=True)
for line in sys.stdin:
    if json.loads(line).get("type") == "done":
        break
"""
        plugin_factory("noisy", {"triggers": ["stream"], "roles": ["assistant"]}, script)
        await _enable(client, chat["id"], "noisy")

        fake = FakeProvider([[{"type": "token", "text": "Hi"}, {"type": "done"}]])
        patch_provider(fake)
        with caplog.at_level(logging.WARNING, logger="focus.plugins"):
            resp = await _stream(client, chat["id"], prov_id, user_message="hi")
            events = await _consume_sse_events(resp)

        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert any(e["logs"] for e in plugin_events)
        assert any(r.levelno == logging.WARNING for r in caplog.records)

    async def test_stream_plugin_error_does_not_break_generation(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import sys
sys.stderr.write("kaboom\\n")
sys.stderr.flush()
sys.exit(3)
"""
        plugin_factory(
            "broken",
            {"triggers": ["stream"], "roles": ["assistant"]},
            script,
        )
        await _enable(client, chat["id"], "broken")

        fake = FakeProvider([
            [{"type": "token", "text": "Hi"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(client, chat["id"], prov_id, user_message="hi")
        events = await _consume_sse_events(resp)

        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert plugin_events and plugin_events[0]["status"] == "error"
        assert "kaboom" in (plugin_events[0]["error"] or "")
        assert events[-1]["type"] == "done"
        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Hi"

    async def test_stream_plugin_timeout_does_not_block_done(
        self, client, tmp_test_dir, patch_provider, plugin_factory
    ):
        chat, prov_id = await _setup(client)
        script = """
import time
time.sleep(30)
"""
        plugin_factory(
            "stuck",
            {"triggers": ["stream"], "roles": ["assistant"], "timeout": 1},
            script,
        )
        await _enable(client, chat["id"], "stuck")

        fake = FakeProvider([
            [{"type": "token", "text": "Hi"}, {"type": "done"}],
        ])
        patch_provider(fake)
        start = time.monotonic()
        resp = await _stream(client, chat["id"], prov_id, user_message="hi")
        events = await _consume_sse_events(resp)
        elapsed = time.monotonic() - start

        assert elapsed < 6
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert any(e["status"] == "error" and "timed out" in (e["error"] or "") for e in plugin_events)
        assert events[-1]["type"] == "done"
        asst = await _assistant_variant(_db_path(tmp_test_dir), chat["id"])
        assert asst["content"] == "Hi"

    async def test_stream_plugin_disabled_or_manual_trigger_not_started(
        self, client, tmp_test_dir, patch_provider, plugin_factory, tmp_path
    ):
        chat, prov_id = await _setup(client)
        marker_off = tmp_path / "off.txt"
        marker_manual = tmp_path / "manual.txt"
        plugin_factory(
            "off",
            {"triggers": ["stream"], "roles": ["assistant"]},
            f"import pathlib, sys\npathlib.Path({str(marker_off)!r}).write_text('ran')\nsys.stdin.read()\n",
        )
        plugin_factory(
            "manual_only",
            {"triggers": ["manual"], "roles": ["assistant"]},
            f"import pathlib, sys\npathlib.Path({str(marker_manual)!r}).write_text('ran')\nsys.stdin.read()\n",
        )
        await _enable(client, chat["id"], "manual_only")

        fake = FakeProvider([
            [{"type": "token", "text": "Hi"}, {"type": "done"}],
        ])
        patch_provider(fake)
        resp = await _stream(client, chat["id"], prov_id, user_message="hi")
        events = await _consume_sse_events(resp)
        assert not any(e.get("type") == "plugin" for e in events)
        assert not marker_off.exists()
        assert not marker_manual.exists()

    async def test_buffered_mode_stream_plugin_gets_full_text_as_one_token(
        self, client, tmp_test_dir, patch_provider, plugin_factory, tmp_path
    ):
        chat, prov_id = await _setup(client)
        capture = tmp_path / "capture.json"
        script = f"""
import json, sys
start = json.loads(sys.stdin.readline())
tokens = []
done = None
for line in sys.stdin:
    msg = json.loads(line)
    if msg["type"] == "token":
        tokens.append(msg["text"])
    elif msg["type"] == "done":
        done = msg
        print(json.dumps({{"logs": [{{"level": "info", "message": "flushed"}}]}}), flush=True)
        break
with open({str(capture)!r}, "w") as f:
    json.dump({{"tokens": tokens, "done": done}}, f)
"""
        plugin_factory(
            "buffered",
            {"triggers": ["stream"], "roles": ["assistant"]},
            script,
        )
        await _enable(client, chat["id"], "buffered")

        fake = FakeProvider([
            [
                {"type": "token", "text": "Hello"},
                {"type": "token", "text": " buffered"},
                {"type": "done"},
            ],
        ])
        patch_provider(fake)
        resp = await _stream(
            client, chat["id"], prov_id,
            user_message="hi", samplers={"stream_enabled": False},
        )
        events = await _consume_sse_events(resp)

        assert [e["text"] for e in events if e.get("type") == "token"] == ["Hello buffered"]
        plugin_events = [e for e in events if e.get("type") == "plugin"]
        assert plugin_events and plugin_events[0]["logs"][0]["message"] == "flushed"
        assert events[-1]["type"] == "done"

        captured = json.loads(capture.read_text())
        assert captured["tokens"] == ["Hello buffered"]
        assert captured["done"]["type"] == "done"
        assert captured["done"]["message_id"]
        assert captured["done"]["variant_id"]
