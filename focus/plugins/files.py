from __future__ import annotations

import base64
from dataclasses import dataclass

from focus.plugins import PluginFile


@dataclass
class DecodedPluginFile:
    file: PluginFile
    data: bytes
    payload: dict


def decode_plugin_file(file: PluginFile) -> DecodedPluginFile | None:
    try:
        data = base64.b64decode(file.data, validate=True)
    except Exception:
        return None
    return DecodedPluginFile(
        file=file,
        data=data,
        payload={
            "name": file.name,
            "mime": file.mime,
            "data": file.data,
            "length": len(data),
        },
    )
