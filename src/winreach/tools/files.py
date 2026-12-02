"""Read, write, list and transfer files."""

from __future__ import annotations

import base64
import fnmatch
import os
from datetime import datetime
from pathlib import Path


class FileError(Exception):
    pass


def _path(path: str) -> Path:
    if not path:
        raise FileError("A path is required.")
    return Path(os.path.expandvars(os.path.expanduser(path)))


def read_text(path: str, start_line: int = 1, max_lines: int = 400, encoding: str = "utf-8") -> str:
    p = _path(path)
    if not p.is_file():
        raise FileError(f"Not a file: {p}")
    with p.open("r", encoding=encoding, errors="replace") as f:
        lines = f.read().splitlines()
    total = len(lines)
    first = max(1, start_line) if start_line >= 0 else max(1, total + start_line + 1)
    chosen = lines[first - 1 : first - 1 + max_lines]
    last = first + len(chosen) - 1
    header = f"{p}  (lines {first}-{last} of {total})" if chosen else f"{p}  (no lines from {first}; {total} in file)"
    width = len(str(last)) if chosen else 1
    body = "\n".join(f"{n:>{width}}  {line}" for n, line in enumerate(chosen, start=first))
    return header + ("\n" + body if body else "")


def write_text(path: str, content: str, append: bool = False, encoding: str = "utf-8") -> str:
    p = _path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    with p.open("a" if append else "w", encoding=encoding, newline="") as f:
        f.write(content)
    return f"{'Appended to' if append else 'Wrote'} {p} ({p.stat().st_size} bytes now)."


def list_dir(path: str, pattern: str = "*", recursive: bool = False, limit: int = 300) -> str:
    root = _path(path)
    if not root.is_dir():
        raise FileError(f"Not a folder: {root}")
    rows = []
    walker = root.rglob("*") if recursive else root.iterdir()
    count = 0
    for item in walker:
        if not fnmatch.fnmatch(item.name.lower(), pattern.lower()):
            continue
        count += 1
        if len(rows) >= limit:
            continue
        try:
            st = item.stat()
        except OSError:
            continue
        is_dir = item.is_dir()
        name = str(item.relative_to(root)) + (os.sep if is_dir else "")
        rows.append((not is_dir, name.lower(), is_dir, st, name))
    rows.sort()
    lines = []
    for _, _, is_dir, st, name in rows:
        when = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
        size = "" if is_dir else _human(st.st_size)
        lines.append(f"{'dir ' if is_dir else 'file'}  {when}  {size:>9}  {name}")
    more = f"\n... and {count - limit} more (raise limit or narrow pattern)" if count > limit else ""
    return f"{root}  ({count} matching)\n" + "\n".join(lines) + more


def download(path: str, max_bytes: int = 8_000_000) -> dict:
    p = _path(path)
    if not p.is_file():
        raise FileError(f"Not a file: {p}")
    size = p.stat().st_size
    if size > max_bytes:
        raise FileError(f"{p} is {_human(size)}, over the {_human(max_bytes)} limit. Raise max_bytes or split it.")
    return {"path": str(p), "size": size, "base64": base64.b64encode(p.read_bytes()).decode()}


def upload(path: str, base64_data: str, overwrite: bool = False) -> str:
    p = _path(path)
    if p.exists() and not overwrite:
        raise FileError(f"{p} exists. Pass overwrite=true to replace it.")
    try:
        data = base64.b64decode(base64_data, validate=True)
    except ValueError as e:
        raise FileError(f"Not valid base64: {e}") from None
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
    return f"Wrote {p} ({_human(len(data))})."


def _human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n} B"
