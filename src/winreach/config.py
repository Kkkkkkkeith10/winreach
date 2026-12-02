"""Settings file (~/.winreach/config.toml) and where the server keeps its data."""

from __future__ import annotations

import os
import secrets
import shutil
import subprocess
import tomllib
from dataclasses import dataclass
from pathlib import Path

LOOPBACK = {"127.0.0.1", "localhost", "::1"}

# "tailscale" is not an address: it means "this PC's current Tailscale IPv4 address,
# looked up each time the server starts", so a changed address only needs a restart.
TAILSCALE = "tailscale"


def home_dir() -> Path:
    return Path(os.environ.get("WINREACH_HOME") or Path.home() / ".winreach")


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8765
    key: str = ""
    allow_desktop: bool = True
    shell_timeout_max: int = 600

    @property
    def path(self) -> Path:
        return home_dir() / "config.toml"


def new_key() -> str:
    return secrets.token_urlsafe(32)


def load() -> Config:
    path = home_dir() / "config.toml"
    if not path.exists():
        return Config()
    data = tomllib.loads(path.read_text(encoding="utf-8"))
    server = data.get("server", {})
    return Config(
        host=str(server.get("host", "127.0.0.1")),
        port=int(server.get("port", 8765)),
        key=str(server.get("key", "")),
        allow_desktop=bool(data.get("desktop", {}).get("enabled", True)),
        shell_timeout_max=int(data.get("shell", {}).get("timeout_max", 600)),
    )


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def save(cfg: Config) -> Path:
    path = home_dir() / "config.toml"
    path.parent.mkdir(parents=True, exist_ok=True)
    text = (
        "[server]\n"
        f"host = {_quote(cfg.host)}  # an address, or \"tailscale\" for this PC's Tailscale address\n"
        f"port = {cfg.port}\n"
        f"key = {_quote(cfg.key)}  # secret: clients send it as 'Authorization: Bearer <key>'\n"
        "\n[desktop]\n"
        f"enabled = {'true' if cfg.allow_desktop else 'false'}  # screenshots, mouse, keyboard, windows\n"
        "\n[shell]\n"
        f"timeout_max = {cfg.shell_timeout_max}  # longest a single command may run, in seconds\n"
    )
    path.write_text(text, encoding="utf-8")
    _restrict(path)
    return path


def _restrict(path: Path) -> None:
    """Make the settings file readable by its owner only (it holds the key)."""
    if os.name == "nt":
        user = os.environ.get("USERNAME")
        if user:
            subprocess.run(
                ["icacls", str(path), "/inheritance:r", "/grant:r", f"{user}:F"],
                capture_output=True,
                check=False,
            )
    else:
        path.chmod(0o600)


def tailscale_ip() -> str | None:
    exe = shutil.which("tailscale")
    if not exe and os.name == "nt":
        candidate = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
        exe = str(candidate) if candidate.exists() else None
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "ip", "-4"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = [line.strip() for line in out.splitlines() if line.strip()]
    return lines[0] if lines else None


def resolve_host(host: str) -> str:
    if host != TAILSCALE:
        return host
    ip = tailscale_ip()
    if not ip:
        raise RuntimeError("No Tailscale address found. Is Tailscale installed and connected?")
    return ip
