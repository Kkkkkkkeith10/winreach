import os
import sys
import time

import pytest

from winreach.tools import jobs, shell

WINDOWS = os.name == "nt"
ECHO = "Write-Output" if WINDOWS else "echo"
SLEEP = "Start-Sleep -Seconds" if WINDOWS else "sleep"
FAIL = "exit 3"


def test_command_output_and_exit_code():
    out = shell.run_command(f"{ECHO} hello", None, 20, 5000)
    assert "Exit code 0" in out and "hello" in out


def test_command_exit_code_nonzero():
    assert "Exit code 3" in shell.run_command(FAIL, None, 20, 5000)


def test_command_time_limit_stops_it():
    start = time.monotonic()
    out = shell.run_command(f"{SLEEP} 30", None, 1, 5000)
    assert "time limit" in out and time.monotonic() - start < 15


def test_command_non_ascii_output():
    out = shell.run_command(f"{ECHO} 你好", None, 20, 5000)
    assert "你好" in out


def test_very_long_command():
    """Longer than Windows' 32,767-character command line limit."""
    word = "x" * 40000
    out = shell.run_command(f"{ECHO} {word}", None, 30, 100000)
    assert "Exit code 0" in out and word in out


def test_long_job_command():
    word = "y" * 40000
    info = jobs.start(f"{ECHO} {word}")
    assert _wait_done(info["id"])["exit_code"] == 0
    assert word in jobs.output(info["id"], 0, 100000)["text"]


def test_clip_keeps_both_ends():
    text = "A" * 100 + "B" * 100
    clipped = shell.clip(text, 60)
    assert clipped.startswith("A") and clipped.endswith("B") and "cut" in clipped


def _wait_done(job_id, seconds=20):
    info = jobs.wait(job_id, seconds)
    assert info["state"] != "running", info
    return info


def test_job_runs_and_records_exit_code():
    info = jobs.start(f"{ECHO} first; {ECHO} second; {FAIL}", name="demo")
    assert info["state"] == "running" and info["name"] == "demo"
    done = _wait_done(info["id"])
    assert done["state"] == "finished" and done["exit_code"] == 3
    text = jobs.output(info["id"])["text"]
    assert "first" in text and "second" in text


def test_job_output_paging_and_tail():
    info = jobs.start(f"{ECHO} 0123456789")
    _wait_done(info["id"])
    part = jobs.output(info["id"], 0, 4)
    assert part["text"] == "0123" and part["more"]
    rest = jobs.output(info["id"], part["next_offset"], 1000)
    assert rest["text"].startswith("456789") and not rest["more"]
    assert "789" in jobs.output(info["id"], -6)["text"]


def test_job_stop():
    info = jobs.start(f"{SLEEP} 60")
    time.sleep(1)
    stopped = jobs.stop(info["id"])
    assert stopped["state"] == "stopped"
    assert jobs.status(info["id"])["state"] == "stopped"


def test_job_survives_server_view_reset():
    """Status comes from files, so a restarted server still sees the job."""
    info = jobs.start(f"{ECHO} kept")
    _wait_done(info["id"])
    ids = [j["id"] for j in jobs.list_jobs()]
    assert info["id"] in ids


def test_job_remove_and_bad_ids():
    info = jobs.start(f"{ECHO} x")
    _wait_done(info["id"])
    jobs.remove(info["id"])
    with pytest.raises(jobs.JobError):
        jobs.status(info["id"])
    for bad in ["", "..", "a/b", "a\\b", "nope"]:
        with pytest.raises(jobs.JobError):
            jobs.status(bad)


def test_job_cwd_must_exist(tmp_path):
    with pytest.raises(jobs.JobError):
        jobs.start(f"{ECHO} x", cwd=str(tmp_path / "missing"))


def test_job_runs_in_cwd(tmp_path):
    cmd = "(Get-Location).Path" if WINDOWS else "pwd"
    info = jobs.start(cmd, cwd=str(tmp_path))
    _wait_done(info["id"])
    assert tmp_path.name in jobs.output(info["id"])["text"]


@pytest.mark.skipif(sys.platform == "win32", reason="checks POSIX session detach")
def test_runner_is_detached():
    info = jobs.start(f"{SLEEP} 5")
    meta = (jobs.jobs_dir() / info["id"] / "job.json").read_text()
    pid = __import__("json").loads(meta)["runner_pid"]
    assert os.getsid(pid) == pid
    jobs.stop(info["id"])
