"""Long-running jobs: start a command, come back later for its status and output.

Each job runs under a small runner process (`python -m winreach.tools.jobs <dir>`), detached
from the server. The runner writes the output to a file and, at the end, the exit code. So a
job keeps going, and its result is kept, even if the server restarts in the meantime.

Files per job, in ~/.winreach/jobs/<id>/:
  job.json     what to run, where, when started, the runner's process id
  output.log   everything the command printed (output and errors together)
  result.json  exit code and end time, written when the command finishes
"""

from __future__ import annotations

import json
import subprocess
import sys
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

import psutil

from winreach.config import home_dir
from winreach.tools.shell import kill_tree, no_window_flags, shell_argv, spawn_detached


class JobError(Exception):
    pass


def jobs_dir() -> Path:
    return home_dir() / "jobs"


def _now() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _job_path(job_id: str) -> Path:
    if not job_id or any(c in job_id for c in "/\\.:"):
        raise JobError(f"Bad job id: {job_id!r}")
    path = jobs_dir() / job_id
    if not (path / "job.json").exists():
        raise JobError(f"No job {job_id!r}. Use job_list to see jobs.")
    return path


def _read_json(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def start(command: str, cwd: str | None = None, name: str | None = None) -> dict:
    if cwd and not Path(cwd).is_dir():
        raise JobError(f"Folder not found: {cwd}")
    job_id = time.strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:6]
    path = jobs_dir() / job_id
    path.mkdir(parents=True)
    meta = {"id": job_id, "name": name or "", "command": command, "cwd": cwd or "", "started": _now()}
    (path / "job.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")

    runner = spawn_detached(
        [sys.executable, "-m", "winreach.tools.jobs", str(path)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    meta["runner_pid"] = runner.pid
    meta["runner_started"] = psutil.Process(runner.pid).create_time()
    (path / "job.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return status(job_id)


def _runner_alive(meta: dict) -> bool:
    pid = meta.get("runner_pid")
    if not pid:
        return True  # just created, the runner is starting
    try:
        proc = psutil.Process(pid)
        # A reused process id belongs to a different, later process.
        return abs(proc.create_time() - meta.get("runner_started", 0)) < 1 and proc.status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def status(job_id: str) -> dict:
    path = _job_path(job_id)
    meta = _read_json(path / "job.json") or {}
    result = _read_json(path / "result.json")
    log = path / "output.log"
    info = {
        "id": job_id,
        "name": meta.get("name", ""),
        "command": meta.get("command", ""),
        "started": meta.get("started"),
        "output_bytes": log.stat().st_size if log.exists() else 0,
    }
    if result is not None:
        info["state"] = "stopped" if result.get("stopped") else "finished"
        info["exit_code"] = result.get("exit_code")
        info["ended"] = result.get("ended")
    elif _runner_alive(meta):
        info["state"] = "running"
    else:
        info["state"] = "lost"
        info["note"] = "The job ended without recording a result (the PC may have restarted)."
    return info


def output(job_id: str, offset: int = 0, max_bytes: int = 20000) -> dict:
    path = _job_path(job_id) / "output.log"
    if not path.exists():
        return {"id": job_id, "text": "", "next_offset": 0, "size": 0}
    size = path.stat().st_size
    if offset < 0:  # negative: the last |offset| bytes
        offset = max(0, size + offset)
    with path.open("rb") as f:
        f.seek(min(offset, size))
        data = f.read(max(0, max_bytes))
    return {
        "id": job_id,
        "text": data.decode("utf-8", errors="replace"),
        "next_offset": offset + len(data),
        "size": size,
        "more": offset + len(data) < size,
    }


def wait(job_id: str, seconds: float) -> dict:
    deadline = time.monotonic() + max(0.0, seconds)
    while True:
        info = status(job_id)
        if info["state"] != "running" or time.monotonic() >= deadline:
            return info
        time.sleep(0.5)


def stop(job_id: str) -> dict:
    path = _job_path(job_id)
    meta = _read_json(path / "job.json") or {}
    if (path / "result.json").exists():
        return status(job_id)
    if meta.get("runner_pid") and _runner_alive(meta):
        kill_tree(meta["runner_pid"])
    if not (path / "result.json").exists():
        result = {"exit_code": None, "ended": _now(), "stopped": True}
        (path / "result.json").write_text(json.dumps(result), encoding="utf-8")
    return status(job_id)


def list_jobs(limit: int = 20) -> list[dict]:
    root = jobs_dir()
    if not root.exists():
        return []
    ids = sorted((p.name for p in root.iterdir() if (p / "job.json").exists()), reverse=True)
    return [status(i) for i in ids[:limit]]


def remove(job_id: str) -> str:
    path = _job_path(job_id)
    if status(job_id)["state"] == "running":
        raise JobError("The job is still running. Stop it first.")
    for item in path.iterdir():
        item.unlink()
    path.rmdir()
    return f"Removed job {job_id}."


def _run(path: Path) -> int:
    """Runner process: run the job's command, record its output and exit code."""
    meta = json.loads((path / "job.json").read_text(encoding="utf-8"))
    with (path / "output.log").open("wb", buffering=0) as log:
        proc = subprocess.Popen(
            shell_argv(meta["command"], script_dir=path),
            cwd=meta.get("cwd") or None,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            creationflags=no_window_flags(),
        )
        code = proc.wait()
    result = {"exit_code": code, "ended": _now()}
    tmp = path / "result.json.tmp"
    tmp.write_text(json.dumps(result), encoding="utf-8")
    tmp.replace(path / "result.json")
    return code


if __name__ == "__main__":
    raise SystemExit(_run(Path(sys.argv[1])))
