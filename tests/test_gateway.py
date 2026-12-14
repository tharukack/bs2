import asyncio
import json
import socket
import unittest

from websockets.asyncio.client import connect
from websockets.exceptions import InvalidStatus

from bugsy.config import Settings
from bugsy.gateway import serve
from bugsy.wire import BROWSER_AUDIO


class Hold:
    log = []

    def observe(self, event, now):
        pass

    def release(self, now):
        return []

    def accept_agent_event(self, event):
        return True, None

    def offer(self, item, now, token):
        return False


class Runtime:
    metadata = {"thinker": "Test Thinker", "tts": "pocket-tts", "output_sample_rate": 24000}

    def __init__(self):
        self.active = False
        self.inputs = 0
        self.inserts = []
        self.receipts = []

    def hold(self):
        return Hold()

    def open(self, emit):
        if self.active:
            return None
        self.active = True
        self.emit = emit
        emit([{"type": "_ready"}])
        return 2

    def mic(self, sid, data, hold, now):
        self.inputs += 1
        if self.inputs == 1:
            self.emit([{"type": "reply.started", "rid": "1"}, {"type": "reply.text", "delta": "Hello"},
                       {"type": "audio", "rid": "1", "offset": 0, "pcm24k": b"\x01\x00" * 960},
                       {"type": "tool_call", "frame": 7, "name": "get_device_status", "arguments": {}}])
        if self.inputs == 2:
            self.emit([{"type": "yield", "rid": "1"},
                       {"type": "audio", "rid": "1", "offset": 960, "pcm24k": b"\x00\x00"},
                       {"type": "reply.started", "rid": "2"},
                       {"type": "audio", "rid": "2", "offset": 0, "pcm24k": b"\x03\x00"}])
        if self.inputs == 3:
            self.emit([{"type": "tool_call", "frame": 9, "name": "delegate", "arguments": {}}])

    def insert(self, sid, item):
        self.inserts.append(item)
        self.emit([{"type": "input.read", "frame": item[3]}])

    def progress(self, sid, rid, samples):
        self.receipts.append((sid, rid, samples))

    def close(self, sid):
        self.active = False


def free_port():
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return server.getsockname()[1]


class GatewayIntegrationTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.runtime = Runtime()
        self.stop = asyncio.Event()
        self.port = free_port()
        self.origin = f"http://127.0.0.1:{self.port}"
        self.url = f"ws://127.0.0.1:{self.port}/ws"
        config = Settings.read({"TOOL_DELAY_MS": "125", "METRICS_ENABLED": "false"})
        self.server = asyncio.create_task(serve(self.runtime, config, self.stop, self.port, "127.0.0.1"))
        for _ in range(50):
            try:
                _, writer = await asyncio.open_connection("127.0.0.1", self.port)
                writer.close()
                await writer.wait_closed()
                break
            except ConnectionRefusedError:
                await asyncio.sleep(.01)

    async def asyncTearDown(self):
        self.stop.set()
        await asyncio.wait_for(self.server, 3)

    async def message(self, ws, kind):
        for _ in range(20):
            raw = await asyncio.wait_for(ws.recv(), 2)
            if kind == "binary" and isinstance(raw, bytes):
                return raw
            if isinstance(raw, str):
                event = json.loads(raw)
                if event["type"] == kind:
                    return event
        self.fail(f"Did not receive {kind}")

    async def test_websocket_duplex_cancellation_and_native_injection_contract(self):
        async with connect(self.url, origin=self.origin) as ws:
            await ws.send('{"type":"session.start"}')
            await self.message(ws, "session.ready")
            await ws.send(bytes(640))
            raw = await self.message(ws, "binary")
            self.assertEqual(BROWSER_AUDIO.unpack_from(raw), (1, 0))
            call = await self.message(ws, "tool.call")
            self.assertEqual(call["frame"], 7)
            await ws.send('{"type":"audio.played","rid":"1","samples":640}')
            await ws.send(bytes(640))
            stop = await self.message(ws, "audio.cancel")
            self.assertEqual(stop["through"], "1")
            next_pcm = await self.message(ws, "binary")
            self.assertEqual(BROWSER_AUDIO.unpack_from(next_pcm), (2, 0))
            result = await self.message(ws, "tool.result")
            self.assertEqual(result["result"]["battery_percent"], 85)
            self.assertEqual((await self.message(ws, "input.read"))["frame"], 7)
            self.assertEqual(self.runtime.receipts, [(2, 1, 640)])
            await ws.send(bytes(640))
            await self.message(ws, "tool.error")
            await self.message(ws, "input.read")
            self.assertTrue(self.runtime.inserts[1][1].startswith("result failed"))
            await ws.send('{"type":"session.end"}')
            await self.message(ws, "session.ended")
        self.assertFalse(self.runtime.active)

    async def test_rejects_cross_origin_and_hidden_upstream_endpoint(self):
        with self.assertRaises(InvalidStatus) as rejected:
            async with connect(self.url, origin="https://unrelated.example"):
                pass
        self.assertEqual(rejected.exception.response.status_code, 403)
        with self.assertRaises(InvalidStatus) as rejected:
            async with connect(self.url.replace("/ws", "/agent"), origin=self.origin):
                pass
        self.assertEqual(rejected.exception.response.status_code, 404)
