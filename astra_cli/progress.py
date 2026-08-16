from __future__ import annotations

import os
import sys
import threading
from datetime import datetime

_LOCK = threading.Lock()
_LAST = ""


def enabled() -> bool:
    return str(os.getenv("ASTRAHEAL_PROGRESS", "1")).strip().lower() not in {"0", "false", "no", "off"}


def progress(stage: str, message: str, percent: int | None = None, *, force: bool = False) -> None:
    """Emit one concise, flush-safe operator progress line.

    This channel is intentionally human-readable and never includes raw Codex JSON,
    secrets, DOM dumps, framework metadata, or Playwright traces.
    """
    global _LAST
    if not enabled():
        return
    stage = str(stage or "Codegen").strip()
    message = " ".join(str(message or "").split())
    marker = f"{stage}|{percent}|{message}"
    with _LOCK:
        if not force and marker == _LAST:
            return
        _LAST = marker
        stamp = datetime.now().strftime("%H:%M:%S")
        pct = f" {max(0, min(100, int(percent)))}%" if percent is not None else ""
        print(f"[{stamp}] [AstraHeal{pct}] {stage}: {message}", file=sys.stdout, flush=True)
