from __future__ import annotations
from typing import Any
from .common import now

SCHEMA = "astraheal.agent-handoff/v1"

def handoff(kind: str, payload: dict[str, Any], **meta: Any) -> dict[str, Any]:
    return {"schema": SCHEMA, "kind": kind, "created_at": now(), **meta, "payload": payload}

def unwrap(data: dict[str, Any], expected_kind: str = "") -> dict[str, Any]:
    if data.get("schema") == SCHEMA and isinstance(data.get("payload"), dict):
        if expected_kind and data.get("kind") != expected_kind:
            raise ValueError(f"Expected {expected_kind}, got {data.get('kind')}")
        return data["payload"]
    return data
