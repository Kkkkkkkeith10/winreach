"""Command line: winreach init | serve | install | uninstall | status | client-config."""

from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
from pathlib import Path

from winreach import __version__, config

STARTUP_NAME = "winreach.cmd"


def _startup_file() -> Path:
    appdata = os.environ.get("APPDATA", str(Path.home() / "AppData" / "Roaming"))
    return Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Startup" / STARTUP_NAME


def _pythonw() -> str:
    exe = Path(sys.executable)
    windowless = exe.with_name("pythonw.exe")
    return str(windowless if windowless.exists() else exe)


def cmd_init(args) -> int:
    cfg = config.load()
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    if args.no_desktop:
        cfg.allow_desktop = False
    if args.new_key or not cfg.key:
        cfg.key = config.new_key()
    host = config.resolve_host(cfg.host)  # fail now, not at the first start
    path = config.save(cfg)
    print(f"Settings saved to {path}")
    print(f"The server will listen on {host}:{cfg.port}" + (" (looked up at each start)" if cfg.host == config.TAILSCALE else ""))
    return 0


def cmd_serve(args) -> int:
    from winreach import server

    cfg = config.load()
    if args.host:
        cfg.host = args.host
    if args.port:
        cfg.port = args.port
    from logging.handlers import RotatingFileHandler

    log_file = config.home_dir() / "server.log"
    log_file.parent.mkdir(parents=True, exist_ok=True)
    handlers = [RotatingFileHandler(log_file, maxBytes=5_000_000, backupCount=1, encoding="utf-8")]
    if sys.stderr is not None:  # pythonw has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=handlers)
    try:
        server.serve(cfg)
    except Exception:
        logging.getLogger("winreach").exception("Server stopped with an error")
        return 1
    return 0


def _running_servers() -> list[int]:
    import psutil

    found = []
    for p in psutil.process_iter(["pid", "cmdline"]):
        cmd = p.info["cmdline"] or []
        if "winreach" in " ".join(cmd) and "serve" in cmd and p.pid != os.getpid():
            found.append(p.pid)
    return found


def _stop_servers() -> None:
    """Stop the server processes only. Jobs they started are separate and keep running."""
    import psutil

    procs = []
    for pid in _running_servers():
        try:
            proc = psutil.Process(pid)
            proc.kill()
            procs.append(proc)
        except psutil.NoSuchProcess:
            pass
    psutil.wait_procs(procs, timeout=5)


def cmd_install(args) -> int:
    if os.name != "nt":
        print("install sets up start-at-login on Windows. Elsewhere, run `winreach serve` yourself.")
        return 1
    if not config.load().key:
        print("Run `winreach init` first.")
        return 1
    target = _startup_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    # The Startup folder needs no administrator rights and starts the server in the
    # signed-in desktop session, which screenshots and mouse/keyboard input need.
    target.write_text(f'@start "" "{_pythonw()}" -m winreach serve\r\n', encoding="utf-8")
    print(f"Starts at login: {target}")
    cmd_restart(args)
    return 0


def cmd_restart(_args) -> int:
    from winreach.tools.shell import spawn_detached

    _stop_servers()
    spawn_detached(
        [_pythonw(), "-m", "winreach", "serve"],
        stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    print("Server started. Log: " + str(config.home_dir() / "server.log"))
    return 0


def cmd_uninstall(_args) -> int:
    _stop_servers()
    target = _startup_file()
    if target.exists():
        target.unlink()
    print("Stopped the server and removed start-at-login.")
    print(f"Settings, key and job logs are still in {config.home_dir()}; delete that folder to remove them.")
    return 0


def cmd_status(_args) -> int:
    cfg = config.load()
    pids = _running_servers()
    print(f"winreach {__version__}")
    print(f"settings:  {cfg.path} ({'found' if cfg.path.exists() else 'missing, run winreach init'})")
    print(f"listen:    {cfg.host}:{cfg.port}")
    print(f"running:   {', '.join(map(str, pids)) if pids else 'no'}")
    if os.name == "nt":
        print(f"at login:  {'yes' if _startup_file().exists() else 'no'}")
    return 0


def cmd_log(args) -> int:
    """Show what the assistant did on this PC, most recent last."""
    from winreach import actionlog

    entries = actionlog.recent(args.count)
    if not entries:
        print(f"No actions recorded yet ({actionlog.path()}).")
        return 0
    for e in entries:
        args_text = ", ".join(f"{k}={v!r}" for k, v in e.get("args", {}).items())
        status = "ok " if e.get("ok") else "ERR"
        line = f"{e.get('time', '')[:19]}  {status} {e.get('tool')}({args_text})"
        if e.get("error"):
            line += f"  -> {e['error']}"
        print(line)
    return 0


def cmd_client_config(args) -> int:
    """Print what the other computer needs to connect. Contains the key."""
    cfg = config.load()
    if not cfg.key:
        print("Run `winreach init` first.")
        return 1
    host = args.address or (_tailscale_name() if cfg.host == config.TAILSCALE else None) or config.resolve_host(cfg.host)
    url = f"http://{host}:{cfg.port}/mcp"
    name = args.name
    entry = {"type": "http", "url": url, "headers": {"Authorization": f"Bearer {cfg.key}"}}
    print("Keep this private: it contains the key.\n")
    print("Claude Code, in a terminal on the other computer:")
    print(f'  claude mcp add --transport http --scope user {name} {url} --header "Authorization: Bearer {cfg.key}"\n')
    print('Or add this under "mcpServers" in the client\'s JSON settings (~/.claude.json for Claude Code):')
    print(json.dumps({name: entry}, indent=2))
    return 0


def _tailscale_name() -> str | None:
    """This PC's Tailscale name, which stays the same when its address changes."""
    exe = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Tailscale" / "tailscale.exe"
    try:
        out = subprocess.run([str(exe) if exe.exists() else "tailscale", "status", "--json"],
                             capture_output=True, text=True, timeout=10).stdout
        dns = json.loads(out)["Self"]["DNSName"].rstrip(".")
        return dns or None
    except (OSError, ValueError, KeyError, subprocess.TimeoutExpired):
        return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="winreach", description="Let an AI assistant on another computer use this PC.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create or update settings and the key")
    p.add_argument("--host", help='address to listen on, or "tailscale" (default 127.0.0.1)')
    p.add_argument("--port", type=int)
    p.add_argument("--new-key", action="store_true", help="replace the key")
    p.add_argument("--no-desktop", action="store_true", help="turn off screen, mouse and keyboard tools")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("serve", help="run the server in this window")
    p.add_argument("--host")
    p.add_argument("--port", type=int)
    p.set_defaults(func=cmd_serve)

    sub.add_parser("install", help="start the server now and at every login").set_defaults(func=cmd_install)
    sub.add_parser("restart", help="restart the background server").set_defaults(func=cmd_restart)
    sub.add_parser("uninstall", help="stop the server and remove start-at-login").set_defaults(func=cmd_uninstall)
    sub.add_parser("status", help="show settings and whether the server runs").set_defaults(func=cmd_status)

    p = sub.add_parser("log", help="show the assistant's recent actions on this PC")
    p.add_argument("-n", "--count", type=int, default=30)
    p.set_defaults(func=cmd_log)

    p = sub.add_parser("client-config", help="print the settings the other computer needs (contains the key)")
    p.add_argument("--name", default="windows-pc", help="name for this PC in the client")
    p.add_argument("--address", help="address the client should use (default: Tailscale name, else the listen address)")
    p.set_defaults(func=cmd_client_config)

    args = parser.parse_args(argv)
    return args.func(args)
