"""The real HTTP server, started on localhost: key check and tool calls over the network."""

import socket
import threading
import time

import httpx2
import pytest
import uvicorn
from mcp import Client
from mcp.client.streamable_http import streamable_http_client

from winreach import config
from winreach.server import http_app

KEY = "test-key-123"


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def running_server():
    cfg = config.Config(host="127.0.0.1", port=_free_port(), key=KEY)
    app, host = http_app(cfg)
    server = uvicorn.Server(uvicorn.Config(app, host=host, port=cfg.port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    for _ in range(100):
        if server.started:
            break
        time.sleep(0.05)
    yield f"http://127.0.0.1:{cfg.port}/mcp"
    server.should_exit = True
    thread.join(5)


def test_refuses_to_start_without_key():
    with pytest.raises(RuntimeError, match="key"):
        http_app(config.Config(key=""))


@pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer nope"}])
def test_rejects_requests_without_the_key(running_server, headers):
    r = httpx2.post(running_server, headers=headers, json={})
    assert r.status_code == 401


@pytest.mark.anyio
async def test_tool_call_over_http(running_server):
    async with httpx2.AsyncClient(headers={"Authorization": f"Bearer {KEY}"}) as http:
        async with Client(streamable_http_client(running_server, http_client=http)) as client:
            r = await client.call_tool("run_command", {"command": "echo over-http" if not _win() else "Write-Output over-http"})
            assert not r.is_error and "over-http" in r.content[0].text


def _win():
    import os

    return os.name == "nt"


@pytest.fixture
def anyio_backend():
    return "asyncio"
