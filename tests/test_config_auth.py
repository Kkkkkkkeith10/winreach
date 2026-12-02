import os

import pytest
from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from winreach import config
from winreach.auth import RequireKey


def test_settings_round_trip():
    cfg = config.Config(host="tailscale", port=9000, key='k"ey\\x', allow_desktop=False, shell_timeout_max=30)
    path = config.save(cfg)
    loaded = config.load()
    assert (loaded.host, loaded.port, loaded.key, loaded.allow_desktop, loaded.shell_timeout_max) == (
        "tailscale", 9000, 'k"ey\\x', False, 30
    )
    if os.name != "nt":
        assert path.stat().st_mode & 0o077 == 0  # owner only


def test_missing_settings_are_safe_defaults():
    cfg = config.load()
    assert cfg.host == "127.0.0.1" and cfg.key == ""


def test_new_keys_differ_and_are_long():
    a, b = config.new_key(), config.new_key()
    assert a != b and len(a) >= 40


def test_resolve_plain_host_unchanged():
    assert config.resolve_host("10.0.0.5") == "10.0.0.5"


def test_resolve_tailscale_without_tailscale(monkeypatch):
    monkeypatch.setattr(config, "tailscale_ip", lambda: None)
    with pytest.raises(RuntimeError, match="Tailscale"):
        config.resolve_host("tailscale")


def _client(key="secret"):
    app = Starlette(routes=[Route("/mcp", lambda r: PlainTextResponse("ok"), methods=["GET", "POST"])])
    return TestClient(RequireKey(app, key))


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer wrong"}, {"Authorization": "secret"}, {"Authorization": "Bearer secret2"}],
)
def test_key_rejected(headers):
    r = _client().post("/mcp", headers=headers)
    assert r.status_code == 401
    assert r.headers["www-authenticate"] == "Bearer"


def test_key_accepted():
    r = _client().post("/mcp", headers={"Authorization": "Bearer secret"})
    assert r.status_code == 200 and r.text == "ok"


def test_empty_key_refused():
    with pytest.raises(ValueError):
        RequireKey(lambda *a: None, "")
