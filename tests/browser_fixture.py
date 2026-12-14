"""Serve the production frontend and a scripted test runtime on loopback."""

import argparse
import asyncio
import json
import mimetypes
from pathlib import Path

from websockets.asyncio.server import serve
from websockets.datastructures import Headers
from websockets.exceptions import ConnectionClosed
from websockets.http11 import Response

from bugsy.config import Settings
from bugsy.gateway import Call, browser_origin
from tests.test_gateway import Runtime


class BrowserRuntime(Runtime):
    metadata = {"thinker": "Browser fixture", "tts": "pocket-tts", "output_sample_rate": 24000, "captions": True}

    def mic(self, sid, data, hold, now):
        self.inputs += 1
        if self.inputs == 1:
            self.emit([{"type": "user.text", "final": True, "text": "Is my device connected?"},
                       {"type": "reply.started", "rid": "1"},
                       {"type": "reply.text", "delta": "Checking the device connection."},
                       {"type": "tool_call", "frame": 7, "name": "get_device_status", "arguments": {}}])
        if 1 <= self.inputs <= 4:
            self.emit([{"type": "audio", "rid": "1", "offset": (self.inputs - 1) * 1920, "pcm24k": b"\x00\x10" * 1920}])
        if self.inputs == 12:
            self.emit([{"type": "yield", "rid": "1"}, {"type": "reply.started", "rid": "2"},
                       {"type": "reply.text", "delta": "Your synthetic device is connected."},
                       {"type": "audio", "rid": "2", "offset": 0, "pcm24k": b"\x00\x10" * 1920},
                       {"type": "audio.end", "rid": "2"}])


async def main(port):
    runtime = BrowserRuntime()
    cfg = Settings.read({"TOOL_DELAY_MS": "100", "METRICS_ENABLED": "false"})
    public = Path("services/web/public")

    async def route(connection, request):
        if request.path == "/ws":
            if browser_origin(request.headers, ()):
                return None
            return connection.respond(403, "origin")
        if request.path == "/status":
            data = json.dumps(runtime.metadata).encode()
            return Response(200, "OK", Headers({"Content-Type": "application/json"}), data)
        assets = {"/": "index.html", "/app.js": "app.js",
                  "/styles.css": "styles.css", "/audio-worklets.js": "audio-worklets.js"}
        if request.path not in assets:
            return connection.respond(404, "missing")
        file = public / assets[request.path]
        return Response(200, "OK", Headers({"Content-Type": mimetypes.guess_type(file)[0]}), file.read_bytes())

    async def handler(ws):
        try:
            await Call(ws, runtime, cfg).run()
        except ConnectionClosed:
            pass

    async with serve(handler, "127.0.0.1", port, process_request=route) as server:
        print(server.sockets[0].getsockname()[1], flush=True)
        await asyncio.Future()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=0)
    asyncio.run(main(parser.parse_args().port))
