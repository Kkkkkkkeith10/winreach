import pytest
from mcp import Client

from winreach import actionlog, config
from winreach.cli import main
from winreach.server import build


@pytest.mark.anyio
async def test_every_call_is_recorded(tmp_path, capsys):
    target = tmp_path / "f.txt"
    async with Client(build(config.Config(key="secret-key"))) as client:
        await client.call_tool("write_file", {"path": str(target), "content": "x" * 5000})
        await client.call_tool("read_file", {"path": str(target), "max_lines": 5})
        await client.call_tool("job_status", {"job_id": "missing"})

    entries = actionlog.recent()
    assert [e["tool"] for e in entries] == ["write_file", "read_file", "job_status"]
    write, read, missing = entries
    assert write["ok"] and write["args"]["content"] == "<5000 characters>"
    assert read["args"] == {"path": str(target), "max_lines": 5}
    assert not missing["ok"] and "No job" in missing["error"]
    assert "secret-key" not in actionlog.path().read_text()

    main(["log", "-n", "2"])
    out = capsys.readouterr().out
    assert "read_file" in out and "ERR job_status" in out and "write_file" not in out


def test_log_rotates(monkeypatch):
    monkeypatch.setattr(actionlog, "MAX_BYTES", 200)
    for i in range(10):
        actionlog.record("t", {"i": i}, True, 0.0)
    assert actionlog.path().with_suffix(".log.1").exists()
    assert actionlog.path().stat().st_size < 400


@pytest.fixture
def anyio_backend():
    return "asyncio"
