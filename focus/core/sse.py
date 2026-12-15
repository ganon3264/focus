import json


def sse_event(payload: dict) -> str:
    return f"data: {json.dumps(payload)}\n\n"
