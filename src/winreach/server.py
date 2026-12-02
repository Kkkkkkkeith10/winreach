"""The MCP server: tool definitions, and the HTTP app with the key check."""

from __future__ import annotations

import functools
import inspect
import json
import logging
import os
import platform
import socket
import time

import psutil
from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.server.mcpserver.utilities.types import Image

from winreach import __version__, actionlog
from winreach.config import LOOPBACK, Config, resolve_host
from winreach.tools import files, jobs, shell

log = logging.getLogger("winreach")

INSTRUCTIONS = """\
This server runs on a Windows PC and lets you use it.
- run_command runs PowerShell and waits (up to a time limit). For anything that may take longer
  than a minute (builds, simulations, servers, downloads) use job_start, then job_wait / job_output.
- Files: read_file, write_file, list_dir; upload_file / download_file move bytes as base64.
- Desktop (if enabled): screenshot first, then click / type_text / press_keys using the screen
  coordinates the screenshot note gives. list_windows and focus_window bring apps to the front.
- Someone may be using this PC. Prefer commands and files over mouse and keyboard when either works.
"""


def _json(data) -> str:
    return json.dumps(data, indent=2, ensure_ascii=False, default=str)


def build(cfg: Config) -> MCPServer:
    server = MCPServer(name="winreach", version=__version__, instructions=INSTRUCTIONS)

    def logged(fn):
        """Record each call in the action log, and turn expected failures into tool errors the model can read."""

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            start = time.monotonic()
            error = None
            try:
                return fn(*args, **kwargs)
            except ToolError as e:
                error = str(e)
                raise
            except (jobs.JobError, files.FileError, OSError, ValueError) as e:
                error = str(e)
                raise ToolError(error) from None
            except Exception as e:  # desktop errors and anything Windows raises
                error = f"{type(e).__name__}: {e}"
                if type(e).__name__ == "DesktopError":
                    raise ToolError(str(e)) from None
                raise
            finally:
                sig = inspect.signature(fn)
                given = {
                    name: value
                    for name, value in sig.bind_partial(*args, **kwargs).arguments.items()
                    if value != sig.parameters[name].default  # keep the log to what was chosen
                }
                actionlog.record(fn.__name__, given, error is None, time.monotonic() - start, error)

        return wrapper

    def tool(fn=None, *, structured_output=None):
        if fn is None:
            return lambda f: tool(f, structured_output=structured_output)
        return server.tool(structured_output=structured_output)(logged(fn))

    # ------------------------------------------------------------ system

    @tool
    def system_info() -> str:
        """This PC's name, user, Windows version, uptime, processor, memory and disks."""
        vm = psutil.virtual_memory()
        disks = []
        for part in psutil.disk_partitions(all=False):
            try:
                u = psutil.disk_usage(part.mountpoint)
            except OSError:
                continue
            disks.append(f"{part.mountpoint} {u.free / 2**30:.0f} GB free of {u.total / 2**30:.0f} GB")
        return _json({
            "computer": socket.gethostname(),
            "user": os.environ.get("USERNAME") or os.environ.get("USER"),
            "os": platform.platform(),
            "uptime_hours": round((time.time() - psutil.boot_time()) / 3600, 1),
            "cpu": f"{platform.processor()} ({psutil.cpu_count()} threads, {psutil.cpu_percent(0.3)}% busy)",
            "memory": f"{vm.available / 2**30:.1f} GB free of {vm.total / 2**30:.1f} GB",
            "disks": disks,
            "desktop_tools": cfg.allow_desktop and os.name == "nt",
            "winreach": __version__,
        })

    @tool
    def run_command(command: str, cwd: str = "", timeout: int = 60, max_chars: int = 20000) -> str:
        """Run a PowerShell command and wait for it to finish.

        timeout is in seconds; the command is stopped when it runs out. Use job_start for
        anything long. Output is cut in the middle when longer than max_chars."""
        timeout = max(1, min(int(timeout), cfg.shell_timeout_max))
        return shell.run_command(command, cwd or None, timeout, max(1000, max_chars))

    @tool
    def list_processes(name: str = "", sort_by: str = "memory", limit: int = 25) -> str:
        """Running programs, optionally only those whose name contains `name`. sort_by: memory, cpu or name."""
        procs = []
        for p in psutil.process_iter(["pid", "name", "memory_info", "cpu_percent", "create_time"]):
            info = p.info
            if name and name.lower() not in (info["name"] or "").lower():
                continue
            procs.append(info)
        key = {
            "memory": lambda i: -(i["memory_info"].rss if i["memory_info"] else 0),
            "cpu": lambda i: -(i["cpu_percent"] or 0),
            "name": lambda i: (i["name"] or "").lower(),
        }.get(sort_by)
        if key is None:
            raise ValueError("sort_by must be memory, cpu or name")
        procs.sort(key=key)
        lines = [f"{'PID':>7}  {'MB':>8}  name"]
        for i in procs[:limit]:
            mb = i["memory_info"].rss / 2**20 if i["memory_info"] else 0
            lines.append(f"{i['pid']:>7}  {mb:>8.0f}  {i['name']}")
        return f"{len(procs)} processes\n" + "\n".join(lines)

    @tool
    def kill_process(pid: int, include_children: bool = True) -> str:
        """Stop a running program by process id (see list_processes)."""
        try:
            proc = psutil.Process(pid)
            pname = proc.name()
        except psutil.NoSuchProcess:
            raise ToolError(f"No process {pid}.") from None
        if pid == os.getpid():
            raise ToolError("That is this server.")
        if include_children:
            shell.kill_tree(pid)
        else:
            proc.kill()
        return f"Stopped {pname} ({pid})."

    # ------------------------------------------------------------ jobs

    @tool
    def job_start(command: str, cwd: str = "", name: str = "") -> str:
        """Start a PowerShell command in the background and return at once.

        The job keeps running on its own, even if this server restarts. Output goes to a log
        you can read with job_output. Use for builds, tests, simulations, servers, downloads."""
        return _json(jobs.start(command, cwd or None, name or None))

    @tool
    def job_status(job_id: str) -> str:
        """State of a job: running, finished (with exit code), stopped or lost."""
        return _json(jobs.status(job_id))

    @tool
    def job_wait(job_id: str, seconds: int = 25) -> str:
        """Wait up to `seconds` (max 120) for a job to end, then report its state."""
        return _json(jobs.wait(job_id, min(max(0, seconds), 120)))

    @tool
    def job_output(job_id: str, offset: int = 0, max_bytes: int = 20000) -> str:
        """Read a job's output from byte `offset`. Pass the returned next_offset to continue.
        A negative offset reads the last bytes, e.g. -4000 for the tail."""
        return _json(jobs.output(job_id, offset, min(max_bytes, 200_000)))

    @tool
    def job_stop(job_id: str) -> str:
        """Stop a running job and everything it started."""
        return _json(jobs.stop(job_id))

    @tool
    def job_list(limit: int = 20) -> str:
        """Recent jobs, newest first."""
        return _json(jobs.list_jobs(limit))

    @tool
    def job_remove(job_id: str) -> str:
        """Delete a finished job and its log."""
        return jobs.remove(job_id)

    # ------------------------------------------------------------ files

    @tool
    def read_file(path: str, start_line: int = 1, max_lines: int = 400, encoding: str = "utf-8") -> str:
        """Read a text file with line numbers. A negative start_line counts from the end (-50 = last 50 lines)."""
        return files.read_text(path, start_line, max_lines, encoding)

    @tool
    def write_file(path: str, content: str, append: bool = False) -> str:
        """Write text to a file (UTF-8), creating folders as needed. append adds to the end."""
        return files.write_text(path, content, append)

    @tool
    def list_dir(path: str, pattern: str = "*", recursive: bool = False, limit: int = 300) -> str:
        """List a folder. pattern is a wildcard such as *.log."""
        return files.list_dir(path, pattern, recursive, limit)

    @tool
    def download_file(path: str, max_bytes: int = 8_000_000) -> str:
        """Return a file's bytes as base64, to copy it off this PC."""
        return _json(files.download(path, max_bytes))

    @tool
    def upload_file(path: str, base64_data: str, overwrite: bool = False) -> str:
        """Write base64 bytes to a file on this PC."""
        return files.upload(path, base64_data, overwrite)

    if cfg.allow_desktop and os.name == "nt":
        _add_desktop_tools(server, tool)
    return server


def _add_desktop_tools(server: MCPServer, tool) -> None:
    from winreach.tools import desktop

    desktop.make_dpi_aware()

    def check_unlocked():
        if desktop.is_locked():
            raise desktop.DesktopError("The PC is locked or at the sign-in screen, so the desktop can't be used.")

    @tool
    def list_displays() -> str:
        """The displays, with their position on the virtual desktop in pixels."""
        return _json([d.__dict__ | {"width": d.width, "height": d.height} for d in desktop.displays()])

    @tool(structured_output=False)
    def screenshot(display: int = -1, left: int = 0, top: int = 0, right: int = 0, bottom: int = 0, max_width: int = 1600):
        """Take a screenshot. display=-1 captures every display; 0 is the main one.
        Or give left/top/right/bottom (screen pixels) to capture just that area at full detail.
        The note says how to turn image pixels into screen coordinates for click."""
        check_unlocked()
        region = (left, top, right, bottom) if right > left and bottom > top else None
        data, note = desktop.screenshot(None if display < 0 else display, region, max_width)
        return [Image(data=data, format="jpeg"), note]

    @tool
    def click(x: int, y: int, button: str = "left", count: int = 1) -> str:
        """Click at screen coordinates. button: left, right or middle. count=2 double-clicks."""
        check_unlocked()
        desktop.click(x, y, button, count)
        return f"Clicked {button} x{count} at ({x}, {y})."

    @tool
    def move_mouse(x: int, y: int) -> str:
        """Move the mouse pointer (for hover menus and tooltips)."""
        check_unlocked()
        desktop.move(x, y)
        return f"Mouse at {desktop.cursor()}."

    @tool
    def drag(from_x: int, from_y: int, to_x: int, to_y: int, button: str = "left") -> str:
        """Press at one point, move to another and release."""
        check_unlocked()
        desktop.drag(from_x, from_y, to_x, to_y, button)
        return f"Dragged from ({from_x}, {from_y}) to ({to_x}, {to_y})."

    @tool
    def scroll(x: int, y: int, clicks: int = -3, horizontal: bool = False) -> str:
        """Scroll the mouse wheel over a point. Negative clicks scroll down (or left)."""
        check_unlocked()
        desktop.scroll(x, y, clicks, horizontal)
        return f"Scrolled {clicks} at ({x}, {y})."

    @tool
    def type_text(text: str, press_enter: bool = False) -> str:
        """Type text into whatever has keyboard focus. Any language works."""
        check_unlocked()
        desktop.type_text(text + ("\n" if press_enter else ""))
        return f"Typed {len(text)} characters."

    @tool
    def press_keys(keys: str, times: int = 1) -> str:
        """Press a key or combination: 'enter', 'ctrl+s', 'alt+tab', 'win+r', 'ctrl+shift+esc', 'f5'."""
        check_unlocked()
        desktop.press_keys(keys, times)
        return f"Pressed {keys}" + (f" x{times}" if times > 1 else "") + "."

    @tool
    def list_windows() -> str:
        """Open windows: handle, title, program, position, and which one is in front."""
        rows = []
        for w in desktop.windows():
            flag = "FRONT " if w.foreground else ("min   " if w.minimized else "      ")
            rows.append(f"{flag}{w.handle:>10}  {w.process:<22} ({w.left},{w.top})-({w.right},{w.bottom})  {w.title}")
        return "\n".join(rows) or "No windows."

    @tool
    def focus_window(title: str = "", handle: int = 0) -> str:
        """Bring a window to the front, by part of its title or by handle."""
        check_unlocked()
        w = desktop.focus(desktop.find_window(title or None, handle or None))
        return f"In front: {w.title!r} at ({w.left},{w.top})-({w.right},{w.bottom})."

    @tool
    def window_action(action: str, title: str = "", handle: int = 0, left: int = 0, top: int = 0, width: int = 0, height: int = 0) -> str:
        """minimize, maximize, restore or close a window; or 'move' it to left/top with width/height."""
        w = desktop.find_window(title or None, handle or None)
        if action == "move":
            desktop.move_window(w, left, top, width or (w.right - w.left), height or (w.bottom - w.top))
        else:
            desktop.set_window(w, action)
        return f"{action} done for {w.title!r}."

    @tool
    def launch_app(target: str, args: str = "", cwd: str = "") -> str:
        """Open a program, file, folder or web address, like the Run box (e.g. 'notepad', 'C:\\x.pdf', 'https://...')."""
        return desktop.launch(target, args, cwd or None)


def http_app(cfg: Config):
    from winreach.auth import RequireKey

    host = resolve_host(cfg.host)
    if not cfg.key:
        raise RuntimeError("No key set. Run `winreach init` first.")
    app = build(cfg).streamable_http_app(host=host)
    return RequireKey(app, cfg.key), host


def serve(cfg: Config) -> None:
    import uvicorn

    app, host = http_app(cfg)
    exposed = "" if host in LOOPBACK else " (reachable from other computers that have the key)"
    log.info("winreach %s listening on http://%s:%d/mcp%s", __version__, host, cfg.port, exposed)
    uvicorn.run(app, host=host, port=cfg.port, log_level="info", log_config=None)
