"""Pure generation accumulator: text, meta and segment structure."""

import json
import uuid
from dataclasses import dataclass, field
from typing import Any

from focus.core.segments import build_segments
from focus.core.tracked_fields import TRACKED_FIELDS, build_full_meta, get_field, merge_delta


@dataclass
class GenAccumulator:
    """Mutable state shared by both stream and non-stream generation paths.

    Tracks accumulated text, meta fields (reasoning, reasoning_details, etc.),
    slice boundaries at tool iterations, and tool-call groups so that
    ``build_segments()`` can reconstruct the iteration-by-iteration rendering.

    When *variant_id* is ``None`` a new UUID is generated automatically.
    Pass an existing variant_id (e.g. during regeneration) so that tool_calls
    and usage records are stored under the same id as the message_variants row.
    """
    text: list[str] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)
    last_checkpoint: float = 0.0
    text_slices: list[int] = field(default_factory=list)
    reasoning_slices: list[int] = field(default_factory=list)
    tool_groups: list[list[dict]] = field(default_factory=list)
    variant_id: str | None = None
    finalized: bool = False

    def __post_init__(self) -> None:
        if self.variant_id is None:
            self.variant_id = str(uuid.uuid4())

    def add_text(self, chunk: str) -> None:
        self.text.append(chunk)

    def add_meta(self, name: str, value: Any) -> None:
        cfg = TRACKED_FIELDS.get(name)
        if cfg is None:
            return
        if cfg["merge"] == "append":
            merge_delta(self.meta.setdefault(name, []), name, value)
        elif cfg["merge"] == "index":
            merge_delta(self.meta.setdefault(name, {}), name, value)

    def get_meta(self, name: str):
        return get_field(self.meta.get(name), name)

    def begin_tool_iteration(self, tool_calls: list) -> list[dict]:
        self.text_slices.append(len(self.text))
        reasoning_list = self.meta.get("reasoning", [])
        self.reasoning_slices.append(len(reasoning_list))
        group = [
            {
                'id': tc.id,
                'type': 'function',
                'function': {'name': tc.name, 'arguments': json.dumps(tc.arguments)},
            }
            for tc in tool_calls
        ]
        self.tool_groups.append(group)
        return group

    def update_tool_result(
        self, call_id: str, result: str, is_error: bool, image_url: str | None = None,
    ) -> None:
        if self.tool_groups:
            for tc in self.tool_groups[-1]:
                if tc['id'] == call_id:
                    tc['result'] = result
                    tc['is_error'] = is_error
                    tc['image_url'] = image_url or None
                    break

    def close_iteration(self) -> None:
        self.text_slices.append(len(self.text))
        reasoning_list = self.meta.get("reasoning", [])
        self.reasoning_slices.append(len(reasoning_list))

    def build_segments(self, snapshot: bool = False) -> list[dict]:
        reasoning_list = self.meta.get("reasoning", [])
        text_slices = self.text_slices
        reasoning_slices = self.reasoning_slices
        if snapshot and self.tool_groups:
            # Mid-stream snapshots have no trailing close slice yet (only
            # finalize_gen calls close_iteration). Synthesize one at the
            # current position so the most recent tool group renders as a
            # boundary instead of being dropped.
            text_slices = text_slices + [len(self.text)]
            reasoning_slices = reasoning_slices + [len(reasoning_list)]
        return build_segments(
            text_slices, reasoning_slices,
            self.text, reasoning_list,
            tool_call_groups=self.tool_groups if self.tool_groups else None,
        )

    def full_text(self) -> str:
        return "".join(self.text)

    def full_variant_meta(self) -> dict:
        return build_full_meta(self.meta)

    @property
    def has_content(self) -> bool:
        return bool(self.full_text() or self.get_meta("reasoning"))
