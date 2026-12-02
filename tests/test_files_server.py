import base64
import json
import os

import pytest
from mcp import Client

from winreach import config
from winreach.server import build
from winreach.tools import files


def test_write_read_with_line_numbers(tmp_path):
    p = tmp_path / "sub" / "a.txt"
    files.write_text(str(p), "one\ntwo\nthree\n")
    out = files.read_text(str(p), 2, 1)
    assert "lines 2-2 of 3" in out and "two" in out and "one" not in out.split("\n", 1)[1]
    assert "three" in files.read_text(str(p), -1)


def test_append(tmp_path):
    p = tmp_path / "a.txt"
    files.write_text(str(p), "a")
    files.write_text(str(p), "b", append=True)
    assert p.read_text() == "ab"


def test_list_dir_folders_first_and_pattern(tmp_path):
    (tmp_path / "z.log").write_text("x")
    (tmp_path / "a.txt").write_text("x")
    (tmp_path / "dir1").mkdir()
    out = files.list_dir(str(tmp_path))
    lines = out.splitlines()[1:]
    assert lines[0].startswith("dir ") and "dir1" in lines[0]
    assert "(1 matching)" in files.list_dir(str(tmp_path), "*.LOG")


def test_upload_download_round_trip(tmp_path):
    data = bytes(range(256))
    p = tmp_path / "bin.dat"
    files.upload(str(p), base64.b64encode(data).decode())
    assert base64.b64decode(files.download(str(p))["base64"]) == data
    with pytest.raises(files.FileError):
        files.upload(str(p), "AAAA")  # exists
    with pytest.raises(files.FileError):
        files.upload(str(tmp_path / "x"), "not base64!")
    with pytest.raises(files.FileError):
        files.download(str(p), max_bytes=10)


def test_missing_paths(tmp_path):
    with pytest.raises(files.FileError):
        files.read_text(str(tmp_path / "nope"))
    with pytest.raises(files.FileError):
        files.list_dir(str(tmp_path / "nope"))


CORE_TOOLS = {
    "system_info", "run_command", "list_processes", "kill_process",
    "job_start", "job_status", "job_wait", "job_output", "job_stop", "job_list", "job_remove",
    "read_file", "write_file", "list_dir", "download_file", "upload_file",
}


@pytest.mark.anyio
async def test_server_tools_end_to_end(tmp_path):
    server = build(config.Config(key="k"))
    async with Client(server) as client:
        names = {t.name for t in (await client.list_tools()).tools}
        assert CORE_TOOLS <= names
        if os.name != "nt":
            assert "click" not in names

        r = await client.call_tool("write_file", {"path": str(tmp_path / "f.txt"), "content": "hi"})
        assert not r.is_error
        r = await client.call_tool("read_file", {"path": str(tmp_path / "f.txt")})
        assert "hi" in r.content[0].text

        r = await client.call_tool("read_file", {"path": str(tmp_path / "missing.txt")})
        assert r.is_error and "Not a file" in r.content[0].text

        r = await client.call_tool("job_status", {"job_id": "nope"})
        assert r.is_error and "No job" in r.content[0].text

        r = await client.call_tool("system_info", {})
        assert "memory" in json.loads(r.content[0].text)


@pytest.mark.anyio
async def test_desktop_tools_can_be_turned_off():
    async with Client(build(config.Config(key="k", allow_desktop=False))) as client:
        names = {t.name for t in (await client.list_tools()).tools}
    assert CORE_TOOLS <= names
    assert not names & {"screenshot", "click", "type_text", "press_keys", "list_windows"}


@pytest.fixture
def anyio_backend():
    return "asyncio"
