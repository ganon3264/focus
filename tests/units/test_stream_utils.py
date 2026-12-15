import json
from io import BytesIO

from focus.core.request_transforms import (
    apply_ephemeral_caching,
    drop_foreign_reasoning_details,
    filter_unsupported_modalities,
    has_media,
)
from focus.prompt_chain import _splice_sections, section_token
from focus.routers.stream_utils import (
    _append_history_with_tool_calls,
    _image_dims_from_data_url,
    _transcript_text,
    estimate_image_tokens,
)


class TestSpliceSections:
    def test_replaces_token_with_section_text(self):
        token = section_token("summary")
        out = _splice_sections(f"A\n{token}\nB", {"summary": [{"type": "text", "text": "hello"}]})
        assert out == "A\nhello\nB"

    def test_empty_section_is_removed(self):
        token = section_token("summary")
        assert _splice_sections(f"a{token}b", {"summary": []}) == "ab"

    def test_section_parts_keep_media_order(self):
        token = section_token("summary_messages")
        out = _splice_sections(f"<last>{token}</last>", {
            "summary_messages": [
                {"type": "text", "text": "user: hi\n"},
                {"type": "image_url", "image_url": {"url": "x"}},
            ],
        })
        assert out[0]["text"] == "<last>user: hi\n"
        assert out[1]["type"] == "image_url"
        assert out[2]["text"] == "</last>"

    def test_no_tokens_returns_content_unchanged(self):
        content = "plain text"
        assert _splice_sections(content, {"summary": [{"type": "text", "text": "x"}]}) == content

    def test_missing_section_removes_token(self):
        token = section_token("summary")
        assert _splice_sections(f"a{token}b", {}) == "ab"


class TestSummaryTranscript:
    def test_plain_string(self):
        media: list[dict] = []
        text = _transcript_text([{"role": "user", "content": "  hi  "}], media)
        assert text == "user: hi"
        assert media == []

    def test_media_becomes_marker(self):
        content = [
            {"type": "text", "text": "look at this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
            {"type": "input_audio", "input_audio": {"data": "AAAA"}},
        ]
        media: list[dict] = []
        text = _transcript_text([{"role": "user", "content": content}], media)
        assert text == "user: look at this {{media:1}} {{media:2}}"
        assert [m["type"] for m in media] == ["image_url", "input_audio"]

    def test_media_list_is_shared_across_calls(self):
        first: list[dict] = []
        _transcript_text([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "a"}},
        ]}], first)
        text = _transcript_text([{"role": "user", "content": [
            {"type": "image_url", "image_url": {"url": "b"}},
        ]}], first)
        assert text == "user: {{media:2}}"
        assert len(first) == 2

    def test_transcript_drops_tool_and_empty_turns(self):
        window = [
            {"role": "user", "content": "hello"},
            {"role": "assistant", "content": "hi", "tool_calls": [{"id": "c1"}]},
            {"role": "tool", "tool_call_id": "c1", "content": "tool output"},
            {"role": "assistant", "content": ""},
            {"role": "user", "content": "bye"},
        ]
        media: list[dict] = []
        text = _transcript_text(window, media)
        assert text == "user: hello\nassistant: hi\nuser: bye"
        assert media == []


class TestHasMedia:
    def test_text_only(self):
        assert has_media([{"role": "user", "content": "hi"}]) is False
        assert has_media([{"role": "user", "content": [{"type": "text", "text": "hi"}]}]) is False

    def test_any_media_part_counts(self):
        for part_type in ("image_url", "input_audio", "file"):
            parts = [{"type": "text", "text": "look"}, {"type": part_type}]
            assert has_media([{"role": "user", "content": parts}]) is True

    def test_media_in_any_message(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}]},
        ]
        assert has_media(messages) is True


class TestFilterUnsupportedModalities:
    def test_none_modalities_returns_unchanged(self):
        msgs = [{"role": "user", "content": "hello"}]
        assert filter_unsupported_modalities(msgs, None) == msgs

    def test_all_modalities_supported(self):
        msgs = [{"role": "user", "content": "hello"}]
        assert filter_unsupported_modalities(msgs, ["image", "audio"]) == msgs

    def test_removes_images_when_not_supported(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "hello"},
                    {"type": "image_url", "image_url": {"url": "data:,"}},
                ],
            }
        ]
        result = filter_unsupported_modalities(msgs, ["audio"])
        # Collapsed to plain string since only text remains
        assert result[0]["content"] == "hello"

    def test_collapses_single_text_to_string(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "just text"},
                ],
            }
        ]
        result = filter_unsupported_modalities(msgs, ["audio"])
        assert result[0]["content"] == "just text"

    def test_removes_message_with_no_remaining_parts(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "image_url", "image_url": {"url": "data:,"}},
                ],
            }
        ]
        result = filter_unsupported_modalities(msgs, ["audio"])
        assert result == []

    def test_preserves_audio_when_supported(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": "desc"},
                    {"type": "input_audio", "input_audio": {"data": "...", "format": "wav"}},
                ],
            }
        ]
        result = filter_unsupported_modalities(msgs, ["audio"])
        assert len(result[0]["content"]) == 2

    def test_removes_audio_when_not_supported(self):
        msgs = [
            {
                "role": "user",
                "content": [
                    {"type": "input_audio", "input_audio": {"data": "..."}},
                ],
            }
        ]
        result = filter_unsupported_modalities(msgs, ["image"])
        assert result == []

    def test_string_content_passes_through(self):
        msgs = [{"role": "user", "content": "plain text"}]
        result = filter_unsupported_modalities(msgs, [])
        assert result == msgs


class TestApplyEphemeralCaching:
    def test_disabled_returns_unchanged(self):
        msgs = [{"role": "user", "content": "hello"}]
        result = apply_ephemeral_caching(msgs, cache_enabled=False)
        assert result == msgs

    def test_empty_messages(self):
        assert apply_ephemeral_caching([], cache_enabled=True) == []

    def test_always_caches_messages_0(self):
        msgs = [
            {"role": "assistant", "content": "greeting", "_greeting": True},
            {"role": "user", "content": "hi"},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True)
        assert "_greeting" not in result[0]
        assert "cache_control" in result[0]["content"][0]
        assert "cache_control" not in result[1].get("content", {})

    def test_static_cache_without_sliding_when_too_shallow(self):
        msgs = [
            {"role": "system", "content": "system instructions"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "hello"},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True, cache_depth=5)
        # messages[0] always gets static cache
        assert "cache_control" in result[0]["content"][0]
        # only 1 user, not enough for sliding at depth=5
        assert "cache_control" not in result[1].get("content", {})
        assert "cache_control" not in result[2].get("content", {})

    def test_cleans_up_greeting_tag(self):
        msgs = [
            {"role": "assistant", "content": "hi", "_greeting": True},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True)
        assert "_greeting" not in result[0]
        assert "cache_control" in result[0]["content"][0]

    def test_sliding_breakpoint(self):
        msgs = [
            {"role": "system", "content": "system instructions"},
            {"role": "user", "content": "a"},  # 3rd user from end
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": "c"},  # 2nd user from end
            {"role": "assistant", "content": "d"},
            {"role": "user", "content": "e"},  # 1st user from end (current)
            {"role": "assistant", "content": "f"},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True, cache_depth=2)
        # static on messages[0], sliding on user "a" (idx 1)
        assert "cache_control" in result[0]["content"][0]
        assert "cache_control" in result[1]["content"][0]

    def test_sliding_uses_second_to_last_fallback(self):
        msgs = [
            {"role": "system", "content": "instructions"},
            {"role": "user", "content": "first msg"},
            {"role": "assistant", "content": "ok"},
            {"role": "user", "content": "second msg"},
            {"role": "assistant", "content": "done"},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True, cache_depth=5)
        # 2 users, not enough for cache_depth+1=6, but >1 so second-to-last user gets cache
        assert "cache_control" in result[0]["content"][0]
        assert "cache_control" in result[1]["content"][0]

    def test_no_sliding_when_only_one_user(self):
        msgs = [
            {"role": "system", "content": "instructions"},
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True, cache_depth=5)
        # only messages[0] gets static cache, no sliding
        assert "cache_control" in result[0]["content"][0]
        assert "cache_control" not in result[1].get("content", "")
        assert "cache_control" not in result[2].get("content", "")

    def test_strips_old_cache_control_and_readds_on_messages_0(self):
        msgs = [
            {
                "role": "system",
                "content": [
                    {
                        "type": "text",
                        "text": "instructions",
                        "cache_control": {"type": "ephemeral"},
                    },
                ],
            },
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "ok"},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True)
        # Old cache_control stripped, new one added on messages[0]
        assert "cache_control" in result[0]["content"][0]

    def test_stale_breakpoints_are_dropped_from_non_breakpoint_messages(self):
        """A previous assembly's breakpoints must not survive on turns that are
        no longer breakpoints — five of them would exceed the API's limit."""
        msgs = [
            {"role": "system", "content": [
                {"type": "text", "text": "sys", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
            ]},
            {"role": "user", "content": [
                {"type": "text", "text": "a", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
            ]},
            {"role": "assistant", "content": [
                {"type": "text", "text": "b", "cache_control": {"type": "ephemeral", "ttl": "1h"}},
            ]},
        ]
        result = apply_ephemeral_caching(msgs, cache_enabled=True, cache_depth=5)

        assert result[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
        for msg in result[1:]:
            for part in msg["content"]:
                assert "cache_control" not in part, "a stale breakpoint survived"


def _tc(tc_id, name="sd_image_gen", result="ok", extra=None):
    return {
        "id": tc_id,
        "tool_name": name,
        "arguments": "{}",
        "result": result,
        "extra_message_json": json.dumps(extra) if extra else None,
    }


def _seg_call(provider_id, name="sd_image_gen"):
    return {"id": provider_id, "type": "function",
            "function": {"name": name, "arguments": "{}"}}


def _row(segments=None, reasoning=None, model_name=None):
    return {
        "role": "assistant",
        "content": "pre-tool text\npost-tool reaction",
        "reasoning": reasoning,
        "variant_id": "v1",
        "model_name": model_name,
        "segments_json": json.dumps(segments) if segments is not None else None,
    }


class TestDropForeignReasoningDetails:
    def test_normalizing_drops_details_from_other_model(self):
        msgs = [{
            "role": "assistant",
            "content": "hi",
            "reasoning": "plain text",
            "reasoning_details": [{"format": "anthropic-claude-v1", "text": "x"}],
            "_src_model": "anthropic/claude-opus-4.6",
        }]
        drop_foreign_reasoning_details(msgs, normalizes_reasoning=True, current_model="moonshotai/kimi-k3")
        assert "reasoning_details" not in msgs[0]
        assert msgs[0]["reasoning"] == "plain text"
        assert "_src_model" not in msgs[0]

    def test_normalizing_keeps_details_from_same_model(self):
        msgs = [{
            "role": "assistant",
            "content": "hi",
            "reasoning_details": [{"format": "anthropic-claude-v1", "text": "x"}],
            "_src_model": "anthropic/claude-opus-4.6",
        }]
        drop_foreign_reasoning_details(msgs, normalizes_reasoning=True, current_model="anthropic/claude-opus-4.6")
        assert "reasoning_details" in msgs[0]
        assert "_src_model" not in msgs[0]

    def test_normalizing_keeps_details_without_source_model(self):
        msgs = [{"role": "assistant", "content": "hi", "reasoning_details": [{"text": "x"}]}]
        drop_foreign_reasoning_details(msgs, normalizes_reasoning=True, current_model="moonshotai/kimi-k3")
        assert "reasoning_details" in msgs[0]

    def test_non_normalizing_only_clears_tag(self):
        msgs = [{
            "role": "assistant",
            "content": "hi",
            "reasoning_details": [{"format": "anthropic-claude-v1", "text": "x"}],
            "_src_model": "anthropic/claude-opus-4.6",
        }]
        drop_foreign_reasoning_details(msgs, normalizes_reasoning=False, current_model="moonshotai/kimi-k3")
        assert "reasoning_details" in msgs[0]
        assert "_src_model" not in msgs[0]


class TestAppendHistoryWithToolCalls:
    async def test_source_model_attached_from_variant(self):
        history = []
        await _append_history_with_tool_calls(history, _row(None, model_name="moonshotai/kimi-k3"), {}, {})
        assert history[0]["_src_model"] == "moonshotai/kimi-k3"

    async def test_segments_split_preserves_generation_order(self):
        segments = [
            {"type": "reasoning", "html": "thinking &amp; stuff", "index": 0},
            {"type": "text", "content": "pre-tool text"},
            {"type": "tool_boundary", "tool_calls": [_seg_call("call_abc")]},
            {"type": "text", "content": "post-tool reaction"},
        ]
        extra = {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}]}
        tcs = [_tc("uuid-1", result="SUCCESS: image", extra=extra)]
        history = []
        await _append_history_with_tool_calls(history, _row(segments), {}, {"v1": tcs})

        assert [m["role"] for m in history] == ["assistant", "tool", "user", "assistant"]
        assert history[0]["content"] == "pre-tool text"
        assert history[0]["reasoning"] == "thinking & stuff"
        assert history[0]["tool_calls"][0]["id"] == "call_abc"
        assert history[1]["tool_call_id"] == "call_abc"
        assert history[1]["content"] == "SUCCESS: image"
        assert history[2] == extra
        assert history[3]["content"] == "post-tool reaction"
        assert "tool_calls" not in history[3]

    async def test_segments_multiple_tool_rounds(self):
        segments = [
            {"type": "text", "content": "first"},
            {"type": "tool_boundary", "tool_calls": [_seg_call("call_1")]},
            {"type": "text", "content": "second"},
            {"type": "tool_boundary", "tool_calls": [_seg_call("call_2")]},
            {"type": "text", "content": "third"},
        ]
        tcs = [_tc("uuid-1", result="r1"), _tc("uuid-2", result="r2")]
        history = []
        await _append_history_with_tool_calls(history, _row(segments), {}, {"v1": tcs})

        assert [m["role"] for m in history] == [
            "assistant", "tool", "assistant", "tool", "assistant",
        ]
        assert history[0]["content"] == "first"
        assert history[2]["content"] == "second"
        assert history[0]["tool_calls"][0]["id"] == "call_1"
        assert history[2]["tool_calls"][0]["id"] == "call_2"
        assert history[1]["tool_call_id"] == "call_1"
        assert history[3]["tool_call_id"] == "call_2"
        assert history[4]["content"] == "third"

    async def test_empty_final_chunk_skipped(self):
        segments = [
            {"type": "text", "content": "only text"},
            {"type": "tool_boundary", "tool_calls": [_seg_call("call_1")]},
        ]
        tcs = [_tc("uuid-1")]
        history = []
        await _append_history_with_tool_calls(history, _row(segments), {}, {"v1": tcs})

        assert [m["role"] for m in history] == ["assistant", "tool"]

    async def test_legacy_boundary_falls_back_to_single_entry(self):
        segments = [
            {"type": "text", "content": "pre"},
            {"type": "tool_boundary"},
            {"type": "text", "content": "post"},
        ]
        tcs = [_tc("uuid-1", result="res")]
        history = []
        await _append_history_with_tool_calls(history, _row(segments), {}, {"v1": tcs})

        assert [m["role"] for m in history] == ["assistant", "tool"]
        assert history[0]["tool_calls"][0]["id"] == "uuid-1"

    async def test_no_segments_falls_back_to_single_entry(self):
        tcs = [_tc("uuid-1", result="res")]
        history = []
        await _append_history_with_tool_calls(history, _row(None), {}, {"v1": tcs})

        assert [m["role"] for m in history] == ["assistant", "tool"]
        assert history[0]["content"] == "pre-tool text\npost-tool reaction"

    async def test_fallback_replays_the_provider_call_id_when_stored(self):
        tc = _tc("uuid-1", result="res")
        tc["provider_call_id"] = "call_provider"
        history = []
        await _append_history_with_tool_calls(history, _row(None), {}, {"v1": [tc]})

        assert history[0]["tool_calls"][0]["id"] == "call_provider"
        assert history[1]["tool_call_id"] == "call_provider"

    async def test_more_rows_than_segment_calls_are_ignored(self):
        # Partial save edge: tc rows without a matching boundary are not
        # emitted (a tool message without preceding tool_calls is invalid).
        segments = [
            {"type": "text", "content": "pre"},
            {"type": "tool_boundary", "tool_calls": [_seg_call("call_1")]},
            {"type": "text", "content": "post"},
        ]
        tcs = [_tc("uuid-1", result="r1"), _tc("uuid-2", result="orphan")]
        history = []
        await _append_history_with_tool_calls(history, _row(segments), {}, {"v1": tcs})

        assert [m["role"] for m in history] == ["assistant", "tool", "assistant"]
        assert history[1]["content"] == "r1"
        assert history[2]["content"] == "post"


class TestFinishReason:
    def test_token_limit_is_one_word(self):
        from focus.routers.stream import _finish_reason

        assert _finish_reason("length") == "length"
        assert _finish_reason("MAX_TOKENS") == "length"
        assert _finish_reason("stop") == "stop"
        assert _finish_reason(None) is None
        assert _finish_reason("") is None


class TestEstimateImageTokens:
    def test_small_image_clamps_to_min(self):
        assert estimate_image_tokens(200, 200) == 250  # 40000//900=44 → clamp 250

    def test_edge_just_above_min(self):
        result = estimate_image_tokens(475, 475)
        assert result == 250  # 225625//900=250 → exactly min

    def test_medium_image(self):
        result = estimate_image_tokens(1024, 768)
        assert result == 873  # 786432//900=873

    def test_tall_image(self):
        result = estimate_image_tokens(300, 1600)
        assert result == 533  # 480000//900=533

    def test_very_large_image_scales_then_clamps_to_max(self):
        result = estimate_image_tokens(2048, 2048)
        # scaled to 2000×2000 → 4000000//900=4444 → clamp 1600
        assert result == 1600

    def test_downscaled_lands_between_clamps(self):
        result = estimate_image_tokens(3000, 600)
        # longest=3000, scale=2000/3000 ≈ 0.6667 → 2000×400 → 800000//900=888
        assert result == 888

    def test_very_tall_downscaled(self):
        result = estimate_image_tokens(400, 5000)
        # longest=5000, scale=2000/5000=0.4 → 160×2000 → 320000//900=355
        assert result == 355


class TestImageDimsFromDataUrl:
    def test_invalid_url_returns_none(self):
        assert _image_dims_from_data_url("not-a-url") is None

    def test_bad_base64_returns_none(self):
        assert _image_dims_from_data_url("data:,") is None

    def test_valid_image_returns_dims(self):
        import base64

        from PIL import Image

        buf = BytesIO()
        Image.new("RGB", (64, 32)).save(buf, format="PNG")
        url = f"data:image/png;base64,{base64.b64encode(buf.getvalue()).decode()}"
        assert _image_dims_from_data_url(url) == (64, 32)
