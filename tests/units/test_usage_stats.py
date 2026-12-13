from focus.core.usage_stats import summarize_lifetime, summarize_usage


def _row(**overrides):
    row = {
        "provider_type": "openrouter",
        "model_name": "vendor/model",
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "cached_tokens": 0,
        "reasoning_tokens": 0,
        "cost": None,
        "cost_details": None,
    }
    row.update(overrides)
    return row


def test_one_bubble_sums_every_call():
    rows = [
        _row(prompt_tokens=1000, completion_tokens=100, total_tokens=1100, cached_tokens=500),
        _row(
            prompt_tokens=1500, completion_tokens=50, total_tokens=1550,
            cached_tokens=1000, reasoning_tokens=20,
        ),
    ]

    stats = summarize_usage(rows)

    values = {row["label"]: row["value"] for row in stats["stat_rows"]}
    assert values == {
        "Prompt": "2,500",
        "Cached": "60% · 1,500",
        "Completion": "150",
        "Reasoning": "20",
        "Total": "2,650",
    }
    assert [call["label"] for call in stats["calls"]] == ["Call 1", "Call 2"]
    assert stats["calls"][1]["tokens"] == "1,500 → 50"
    assert stats["origin"] == "openrouter · vendor/model"


def test_cost_totals_and_details_sum():
    rows = [
        _row(cost=0.001, cost_details='{"upstream_inference_cost": 0.001}'),
        _row(cost=0.002, cost_details='{"upstream_inference_cost": 0.002, "upstream": "openai"}'),
    ]

    stats = summarize_usage(rows)

    assert stats["cost"] == "$0.003"
    assert [call["cost"] for call in stats["calls"]] == ["$0.001", "$0.002"]
    details = {row["label"]: row["value"] for row in stats["details"]}
    assert details == {"Upstream inference cost": "$0.003", "Upstream": "openai"}


def test_unreported_fields_stay_absent():
    stats = summarize_usage([_row(prompt_tokens=10, completion_tokens=5, total_tokens=15)])

    labels = [row["label"] for row in stats["stat_rows"]]
    assert "Cached" not in labels
    assert "Reasoning" not in labels
    assert stats["cost"] == "—"
    assert stats["calls"][0]["cost"] == "—"
    assert stats["details"] == []


def test_malformed_cost_details_are_ignored():
    stats = summarize_usage([_row(cost_details="{not json")])
    assert stats["details"] == []


def test_null_cost_detail_is_not_the_string_none():
    stats = summarize_usage([_row(cost_details='{"upstream": null}')])
    assert stats["details"] == [{"label": "Upstream", "value": "—"}]


def test_total_falls_back_to_the_halves():
    stats = summarize_usage([_row(prompt_tokens=400, completion_tokens=100)])
    values = {row["label"]: row["value"] for row in stats["stat_rows"]}
    assert values["Total"] == "500"


def test_lifetime_total_falls_back_to_the_halves():
    rows = [{"provider_type": "local", "model_name": "m", "calls": 1,
             "prompt_tokens": 400, "completion_tokens": 100, "total_tokens": 0,
             "cached_tokens": 0, "reasoning_tokens": 0, "cost": None}]

    stats = summarize_lifetime(rows)

    values = {row["label"]: row["value"] for row in stats["stat_rows"]}
    assert values["Total"] == "500"
    assert stats["models"][0]["tokens"] == 500
    assert stats["models"][0]["share_label"] == "100.0%"


def test_lifetime_totals_share_and_cost():
    rows = [
        {"provider_type": "openrouter", "model_name": "a/one", "calls": 3,
         "prompt_tokens": 3000, "completion_tokens": 500, "total_tokens": 3500,
         "cached_tokens": 1000, "reasoning_tokens": 0, "cost": 0.01},
        {"provider_type": "nanogpt", "model_name": "b/two", "calls": 1,
         "prompt_tokens": 1000, "completion_tokens": 500, "total_tokens": 1500,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": 0.005},
    ]

    stats = summarize_lifetime(rows)

    assert stats["cost"] == "$0.01"
    assert stats["calls"] == 4
    values = {row["label"]: row["value"] for row in stats["stat_rows"]}
    assert values["Prompt"] == "4,000"
    assert values["Cached"] == "25% · 1,000"
    assert values["Total"] == "5,000"
    assert [(m["model"], m["share"], m["share_label"]) for m in stats["models"]] == [
        ("one", "70.0", "70.0%"),
        ("two", "30.0", "30.0%"),
    ]


def test_lifetime_collapses_sub_cent_cost_while_a_message_spells_it_out():
    lifetime = summarize_lifetime([{"provider_type": "openrouter", "model_name": "m", "calls": 1,
                                    "prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2,
                                    "cached_tokens": 0, "reasoning_tokens": 0, "cost": 0.0004}])

    assert lifetime["cost"] == "<$0.01"
    assert summarize_usage([_row(cost=0.0004)])["cost"] == "$0.0004"
    assert summarize_usage([_row(cost=0.0001234)])["cost"] == "$0.00012"
    assert summarize_usage([_row(cost=0.0000004)])["cost"] == "<$0.00001"


def test_lifetime_without_usage():
    stats = summarize_lifetime([])
    assert stats["models"] == []
    assert stats["calls"] == 0
    assert stats["cost"] == "—"


def test_lifetime_merges_one_model_served_by_several_providers():
    rows = [
        {"provider_type": "openrouter", "model_name": "google/gemini", "calls": 2,
         "prompt_tokens": 1000, "completion_tokens": 0, "total_tokens": 1000,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": 0.5},
        {"provider_type": "google_aistudio", "model_name": "gemini", "calls": 1,
         "prompt_tokens": 500, "completion_tokens": 0, "total_tokens": 500,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": None},
        {"provider_type": "openrouter", "model_name": "xiaomi/mimo", "calls": 1,
         "prompt_tokens": 400, "completion_tokens": 0, "total_tokens": 400,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": 0.1},
    ]

    stats = summarize_lifetime(rows)

    assert [model["model"] for model in stats["models"]] == ["gemini", "mimo"]
    merged = stats["models"][0]
    assert merged["tokens"] == 1500
    assert merged["calls"] == 3
    assert merged["cost"] == "$0.50"
    assert merged["share_label"] == "78.9%"
    assert [
        (part["provider"], part["tokens_label"], part["share_label"], part["cost"])
        for part in merged["providers"]
    ] == [
        ("openrouter", "1,000", "66.7%", "$0.50"),
        ("google_aistudio", "500", "33.3%", "—"),
    ]


def test_lifetime_orders_models_by_merged_total():
    rows = [
        {"provider_type": "a", "model_name": "big", "calls": 1,
         "prompt_tokens": 100, "completion_tokens": 0, "total_tokens": 100,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": None},
        {"provider_type": "b", "model_name": "small", "calls": 1,
         "prompt_tokens": 90, "completion_tokens": 0, "total_tokens": 90,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": None},
        {"provider_type": "b", "model_name": "big", "calls": 1,
         "prompt_tokens": 80, "completion_tokens": 0, "total_tokens": 80,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": None},
    ]

    stats = summarize_lifetime(rows)

    assert [model["model"] for model in stats["models"]] == ["big", "small"]
    assert stats["models"][0]["tokens"] == 180
    assert [part["provider"] for part in stats["models"][0]["providers"]] == ["a", "b"]


def _sort_rows():
    return [
        {"provider_type": "a", "model_name": "vendor/cheap", "calls": 1,
         "prompt_tokens": 100, "completion_tokens": 900, "total_tokens": 1000,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": 0.01},
        {"provider_type": "b", "model_name": "pricier", "calls": 1,
         "prompt_tokens": 800, "completion_tokens": 0, "total_tokens": 800,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": 5.0},
        {"provider_type": "c", "model_name": "unreported", "calls": 1,
         "prompt_tokens": 500, "completion_tokens": 0, "total_tokens": 500,
         "cached_tokens": 0, "reasoning_tokens": 0, "cost": None},
    ]


def test_lifetime_sorts_by_tokens_by_default():
    models = [m["model"] for m in summarize_lifetime(_sort_rows())["models"]]
    assert models == ["cheap", "pricier", "unreported"]


def test_lifetime_sorts_by_cost_without_reported_cost_last():
    models = [m["model"] for m in summarize_lifetime(_sort_rows(), sort="cost")["models"]]
    assert models == ["pricier", "cheap", "unreported"]
