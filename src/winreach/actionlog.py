"""A record of every tool call, so you can see afterwards what the assistant did on this PC.

One JSON object per line in ~/.winreach/actions.log:
  {"time": "...", "tool": "type_text", "args": {"text": "hello"}, "ok": true, "seconds": 0.12}
Long values (file contents, uploads) are replaced by their length. The key is never logged.
"""

from __future__ import annotations

import json
import threading
from datetime import datetime, timezone
from pathlib import Path

from winreach.config import home_dir

MAX_VALUE = 300
MAX_BYTES = 5_000_000
_lock = threading.Lock()


def path() -> Path:
    return home_dir() / "actions.log"


def _short(value):
    if isinstance(value, str) and len(value) > MAX_VALUE:
        return f"<{len(value)} characters>"
    return value


def record(tool: str, args: dict, ok: bool, seconds: float, error: str | None = None) -> None:
    entry = {
        "time": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "tool": tool,
        "args": {k: _short(v) for k, v in args.items()},
        "ok": ok,
        "seconds": round(seconds, 3),
    }
    if error:
        entry["error"] = error[:MAX_VALUE]
    line = json.dumps(entry, ensure_ascii=False) + "\n"
    p = path()
    with _lock:
        p.parent.mkdir(parents=True, exist_ok=True)
        if p.exists() and p.stat().st_size > MAX_BYTES:
            p.replace(p.with_suffix(".log.1"))
        with p.open("a", encoding="utf-8") as f:
            f.write(line)


def recent(count: int = 30) -> list[dict]:
    p = path()
    if not p.exists():
        return []
    lines = p.read_text(encoding="utf-8", errors="replace").splitlines()[-count:]
    out = []
    for line in lines:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out
