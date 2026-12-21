from focus.prompt_chain import (
    _merge_consecutive,
    assemble_prompt,
    build_content,
    partition_blocks,
    resolve_variable_blocks,
    section_token,
    strip_section_tokens,
)


class TestBuildContent:
    """Tests for build_content with {{media:x}} markers."""

    async def _mock_load_media(self, media_row):
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{media_row['mime_type']};base64,{media_row['id']}"},
        }

    async def test_no_images_returns_plain_text(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        result = await build_content("hello", [])
        assert result == "hello"

    async def test_no_marker_appends_all_images(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [
            {"id": "img1", "image_path": "/fake/1.png", "mime_type": "image/png"},
            {"id": "img2", "image_path": "/fake/2.png", "mime_type": "image/png"},
        ]
        result = await build_content("hello", images)
        assert isinstance(result, list)
        assert len(result) == 3
        assert result[0] == {"type": "text", "text": "hello"}
        assert result[1]["image_url"]["url"].endswith("img1")
        assert result[2]["image_url"]["url"].endswith("img2")

    async def test_marker_inserts_image_at_position(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [
            {"id": "imgA", "image_path": "/fake/a.png", "mime_type": "image/png"},
            {"id": "imgB", "image_path": "/fake/b.png", "mime_type": "image/png"},
        ]
        result = await build_content("cat: {{media:1}} and dog: {{media:2}}", images)
        assert len(result) == 4
        assert result[0] == {"type": "text", "text": "cat: "}
        assert result[1]["image_url"]["url"].endswith("imgA")
        assert result[2] == {"type": "text", "text": " and dog: "}
        assert result[3]["image_url"]["url"].endswith("imgB")

    async def test_marker_at_start_and_end(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [{"id": "img", "image_path": "/fake/x.png", "mime_type": "image/png"}]
        result = await build_content("{{media:1}}middle{{media:1}}", images)
        assert len(result) == 3
        assert result[0]["image_url"]["url"].endswith("img")
        assert result[1] == {"type": "text", "text": "middle"}
        assert result[2]["image_url"]["url"].endswith("img")

    async def test_out_of_range_left_as_raw_text(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [{"id": "img", "image_path": "/fake/x.png", "mime_type": "image/png"}]
        result = await build_content("a {{media:2}} b", images)
        assert len(result) == 3
        assert result[0] == {"type": "text", "text": "a "}
        assert result[1] == {"type": "text", "text": "{{media:2}}"}
        assert result[2] == {"type": "text", "text": " b"}

    async def test_out_of_range_zero_left_as_raw_text(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [{"id": "img", "image_path": "/fake/x.png", "mime_type": "image/png"}]
        result = await build_content("{{media:0}}", images)
        assert len(result) == 1
        assert result[0] == {"type": "text", "text": "{{media:0}}"}

    async def test_mixed_valid_and_invalid_markers(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [
            {"id": "img1", "image_path": "/fake/1.png", "mime_type": "image/png"},
            {"id": "img2", "image_path": "/fake/2.png", "mime_type": "image/png"},
        ]
        result = await build_content("{{media:1}} ok {{media:3}} bad {{media:2}}", images)
        assert len(result) == 5
        assert result[0]["image_url"]["url"].endswith("img1")
        assert result[1] == {"type": "text", "text": " ok "}
        assert result[2] == {"type": "text", "text": "{{media:3}}"}
        assert result[3] == {"type": "text", "text": " bad "}
        assert result[4]["image_url"]["url"].endswith("img2")

    async def test_no_markers_no_images_returns_text(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        result = await build_content("just text", [])
        assert result == "just text"

    async def test_empty_text_with_images_no_markers(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [{"id": "img", "image_path": "/fake/x.png", "mime_type": "image/png"}]
        result = await build_content("", images)
        assert isinstance(result, list)
        assert len(result) == 1
        assert result[0]["image_url"]["url"].endswith("img")

    def test_media_marker_preserved_by_apply_macros(self):
        """Verify apply_macros does not strip {{media:x}} markers."""
        from focus.core.macros import apply_macros
        result = apply_macros("before {{media:2}} after", {})
        assert result == "before {{media:2}} after"

    async def test_structural_newlines_stripped_around_marker(self, monkeypatch):
        """Artifact newlines from the marker being on its own line are removed."""
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        images = [{"id": "img", "image_path": "/fake/x.png", "mime_type": "image/png"}]
        result = await build_content("before\n{{media:1}}\nafter", images)
        assert len(result) == 3
        assert result[0] == {"type": "text", "text": "before"}
        assert result[1]["image_url"]["url"].endswith("img")
        assert result[2] == {"type": "text", "text": "after"}


class TestMergeConsecutive:
    def test_same_role_merged(self):
        msgs = [{"role": "user", "content": "a"}, {"role": "user", "content": "b"}]
        result = _merge_consecutive(msgs)
        assert len(result) == 1
        assert result[0]["content"] == "a\nb"

    def test_different_roles_not_merged(self):
        msgs = [{"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}]
        result = _merge_consecutive(msgs)
        assert len(result) == 2

    def test_three_consecutive_same_role(self):
        msgs = [
            {"role": "user", "content": "a"},
            {"role": "user", "content": "b"},
            {"role": "user", "content": "c"},
        ]
        result = _merge_consecutive(msgs)
        assert len(result) == 1
        assert result[0]["content"] == "a\nb\nc"

    def test_empty_input(self):
        assert _merge_consecutive([]) == []

    def test_single_message(self):
        msgs = [{"role": "user", "content": "hello"}]
        result = _merge_consecutive(msgs)
        assert len(result) == 1
        assert result[0]["content"] == "hello"

    def test_extra_metadata_preserved(self):
        msgs = [
            {"role": "user", "content": "a", "extra": "x"},
            {"role": "user", "content": "b", "extra": "y"},
        ]
        result = _merge_consecutive(msgs)
        assert result[0]["extra"] == "y"

    def test_image_content_parts(self):
        msgs = [
            {"role": "user", "content": [{"type": "text", "text": "a"}]},
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}]},
        ]
        result = _merge_consecutive(msgs)
        assert len(result) == 1
        assert len(result[0]["content"]) == 2

    def test_author_newlines_survive_the_join(self):
        msgs = [{"role": "user", "content": "a\n\n"}, {"role": "user", "content": "b"}]
        assert _merge_consecutive(msgs)[0]["content"] == "a\n\nb"
        msgs = [{"role": "user", "content": "a\n"}, {"role": "user", "content": "b"}]
        assert _merge_consecutive(msgs)[0]["content"] == "a\nb"
        msgs = [{"role": "user", "content": "a"}, {"role": "user", "content": "\nb"}]
        assert _merge_consecutive(msgs)[0]["content"] == "a\nb"

    def test_alternating_roles(self):
        msgs = [
            {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"},
            {"role": "user", "content": "c"},
        ]
        result = _merge_consecutive(msgs)
        assert len(result) == 3


class TestPartitionBlocks:
    def test_separates_variable_blocks(self):
        blocks = [
            {"name": "text1", "block_type": "text"},
            {"name": "var1", "block_type": "variable"},
            {"name": "text2", "block_type": "text"},
        ]
        var_blocks, regular_blocks, var_groups = partition_blocks(blocks)
        assert len(var_blocks) == 1
        assert len(regular_blocks) == 2

    def test_empty_blocks(self):
        var_blocks, regular_blocks, var_groups = partition_blocks([])
        assert var_blocks == []
        assert regular_blocks == []
        assert var_groups == {}

    def test_groups_by_variable_name(self):
        blocks = [
            {"name": "group1:opt1", "block_type": "variable"},
            {"name": "group1:opt2", "block_type": "variable"},
            {"name": "group2:opt1", "block_type": "variable"},
        ]
        _, _, var_groups = partition_blocks(blocks)
        assert len(var_groups["group1"]) == 2
        assert len(var_groups["group2"]) == 1

    def test_regular_blocks_only(self):
        blocks = [{"name": "t1", "block_type": "text"}, {"name": "t2", "block_type": "text"}]
        var_blocks, regular_blocks, var_groups = partition_blocks(blocks)
        assert var_blocks == []
        assert len(regular_blocks) == 2
        assert var_groups == {}


class TestResolveVariableBlocks:
    def test_resolves_simple_variable(self):
        macros = {"user": "World"}
        blocks = [{"name": "greeting", "content": "Hello {{user}}"}]
        resolve_variable_blocks(blocks, macros)
        assert macros["greeting"] == "Hello World"

    def test_empty_blocks_does_nothing(self):
        macros = {}
        resolve_variable_blocks([], macros)
        assert macros == {}

    def test_chained_variables(self):
        macros = {"base": "World"}
        blocks = [
            {"name": "a", "content": "Hello {{b}}"},
            {"name": "b", "content": "{{base}}!"},
        ]
        resolve_variable_blocks(blocks, macros)
        assert macros["a"] == "Hello World!"
        assert macros["b"] == "World!"

    def test_content_is_stripped(self):
        macros = {}
        blocks = [{"name": "x", "content": "  hello  "}]
        resolve_variable_blocks(blocks, macros)
        assert macros["x"] == "hello"


class TestCharacterCardMedia:
    """The card's single media pool is rendered by exactly one card block."""

    async def _mock_load_media(self, media_row):
        return {
            "type": "image_url",
            "image_url": {"url": f"data:{media_row['mime_type']};base64,{media_row['id']}"},
        }

    def _block(self, block_id, block_type, position):
        return {
            "id": block_id, "block_type": block_type, "name": block_type, "content": "",
            "role": "system", "enabled": 1, "position": position,
            "injection_depth": None, "injection_order": 0,
        }

    async def test_marker_card_media_injected_once(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        char = {
            "id": "char1",
            "description": "appearance: {{media:1}} rest",
            "personality": "",
        }
        blocks = [
            self._block("d", "char_description", 0),
            self._block("p", "char_personality", 1),
        ]
        images = {"char1": [{"id": "img1", "mime_type": "image/png"}]}
        messages = await assemble_prompt(blocks, [], char, [], {}, images)
        images_out = [
            p for m in messages if isinstance(m.get("content"), list)
            for p in m["content"] if p.get("type") == "image_url"
        ]
        assert len(images_out) == 1

    async def test_marker_in_personality_claims_pool(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        char = {
            "id": "char1",
            "description": "no marker here",
            "personality": "trait {{media:1}}",
        }
        blocks = [
            self._block("d", "char_description", 0),
            self._block("p", "char_personality", 1),
        ]
        images = {"char1": [{"id": "img1", "mime_type": "image/png"}]}
        messages = await assemble_prompt(blocks, [], char, [], {}, images)
        images_out = [
            p for m in messages if isinstance(m.get("content"), list)
            for p in m["content"] if p.get("type") == "image_url"
        ]
        assert len(images_out) == 1

    async def test_no_marker_card_media_appended_once(self, monkeypatch):
        monkeypatch.setattr("focus.prompt_chain.load_media", self._mock_load_media)
        char = {"id": "char1", "description": "plain", "personality": "plain"}
        blocks = [
            self._block("d", "char_description", 0),
            self._block("p", "char_personality", 1),
        ]
        images = {"char1": [{"id": "img1", "mime_type": "image/png"}]}
        messages = await assemble_prompt(blocks, [], char, [], {}, images)
        images_out = [
            p for m in messages if isinstance(m.get("content"), list)
            for p in m["content"] if p.get("type") == "image_url"
        ]
        assert len(images_out) == 1


class TestSectionTokens:
    """Section tokens are internal markers and must never reach the provider."""

    def test_strip_section_tokens(self):
        assert strip_section_tokens(f"a{section_token('summary')}b") == "ab"
        assert strip_section_tokens("plain") == "plain"

    async def test_history_macro_stripped_without_section(self):
        messages = await assemble_prompt(
            [], [{"role": "user", "content": "a {{summary}} b"}], {"name": "C"}, [],
            {"summary": section_token("summary")},
        )
        assert messages[0]["content"] == "a  b"

    async def test_history_macro_splices_section(self):
        messages = await assemble_prompt(
            [], [{"role": "user", "content": "a {{summary}} b"}], {"name": "C"}, [],
            {"summary": section_token("summary")},
            summary_sections={"summary": [{"type": "text", "text": "SUM"}]},
        )
        assert messages[0]["content"] == "a SUM b"

    async def test_reasoning_macro_never_leaks_token(self):
        block = {
            "id": "b1", "block_type": "text", "name": "n", "content": "BODY",
            "role": "assistant", "enabled": 1, "position": 0,
            "injection_depth": None, "injection_order": 0,
            "reasoning": "think {{summary}}",
        }
        messages = await assemble_prompt(
            [block], [], {"name": "C"}, [], {"summary": section_token("summary")},
        )
        assert messages[0]["reasoning"].strip() == "think"
        assert "\x00" not in messages[0]["reasoning"]


class TestMacroClock:
    @staticmethod
    def _block(block_id, content, position):
        return {
            "id": block_id, "block_type": "text", "name": block_id, "content": content,
            "role": "system", "enabled": 1, "position": position,
            "injection_depth": None, "injection_order": 0,
        }

    async def test_blocks_use_system_clock_and_messages_use_their_own(self):
        from focus.core.macros import build_base_macros

        macros = build_base_macros({}, at="2025-03-04T08:00:00+00:00")
        messages = await assemble_prompt(
            [self._block("sys", "system {{time}}", 0)],
            [
                {"role": "user", "content": "user {{time}}", "_macro_time": "2025-03-04T09:15:00+00:00"},
                {"role": "assistant", "content": "bot {{date}}", "_macro_time": "2025-03-05T22:30:00+00:00"},
            ],
            {"name": "C"}, [], macros,
        )
        assert [m["content"] for m in messages] == [
            "system 08:00",
            "user 09:15",
            "bot 2025-03-05",
        ]
        assert all("_macro_time" not in m for m in messages)


class TestBlockWhitespace:
    """Block text is authored verbatim; newlines are how blocks are spaced."""

    @staticmethod
    def _block(block_id, content, position, role="system"):
        return {
            "id": block_id, "block_type": "text", "name": block_id, "content": content,
            "role": role, "enabled": 1, "position": position,
            "injection_depth": None, "injection_order": 0,
        }

    async def test_trailing_blank_line_survives_merge(self):
        blocks = [self._block("a", "one\n\n", 0), self._block("b", "two", 1)]
        messages = await assemble_prompt(blocks, [], {"name": "C"}, [], {})
        assert messages[0]["content"] == "one\n\ntwo"

    async def test_single_block_keeps_its_edges(self):
        blocks = [self._block("a", "\nlead and trail\n\n", 0)]
        messages = await assemble_prompt(blocks, [], {"name": "C"}, [], {})
        assert messages[0]["content"] == "\nlead and trail\n\n"

    async def test_whitespace_only_block_makes_no_message(self):
        blocks = [self._block("a", " \n\n ", 0)]
        assert await assemble_prompt(blocks, [], {"name": "C"}, [], {}) == []
