"""Readout for one message's provider usage.

A message is one bubble in the chat, but with tools enabled the provider was
called once per round and ``generation_usage`` stores a row per call. The
bubble's figures are sums over those rows; the per-call rows stay available for
the breakdown. Cost fields are whatever the upstream chose to report — most
providers report none, so absence is rendered as an em dash, never as zero.
"""

from __future__ import annotations

import json

_TOKEN_ROWS = (
    ("prompt_tokens", "Prompt"),
    ("cached_tokens", "Cached"),
    ("completion_tokens", "Completion"),
    ("reasoning_tokens", "Reasoning"),
    ("total_tokens", "Total"),
)


def _sub_cent(amount: float) -> str:
    text = f"{amount:.5f}".rstrip("0")
    whole, _, frac = text.partition(".")
    if not frac:
        return "<$0.00001"
    return f"${whole}.{frac.ljust(2, '0')}"


def _money(value, precise: bool = False) -> str | None:
    """Cents only; anything below a cent is stated, not rounded to zero.

    `precise` is the message popup, which spells a sub-cent amount out rather
    than collapsing it to "<$0.01" the way lifetime totals do.
    """
    if isinstance(value, bool) or value is None:
        return None
    try:
        amount = float(value)
    except (TypeError, ValueError):
        return None
    if amount == 0:
        return "$0"
    if precise and amount < 0.01:
        return _sub_cent(amount)
    if amount < 0.005:
        return "<$0.01"
    return f"${amount:.2f}"


def _parse_details(raw) -> dict:
    try:
        details = json.loads(raw) if isinstance(raw, str) else raw
    except (TypeError, ValueError):
        return {}
    return details if isinstance(details, dict) else {}


def _detail_value(value) -> str:
    if value is None:
        return "—"
    if isinstance(value, bool):
        return "yes" if value else "no"
    if isinstance(value, (int, float)):
        return _money(value, precise=True)
    if isinstance(value, (dict, list)):
        return json.dumps(value, separators=(",", ":"))
    return str(value)


def _detail_rows(details: dict) -> list[dict]:
    return [
        {"label": key.replace("_", " ").capitalize(), "value": _detail_value(value)}
        for key, value in details.items()
    ]


def _stat_rows(totals: dict) -> list[dict]:
    prompt = totals["prompt_tokens"]
    cached = totals["cached_tokens"]
    # A provider that reports no total still reports its halves; the total row
    # must not read zero above two non-zero ones.
    total = totals["total_tokens"] or prompt + totals["completion_tokens"]
    rows = []
    for key, label in _TOKEN_ROWS:
        if key in ("cached_tokens", "reasoning_tokens") and not totals[key]:
            continue
        value = f"{(total if key == 'total_tokens' else totals[key]):,}"
        if key == "cached_tokens" and prompt:
            value = f"{cached / prompt * 100:.0f}% · {value}"
        rows.append({"label": label, "value": value})
    return rows


def summarize_usage(rows: list[dict]) -> dict:
    totals = {key: 0 for key, _ in _TOKEN_ROWS}
    calls: list[dict] = []
    details: dict = {}
    cost = None
    model = ""
    provider_type = ""

    for index, row in enumerate(rows):
        for key in totals:
            totals[key] += int(row.get(key) or 0)

        for key, value in _parse_details(row.get("cost_details")).items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                details[key] = details.get(key, 0) + value
            else:
                details.setdefault(key, value)

        if row.get("cost") is not None:
            cost = (cost or 0.0) + float(row["cost"])

        model = row.get("model_name") or model
        provider_type = row.get("provider_type") or provider_type
        calls.append({
            "label": f"Call {index + 1}",
            "model": row.get("model_name") or "",
            "tokens": f"{int(row.get('prompt_tokens') or 0):,} → {int(row.get('completion_tokens') or 0):,}",
            "cost": _money(row.get("cost"), precise=True) or "—",
        })

    return {
        "calls": calls,
        "stat_rows": _stat_rows(totals),
        "details": _detail_rows(details),
        "cost": _money(cost, precise=True) or "—",
        "origin": " · ".join(part for part in (provider_type, model) if part),
    }


def _model_label(name: str) -> str:
    """The model's own id: providers namespace one model differently.

    OpenRouter and the like store ``vendor/model`` while a native API stores
    just ``model``, so the group key is the tail. That is also the label the row
    shows, which keeps the grouping order from deciding the spelling.
    """
    return name.rsplit("/", 1)[-1]


def summarize_lifetime(rows: list[dict], sort: str = "tokens") -> dict:
    """All-time totals grouped per model, from one row per provider/model.

    A model served by several providers is one row: the providers become the
    shaded segments of its bar, in descending token order. The bar's overall
    width is the model's share of the all-time token total and a segment's width
    is its share of the model. The bar's shading is positional and lives in the
    stylesheet, so the list is emitted widest first. `cost` only ever covers
    providers that report it.

    *sort* is ``tokens`` or ``cost``, which sinks a model that reports no cost
    below the ones that do.
    """
    totals = {key: 0 for key, _ in _TOKEN_ROWS}
    grouped: dict[str, dict] = {}
    calls = 0
    cost = None

    for row in rows:
        for key in totals:
            totals[key] += int(row.get(key) or 0)
        tokens = int(row.get("total_tokens") or 0) or (
            int(row.get("prompt_tokens") or 0) + int(row.get("completion_tokens") or 0)
        )
        row_calls = int(row.get("calls") or 0)
        row_cost = row.get("cost")
        calls += row_calls
        if row_cost is not None:
            cost = (cost or 0.0) + float(row_cost)

        provider = row.get("provider_type") or ""
        label = _model_label(row.get("model_name") or "")
        model = grouped.setdefault(label, {
            "model": label,
            "tokens": 0,
            "calls": 0,
            "cost": None,
            "providers": [],
        })
        model["tokens"] += tokens
        model["calls"] += row_calls
        if row_cost is not None:
            model["cost"] = (model["cost"] or 0.0) + float(row_cost)
        model["providers"].append({
            "provider": provider,
            "tokens": tokens,
            "tokens_label": f"{tokens:,}",
            "calls": row_calls,
            "cost": _money(row_cost) or "—",
        })

    models = list(grouped.values())
    if sort == "cost":
        models.sort(
            key=lambda model: (model["cost"] is None, -(model["cost"] or 0.0), model["model"])
        )
    else:
        models.sort(key=lambda model: (-model["tokens"], model["model"]))

    grand = sum(model["tokens"] for model in models)
    for model in models:
        model["tokens_label"] = f"{model['tokens']:,}"
        share = model["tokens"] / grand * 100 if grand else 0.0
        model["share"] = f"{share:.1f}"
        model["share_label"] = f"{share:.1f}%"
        model["cost"] = _money(model["cost"]) or "—"
        model["providers"].sort(key=lambda part: -part["tokens"])
        for part in model["providers"]:
            part_share = part["tokens"] / model["tokens"] * 100 if model["tokens"] else 0.0
            part["share_label"] = f"{part_share:.1f}%"

    return {
        "models": models,
        "stat_rows": _stat_rows(totals),
        "cost": _money(cost) or "—",
        "calls": calls,
    }
