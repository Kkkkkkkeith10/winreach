"""The README demo: drive Notepad and a background job on a winreach PC, and save a GIF of it.

    WINREACH_URL=http://my-pc:8765/mcp WINREACH_KEY=... uv run --with pillow examples/demo.py

It only captures the Notepad window it opens, and closes it at the end.
"""

import asyncio
import base64
import io
import json
import os
import re

import httpx2
from mcp import Client
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

URL = os.environ["WINREACH_URL"]
KEY = os.environ["WINREACH_KEY"]
LEFT, TOP, WIDTH, HEIGHT = 120, 120, 960, 420
BORDER = 8  # Windows 10 windows have invisible borders that show what's behind them


async def main() -> list[Image.Image]:
    frames: list[Image.Image] = []
    headers = {"Authorization": f"Bearer {KEY}"}
    async with httpx2.AsyncClient(headers=headers, timeout=180) as http:
        async with Client(streamable_http_client(URL, http_client=http)) as client:

            async def call(_tool, **args):
                result = await client.call_tool(_tool, args)
                if result.is_error:
                    raise RuntimeError(f"{_tool}: {result.content[0].text}")
                return result

            async def capture():
                r = await call("screenshot", left=LEFT, top=TOP, right=LEFT + WIDTH, bottom=TOP + HEIGHT, max_width=WIDTH)
                img = Image.open(io.BytesIO(base64.b64decode(r.content[0].data))).convert("RGB")
                frames.append(img.crop((BORDER, 1, img.width - BORDER, img.height - BORDER)))

            opened = (await call("launch_app", target="notepad")).content[0].text
            handle = int(re.search(r"handle (\d+)", opened).group(1))
            try:
                await call("window_action", action="move", handle=handle, left=LEFT, top=TOP, width=WIDTH, height=HEIGHT)
                await call("focus_window", handle=handle)
                await capture()
                for line in [
                    "Hello from Claude, running on my Mac.\n",
                    "I'm typing on this Windows PC over Tailscale.\n",
                    "Any language works: 你好, こんにちは, café ✓\n\n",
                ]:
                    for chunk in re.findall(r".{1,12}", line, re.S):
                        await call("type_text", text=chunk)
                        await capture()

                await call("type_text", text="Now a background job on the PC:\n")
                command = "foreach ($i in 1..3) { \"build step $i\"; Start-Sleep 1 }; 'build finished'"
                job = json.loads((await call("job_start", command=command, name="demo")).content[0].text)
                await call("type_text", text=f"  started job {job['id']}\n")
                await capture()
                done = json.loads((await call("job_wait", job_id=job["id"], seconds=30)).content[0].text)
                output = json.loads((await call("job_output", job_id=job["id"])).content[0].text)["text"]
                await call("focus_window", handle=handle)
                for line in output.strip().splitlines():
                    await call("type_text", text=f"  > {line.strip()}\n")
                    await capture()
                await call("type_text", text=f"  exit code {done['exit_code']}\n")
                await capture()
                await call("job_remove", job_id=job["id"])
            finally:  # close this Notepad without a "save changes?" prompt
                found = (await call("run_command", command=f"(Get-Process notepad | Where-Object {{ $_.MainWindowHandle -eq {handle} }}).Id")).content[0].text
                pid = re.search(r"output ---\n(\d+)", found)
                if pid:
                    await call("kill_process", pid=int(pid.group(1)))
    return frames


if __name__ == "__main__":
    frames = asyncio.run(main())
    frames = [f.quantize(colors=64) for f in frames]
    durations = [900] + [350] * (len(frames) - 2) + [4000]
    frames[0].save("demo.gif", save_all=True, append_images=frames[1:], duration=durations, loop=0, optimize=True)
    print(f"Saved demo.gif ({len(frames)} frames)")
