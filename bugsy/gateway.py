"""Restricted browser WebSocket gateway for the AmphionLive batched engine."""

import asyncio
from collections import defaultdict, deque
import http
import json
import logging
import os
import signal
from time import monotonic
from urllib.parse import urlsplit

from bugsy.config import Settings
from bugsy.tools import execute, validate
from bugsy.wire import BROWSER_AUDIO, percentiles

LOG = logging.getLogger(__name__)
MIC_FRAME_BYTES = 640  # 20 ms PCM16 mono at 16 kHz
MAX_TOOLS = 8
MAX_PENDING_EVENTS = 128


def ms():
    return monotonic() * 1000


def control(raw):
    if not isinstance(raw, str):
        raise ValueError("Expected a JSON control frame")
    data = json.loads(raw)
    if not isinstance(data, dict) or not isinstance(data.get("type"), str):
        raise ValueError("Invalid control frame")
    return data


def browser_origin(headers, allowed):
    origins = headers.get_all("Origin")
    hosts = headers.get_all("Host")
    if len(origins) != 1 or len(hosts) != 1:
        return False
    origin = origins[0]
    if origin in allowed:
        return True
    parsed = urlsplit(origin)
    return (parsed.scheme in {"http", "https"} and parsed.netloc.lower() == hosts[0].lower()
            and not (parsed.path or parsed.query or parsed.fragment or parsed.username))


class Call:
    def __init__(self, ws, runtime, cfg):
        self.ws, self.runtime, self.cfg = ws, runtime, cfg
        self.loop = asyncio.get_running_loop()
        self.queue = asyncio.Queue(MAX_PENDING_EVENTS)
        self.hold = runtime.hold()
        self.sid = None
        self.active = True
        self.ready = False
        self.jobs = set()
        self.tool_id = 0
        self.current = None
        self.pending_audio = {}
        self.cancel_floor = 0
        self.cut = set()
        self.last_voice_ms = None
        self.first_text = set()
        self.seen_audio = set()
        self.timing = defaultdict(lambda: deque(maxlen=200))
        self.credit = 30.0
        self.credit_at = monotonic()
        self.discard_queue = False
        self.stages = {}

    async def send(self, event):
        await asyncio.wait_for(self.ws.send(json.dumps(event, ensure_ascii=False)), 2)

    def emit(self, batch):
        stamp = ms()
        self.loop.call_soon_threadsafe(self.queue_batch, batch, stamp)

    def queue_batch(self, batch, stamp):
        if not self.active or self.discard_queue:
            return
        for event in batch:
            kind = event["type"]
            if kind == "yield":
                rid = int(event.get("rid") or 0)
                self.cancel_floor = max(rid, *self.pending_audio.keys(), self.cancel_floor)
            elif kind == "audio.cancel":
                self.cut.add(int(event["rid"]))
        try:
            self.queue.put_nowait((batch, stamp))
        except asyncio.QueueFull:
            self.discard_queue = True
            asyncio.create_task(self.ws.close(1013, "Client stopped consuming the event stream"))

    def stale(self, rid):
        return rid <= self.cancel_floor or rid in self.cut

    async def audio(self, event):
        raw_rid = event.get("rid") or self.current
        if raw_rid is None:
            return
        rid = int(raw_rid)
        if self.stale(rid):
            return
        pcm = event.get("pcm24k")
        if pcm is None:
            pcm = self.runtime.pcm(event["pcm48k"])
        offset = event.get("offset", self.pending_audio.get(rid, 0))
        if offset != self.pending_audio.get(rid, 0):
            raise RuntimeError("Out-of-order audio from Talker")
        if rid not in self.seen_audio:
            self.seen_audio.add(rid)
            await self.send({"type": "audio.start", "rid": str(rid), "sent_ms": ms(),
                             "last_voice_ms": self.last_voice_ms})
        if self.stale(rid):
            return
        payload = BROWSER_AUDIO.pack(rid, offset) + pcm
        await asyncio.wait_for(self.ws.send(payload), 2)
        self.stages["pcm_sent_ms"] = ms()
        self.pending_audio[rid] = offset + len(pcm) // 2

    def release_tools(self):
        for item in self.hold.release(monotonic()):
            self.runtime.insert(self.sid, item)
        if self.hold.log:
            self.emit(self.hold.events())

    async def tool(self, event):
        self.tool_id += 1
        call_id = str(self.tool_id)
        name, args = event.get("name"), event.get("arguments")
        start = ms()
        frame = event.get("frame")
        await self.send({"type": "tool.call", "id": call_id, "name": name,
                         "arguments": args, "frame": frame, "server_ms": start})
        try:
            if not self.cfg.tools:
                raise ValueError("Tools are disabled")
            validate(name, args)
            if len(self.jobs) > MAX_TOOLS:
                raise ValueError("Too many outstanding tool calls")
            await asyncio.sleep(self.cfg.tool_delay_ms / 1000)
            result = execute(name, args)
            info = {"type": "tool.result", "result": result}
            text = f"result done\n{name}: {json.dumps(result, ensure_ascii=False)}"
        except ValueError as error:
            info = {"type": "tool.error", "message": str(error)}
            text = f"result failed\n{error}"
        duration = round(ms() - start, 1)
        if self.cfg.metrics:
            self.timing["tool_ms"].append(duration)
        await self.send({**info, "id": call_id, "duration_ms": duration})
        if self.active:
            accepted, token = self.hold.accept_agent_event((call_id, "result"))
            item = ("tool", text, None, frame, False, token)
            if accepted and not self.hold.offer(item, monotonic(), token):
                self.runtime.insert(self.sid, item)
            self.release_tools()

    def tool_finished(self, job):
        self.jobs.discard(job)
        if not job.cancelled() and job.exception() is not None:
            LOG.warning("Tool result delivery failed: %s", job.exception())

    async def outgoing(self):
        while True:
            batch, stamp = await self.queue.get()
            for event in batch:
                kind = event["type"]
                if kind == "_closed":
                    return
                if kind == "_ready":
                    self.ready = True
                    await self.send({"type": "session.ready", **self.runtime.metadata})
                    continue
                if not self.ready and kind != "error":
                    continue
                if kind == "audio":
                    await self.audio(event)
                    continue
                if kind == "audio.end":
                    rid = int(event["rid"])
                    if rid in self.pending_audio and not self.stale(rid):
                        await self.send({**event, "samples": self.pending_audio[rid]})
                    continue
                if kind == "yield":
                    rid = event.get("rid")
                    self.pending_audio = {r: offset for r, offset in self.pending_audio.items() if r > self.cancel_floor}
                    await self.send({"type": "audio.cancel", "rid": rid, "through": str(self.cancel_floor),
                                     "detected_ms": event.get("detected_ms", stamp), "reason": "yield"})
                if kind in {"audio.cancel", "reply.done"} and event.get("rid"):
                    if kind == "audio.cancel" or not event.get("drains"):
                        self.pending_audio.pop(int(event["rid"]), None)
                if kind == "user.speech.started":
                    self.last_voice_ms = None
                if kind == "user.speech.ended":
                    self.last_voice_ms = event.get("last_voice_ms")
                if kind == "reply.started":
                    self.current = event.get("rid")
                if kind == "reply.text" and self.current not in self.first_text:
                    self.first_text.add(self.current)
                    self.stages["first_text_ms"] = stamp
                    if self.cfg.metrics and self.last_voice_ms is not None:
                        self.timing["first_text_from_last_voice_ms"].append(stamp - self.last_voice_ms)
                        event = {**event, "first_text_from_last_voice_ms": round(stamp - self.last_voice_ms, 1)}
                if kind in {"tool_call", "reply.started", "reply.done"}:
                    self.hold.observe(event, monotonic())
                    self.release_tools()
                if kind == "tool_call":
                    if len(self.jobs) > MAX_TOOLS:
                        raise RuntimeError("Tool call queue overflow")
                    job = asyncio.create_task(self.tool(event))
                    self.jobs.add(job)
                    job.add_done_callback(self.tool_finished)
                    continue
                if kind == "tts.stats" and self.cfg.metrics:
                    for key in ("first_audio_ms", "rtf"):
                        if event.get(key) is not None:
                            self.timing[f"tts_{key}"].append(event[key])
                if kind == "error" and "Thinker cache" in event.get("message", ""):
                    event = {"type": "error", "message": "Thinker context exhausted. Start a new conversation.",
                             "code": "context_exhausted"}
                if self.cfg.metrics or kind not in {"stats", "tts.stats"} or event.get("error"):
                    await self.send(event)

    async def incoming(self):
        async for raw in self.ws:
            now = monotonic()
            if isinstance(raw, bytes):
                if len(raw) != MIC_FRAME_BYTES:
                    raise ValueError("Microphone frames must be 640 bytes")
                self.credit = min(30, self.credit + (now - self.credit_at) * 52)
                self.credit_at = now
                if self.credit < 1:
                    raise ValueError("Microphone audio exceeded real-time ingress capacity")
                self.credit -= 1
                if self.ready:
                    self.stages["mic_received_ms"] = now * 1000
                    self.runtime.mic(self.sid, raw, self.hold, now)
                    self.release_tools()
                continue
            event = control(raw)
            kind = event["type"]
            if kind == "session.end":
                return
            if kind == "clock.ping":
                self.emit([{"type": "clock.pong", "id": event.get("id"), "server_ms": ms()}])
            elif kind == "audio.played":
                rid_text = event.get("rid")
                samples = event.get("samples")
                if (not isinstance(rid_text, str) or not rid_text.isascii() or not rid_text.isdecimal()
                        or len(rid_text) > 20 or type(samples) is not int):
                    raise ValueError("Invalid playback receipt")
                rid = int(rid_text)
                if rid in self.pending_audio and 0 <= samples <= self.pending_audio[rid]:
                    self.runtime.progress(self.sid, rid, samples)
            else:
                raise ValueError("Unknown browser event")

    async def diagnostics(self):
        if not self.cfg.metrics:
            await asyncio.Future()
        try:
            import psutil
            proc = psutil.Process()
            proc.cpu_percent()
        except ImportError:
            proc = None
        while True:
            await asyncio.sleep(2)
            if not self.ready:
                continue
            stats = await asyncio.to_thread(self.runtime.diagnostics)
            if proc is not None:
                stats |= {"voice_cpu_percent": proc.cpu_percent(), "voice_rss_mib": proc.memory_info().rss // 1024**2}
            self.emit([{"type": "metrics.updated", "server": stats, "stages_ms": dict(self.stages),
                        "samples": {key: len(values) for key, values in self.timing.items()},
                        "summary": {key: percentiles(values) for key, values in self.timing.items()}}])

    async def run(self):
        running = set()
        try:
            first = control(await asyncio.wait_for(self.ws.recv(), 8))
            if first["type"] != "session.start":
                raise ValueError("Send session.start before streaming audio")
            self.sid = self.runtime.open(self.emit)
            if self.sid is None:
                await self.send({"type": "error", "message": "All conversation slots are busy", "code": "server_full"})
                return
            running = {asyncio.create_task(fn()) for fn in (self.outgoing, self.incoming, self.diagnostics)}
            done, _ = await asyncio.wait(running, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                task.result()
        except (ValueError, TimeoutError) as error:
            await self.send({"type": "error", "message": str(error) or "Session timed out"})
        finally:
            self.active = False
            for task in running | self.jobs:
                task.cancel()
            await asyncio.gather(*running, *self.jobs, return_exceptions=True)
            if self.sid is not None:
                self.runtime.close(self.sid)
                await self.send({"type": "session.ended"})


async def serve(runtime, cfg, stop, port=8765, host="0.0.0.0"):
    from websockets.asyncio.server import serve as listen
    from websockets.exceptions import ConnectionClosed

    async def handle(ws):
        try:
            await Call(ws, runtime, cfg).run()
        except ConnectionClosed:
            pass
        except Exception:
            LOG.exception("Session failed")
            try:
                await ws.send(json.dumps({"type": "error", "message": "Voice session failed. Start a new conversation."}))
            except ConnectionClosed:
                pass

    async def route(connection, request):
        if request.path == "/health":
            return connection.respond(http.HTTPStatus.OK, "ready\n")
        if request.path == "/status":
            return connection.respond(http.HTTPStatus.OK, json.dumps(runtime.metadata))
        if request.path != "/ws":
            return connection.respond(http.HTTPStatus.NOT_FOUND, "Not found\n")
        try:
            valid = browser_origin(request.headers, cfg.origins)
        except ValueError:
            valid = False
        if not valid:
            return connection.respond(http.HTTPStatus.FORBIDDEN, "Origin must match the web app\n")
        return None

    async with listen(handle, host, port, process_request=route, max_size=2048, max_queue=16, compression=None,
                      close_timeout=2):
        LOG.info("Bugsy voice gateway listening on %s:%s", host, port)
        await stop.wait()


def main():
    from bugsy.native import NativeRuntime

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    cfg = Settings.read()
    runtime = NativeRuntime(cfg)

    async def run():
        stop = asyncio.Event()
        for sig in (signal.SIGINT, signal.SIGTERM):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)
        await serve(runtime, cfg, stop)

    try:
        asyncio.run(run())
    finally:
        runtime.shutdown()


if __name__ == "__main__":
    main()
