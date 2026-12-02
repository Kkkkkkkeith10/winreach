"""Run one command and wait for it, with a time limit."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import uuid
from pathlib import Path

import psutil

# Make PowerShell write UTF-8 so non-English output survives.
_PS_PREFIX = "[Console]::OutputEncoding = [Text.Encoding]::UTF8; $ProgressPreference = 'SilentlyContinue'; "


# Windows caps a whole command line at 32,767 characters. Longer commands go through a script file.
_INLINE_LIMIT = 8000


def shell_argv(command: str, script_dir: Path | None = None) -> list[str]:
    """The program that runs a command: PowerShell on Windows, sh elsewhere."""
    if os.name != "nt":
        return ["/bin/sh", "-c", command]
    base = ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass"]
    if len(command) <= _INLINE_LIMIT:
        return base + ["-Command", _PS_PREFIX + command]
    folder = script_dir or Path(tempfile.gettempdir())
    folder.mkdir(parents=True, exist_ok=True)
    script = folder / f"winreach-{uuid.uuid4().hex[:8]}.ps1"
    script.write_text(_PS_PREFIX + "\n" + command, encoding="utf-8-sig")  # the BOM tells PowerShell it's UTF-8
    return base + ["-File", str(script)]


def _script_file(argv: list[str]) -> Path | None:
    return Path(argv[-1]) if len(argv) > 1 and argv[-2] == "-File" else None


def no_window_flags() -> int:
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def spawn_detached(argv: list[str], **kwargs) -> subprocess.Popen:
    """Start a process that outlives the one starting it.

    On Windows the starter may sit in a job object that kills its children when it ends
    (some terminals and agent apps do this), so ask to break away from it, and fall back
    if the job doesn't allow that."""
    if os.name != "nt":
        return subprocess.Popen(argv, start_new_session=True, close_fds=True, **kwargs)
    flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW
    try:
        return subprocess.Popen(argv, creationflags=flags | subprocess.CREATE_BREAKAWAY_FROM_JOB, close_fds=True, **kwargs)
    except PermissionError:
        return subprocess.Popen(argv, creationflags=flags, close_fds=True, **kwargs)


def kill_tree(pid: int) -> None:
    try:
        parent = psutil.Process(pid)
    except psutil.NoSuchProcess:
        return
    procs = parent.children(recursive=True) + [parent]
    for proc in procs:
        try:
            proc.kill()
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=5)


def clip(text: str, limit: int) -> str:
    """Keep the start and end of long output, which is where the useful lines usually are."""
    if len(text) <= limit:
        return text
    head = limit // 3
    tail = limit - head
    return f"{text[:head]}\n... [{len(text) - limit} characters cut] ...\n{text[-tail:]}"


def run_command(command: str, cwd: str | None, timeout: int, max_chars: int) -> str:
    start = time.monotonic()
    argv = shell_argv(command)
    try:
        proc = subprocess.Popen(
            argv,
            cwd=cwd or None,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=no_window_flags(),
        )
        timed_out = False
        try:
            out, err = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_tree(proc.pid)
            out, err = proc.communicate()
    finally:
        script = _script_file(argv)
        if script:
            script.unlink(missing_ok=True)
    seconds = time.monotonic() - start

    parts = []
    if timed_out:
        parts.append(f"Stopped after {timeout} s time limit. For longer work use job_start.")
    else:
        parts.append(f"Exit code {proc.returncode} after {seconds:.1f} s.")
    stdout = out.decode("utf-8", errors="replace").rstrip()
    stderr = err.decode("utf-8", errors="replace").rstrip()
    if stdout:
        parts.append("--- output ---\n" + clip(stdout, max_chars))
    if stderr:
        parts.append("--- errors ---\n" + clip(stderr, max_chars // 2))
    return "\n".join(parts)
