"""Tests for the chat/message.html template reasoning button.

Verifies that the server-rendered "Reasoning" button carries the
`data-ui="reasoning-toggle-btn"` hook so the client-side
`syncReasoningButtons` helper can find it without depending on a class
name (it must be hidden while a new stream is in progress and shown only
once `details.reasoning` is in the content).
"""

import os
from pathlib import Path

import pytest
from jinja2 import Environment, FileSystemLoader, StrictUndefined

from tests.helpers import parse_html

TEMPLATES_DIR = Path("templates").resolve()
PARTIALS_DIR = Path("partials").resolve()

loader = FileSystemLoader([str(TEMPLATES_DIR), str(PARTIALS_DIR)])
env = Environment(loader=loader, undefined=StrictUndefined)


def _render_message(message=None, **overrides):
    """Render chat/message.html with a minimal, well-formed message dict."""
    base = {
        "id": "m1",
        "role": "assistant",
        "position": 1,
        "active_index": 0,
        "variant_count": 1,
        "content": "Hello world",
        "model_name": "test-model",
        "created_at": "2024-01-01T00:00:00+00:00",
        "attachments": [],
    }
    if message:
        base.update(message)
    base.update(overrides)

    character = {"name": "Assistant", "image_path": None}
    persona = {"name": "User", "avatar_path": None}

    template = env.get_template("chat/message.html")
    return template.render(
        message=base,
        character=character,
        persona=persona,
        is_latest=True,
        msg_index=1,
        chat_id="c1",
    )


def _reasoning_button(html: str):
    """The reasoning toggle element, or None when the message has none."""
    return parse_html(html).find(**{"data-ui": "reasoning-toggle-btn"})


def _message_content(html: str):
    return parse_html(html).find(**{"data-ui": "message-content"})


REASONING_SEGMENTS = [
    {"type": "reasoning", "index": 0, "html": "think"},
    {"type": "text", "content": "answer"},
]


def test_reasoning_button_present_when_message_has_reasoning():
    """Server should render the button when a reasoning block is on the page."""
    html = _render_message({"reasoning": "hidden reasoning", "segments": REASONING_SEGMENTS})
    assert _reasoning_button(html), "Expected reasoning button to be rendered"


def test_reasoning_button_absent_when_no_reasoning():
    """No button when content has no <think> tags."""
    html = _render_message({"content": "plain text response"})
    assert _reasoning_button(html) is None


def test_reasoning_button_lives_on_the_rail():
    """The pre-answer reasoning block has no head of its own — the rail's toggle
    controls it, so the block leaves nothing behind while it is collapsed."""
    tree = parse_html(_render_message({"reasoning": "hidden", "segments": REASONING_SEGMENTS}))
    rail = tree.find(**{"data-ui": "message-rail"})
    meta = rail.find(**{"data-ui": "message-meta"})
    assert meta.find(**{"data-ui": "reasoning-toggle-btn"}), "the toggle belongs to the rail's meta line"


def test_reasoning_button_absent_for_user_messages():
    """User messages never show the reasoning button."""
    html = _render_message({"role": "user", "reasoning": "hidden"})
    assert _reasoning_button(html) is None


def test_empty_segments_do_not_resurrect_raw_content():
    """A display regex can strip every segment; an empty segment list must not
    fall back to the unfiltered raw content."""
    tree = parse_html(_render_message({"content": "<think>secret</think>", "segments": []}))
    assert tree.find(**{"data-ui": "message-content"}) is None
    assert tree.find(**{"data-ui": "message-body"}).content.strip() == ""


def test_missing_segments_still_fall_back_to_raw_content():
    """Legacy messages with no computed segments keep the raw-content path."""
    content = _message_content(_render_message({"content": "legacy text"}))
    assert content and content.content.strip() == "legacy text"


def test_first_reasoning_block_has_no_head():
    """Index-0 reasoning is a headless panel: only its body, hidden until the
    rail's toggle opens it — no strip, no toggle of its own."""
    tree = parse_html(_render_message({"reasoning": "hidden", "segments": REASONING_SEGMENTS}))
    block = tree.find(**{"data-ui": "reasoning-block", "data-think-id": "0"})
    assert block, "the first reasoning block must be rendered"
    assert block.find("summary") is None, block
    assert block.find(**{"data-ui": "reasoning-toggle-btn"}) is None, block
    assert "hidden" in block.find(**{"data-ui": "reasoning-content"}).classes, block


class _Ext:
    def __init__(self, name, description, roles, triggers=None, icon=""):
        self.name = name
        self.description = description
        self.roles = roles
        self.triggers = triggers if triggers is not None else ["manual"]
        self.icon = icon


def _render_with_extensions(enabled_extensions, role="assistant"):
    return env.get_template("chat/message.html").render(
        message={
            "id": "m1", "role": role, "position": 1, "active_index": 0,
            "variant_count": 1, "content": "Hello", "model_name": "m",
            "created_at": "2024-01-01T00:00:00+00:00", "attachments": [],
        },
        character={"name": "Assistant", "image_path": None},
        persona={"name": "User", "avatar_path": None},
        is_latest=True, msg_index=1, chat_id="c1",
        enabled_extensions=enabled_extensions,
    )


def _extension_button(html: str):
    return parse_html(html).find(**{"data-action": "actionRunExtension"})


def test_extension_button_rendered_for_matching_role():
    html = _render_with_extensions([_Ext("caps_rewrite", "Rewrite it", ["assistant"])])
    button = _extension_button(html)
    assert button, "an enabled manual extension must get a toolbar button"
    assert button.get("data-ext-name") == "caps_rewrite"
    assert button.get("aria-label") == "Rewrite it"


def test_extension_button_absent_for_nonmatching_role():
    html = _render_with_extensions([_Ext("tts", "Read aloud", ["user"])], role="assistant")
    assert _extension_button(html) is None


def test_extension_button_absent_when_none_enabled():
    html = _render_with_extensions([])
    assert _extension_button(html) is None


def test_extension_button_absent_for_non_manual_trigger():
    # An extension that only auto-runs (e.g. on generation_end) has no toolbar button.
    html = _render_with_extensions([_Ext("auto_rewrite", "Rewrite", ["assistant"], triggers=["generation_end"])])
    assert _extension_button(html) is None


def test_extension_uses_custom_icon():
    icon = "<svg viewBox='0 0 24 24'><path d='M0 0'/></svg>"
    html = _render_with_extensions([_Ext("tts", "Read aloud", ["assistant"], icon=icon)])
    button = _extension_button(html)
    assert len(button.children) == 1, f"the glyph must be the button's only child: {button}"
    glyph = button.children[0]
    assert glyph.tag == "span" and "ext-icon" in glyph.classes, glyph
    assert glyph.find("svg") is not None, "the custom SVG must sit inside the sized span"


MESSAGE_TEMPLATES_FIXTURE = Path("tests/frontend/fixtures/message-templates.html")


def test_message_templates_fixture_is_current():
    """The JS tests clone these templates from a checked-in fixture, so the
    fixture is the generated side of this pair: regenerate it with
    ``FOCUS_UPDATE_FIXTURES=1`` after changing a message macro."""
    rendered = env.get_template("chat/message-templates.html").render().strip()
    if os.environ.get("FOCUS_UPDATE_FIXTURES"):
        MESSAGE_TEMPLATES_FIXTURE.write_text(rendered + "\n")
        pytest.skip("regenerated the message-templates fixture")
    assert MESSAGE_TEMPLATES_FIXTURE.exists(), "message templates fixture is missing"
    assert rendered == MESSAGE_TEMPLATES_FIXTURE.read_text().strip(), (
        "fixtures/message-templates.html is stale — regenerate it with "
        "FOCUS_UPDATE_FIXTURES=1 pytest tests/frontend/test_message_template.py"
    )


TOOL_SEGMENTS = [
    {"type": "reasoning", "index": 0, "html": "pre-answer"},
    {"type": "text", "content": "before"},
    {
        "type": "tool_boundary",
        "tool_calls": [{
            "id": "c1", "function": {"name": "read_file", "arguments": '{"path":"a.txt"}'},
            "result": "A", "image_data": None, "image_url": None,
        }],
    },
    {"type": "reasoning", "index": 1, "html": "after first tool"},
    {
        "type": "tool_boundary",
        "tool_calls": [{
            "id": "c2", "function": {"name": "grep", "arguments": '{"pattern":"x"}'},
            "result": "B", "image_data": None, "image_url": None,
        }],
    },
    {"type": "text", "content": "after"},
]


def test_tool_runs_group_into_one_strip_and_card_stack():
    html = _render_message({"segments": TOOL_SEGMENTS})
    tree = parse_html(html)
    body = tree.find(**{"data-ui": "message-body"})
    groups = body.find_all(**{"data-ui": "tool-group"})
    assert len(groups) == 1, "contiguous tool calls and post-tool reasoning share one group"
    group = groups[0]

    chips = group.find(**{"data-ui": "tool-strip"}).find_all(**{"data-ui": "tool-chip"})
    assert [c.get("data-tool-index") for c in chips] == ["0", "1", "2"]

    cards = group.find(**{"data-ui": "tool-cards"}).find_all(**{"data-ui": "tool-card"})
    assert [c.get("data-tool-index") for c in cards] == ["0", "1", "2"]
    assert all("hidden" in c.classes for c in cards), "cards start collapsed"
    assert cards[0].get("data-call-id") == "c1"
    assert cards[1].get("data-think-id") == "1"
    assert cards[2].get("data-call-id") == "c2"
    assert "A" in cards[0].content and "B" in cards[2].content

    footer = group.find(**{"data-ui": "tool-footer"})
    assert footer is not None and "hidden" in footer.classes, \
        "the remaining-cards rail waits hidden until a card opens"
    top_close = group.find(**{"data-ui": "tool-strip"}).find(**{"data-ui": "tool-collapse-all"})
    assert top_close is not None and "hidden" in top_close.classes, \
        "the strip carries a hidden close-all until a card opens"
    assert footer.find(**{"data-ui": "tool-collapse-all"}) is not None, \
        "the footer carries its own close-all"

    assert group.find(**{"data-ui": "message-content"}) is None, "prose stays outside the tool group"
    assert tree.find(**{"data-ui": "reasoning-block", "data-think-id": "0"}), \
        "pre-answer reasoning stays on its own and out of the strip"


def test_reasoning_without_tools_stays_a_standalone_block():
    html = _render_message({"segments": [
        {"type": "text", "content": "hello"},
        {"type": "reasoning", "index": 1, "html": "later thought"},
    ]})
    tree = parse_html(html)
    assert tree.find(**{"data-ui": "tool-group"}) is None
    block = tree.find(**{"data-ui": "reasoning-block", "data-think-id": "1"})
    assert block is not None and block.tag == "details"
