"""Invariants between the provider registry, the UI schema and the adapters."""

import pytest

from focus.providers.profile import Capabilities
from focus.providers.registry import get_provider_class, registered_types
from focus.providers.schema import provider_schema, provider_type_options

PIPELINE_CONTROLS = {
    "include_reasoning", "preserve_thinking", "reasoning_effort",
    "thinking_budget", "send_reasoning_history", "echo_upstream_body",
}


def _entry(ptype: str) -> dict:
    return provider_schema()["types"][ptype]


def test_every_registered_type_is_declared():
    declared = set(provider_schema()["types"])
    assert declared == set(registered_types())


def test_provider_type_options_cover_the_registry():
    values = [opt["value"] for opt in provider_type_options()]
    assert set(values) == set(registered_types())
    assert len(values) == len(set(values))


def test_capability_filtered_never_carries_pipeline_controls():
    for ptype in registered_types():
        filtered = set(_entry(ptype)["capabilityFiltered"])
        assert not (filtered & PIPELINE_CONTROLS), f"{ptype} filters a pipeline control"


@pytest.mark.parametrize("ptype", registered_types())
def test_adapter_class_agrees_with_its_profile(ptype):
    cls = get_provider_class(ptype)
    caps = _entry(ptype)["capabilities"]
    assert cls.type == ptype
    assert isinstance(cls.profile.caps, Capabilities)
    for attr in ("supports_tools", "supports_prefill", "echoes_prefill"):
        assert getattr(cls, attr) == getattr(cls.profile.caps, attr), f"{ptype}.{attr}"
        assert caps[attr] == getattr(cls.profile.caps, attr), f"schema {ptype}.{attr}"
