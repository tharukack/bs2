"""Pocket TTS CPU model, its private HTTP streaming service, and benchmark."""

import argparse
from collections import OrderedDict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import re
from threading import Event, Lock, Thread
from time import monotonic

from bugsy.config import VoiceConfig
from bugsy.wire import json_record, percentiles, record

PCM_RATE = 24000
MAX_TEXT = 300
LOG = logging.getLogger(__name__)
REQUEST_ID = re.compile(r"[0-9a-f]{32}")


class PocketVoice:
    def __init__(self, config):
        import torch
        from pocket_tts import TTSModel

        torch.set_num_threads(config.threads)
        self.model = TTSModel.load_model(language=config.model)
        if self.model.device.type != "cpu" or self.model.sample_rate != PCM_RATE:
            raise RuntimeError("Pocket TTS must produce 24 kHz audio on the CPU")
        if config.reference and not self.model.has_voice_cloning:
            raise RuntimeError(
                "Reference WAV requires the gated Pocket TTS checkpoint. Accept its terms and provide HF_TOKEN"
            )
        self.state = self.model.get_state_for_audio_prompt(config.conditioning, truncate=True)

    def generate(self, phrase, stop):
        # Keep consuming an interrupted stream so Pocket joins both of its inference threads.
        for samples in self.model.generate_audio_stream(self.state, phrase, stop=stop):
            if not stop.is_set():
                yield (
                    samples.detach().float().clamp(-1, 1).mul(32767).round()
                    .short().numpy().astype("<i2", copy=False).tobytes()
                )


class SynthServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, voice):
        self.voice = voice
        self.lock = Lock()
        self.active = None
        self.idle = Event()
        self.idle.set()
        self.cancelled = OrderedDict()
        super().__init__(address, SynthHandler)

    def claim(self, rid):
        with self.lock:
            if self.active is not None:
                return None
            stop = Event()
            now = monotonic()
            if now - self.cancelled.pop(rid, now - 60) < 30:
                stop.set()
            self.idle.clear()
            self.active = (rid, stop)
            return stop

    def cancel(self, rid):
        with self.lock:
            if self.active is not None and self.active[0] == rid:
                self.active[1].set()
                return
            self.cancelled[rid] = monotonic()
            if len(self.cancelled) > 64:
                self.cancelled.popitem(last=False)

    def release(self):
        with self.lock:
            self.active = None
            self.idle.set()

    def stop_active(self):
        with self.lock:
            if self.active is not None:
                self.active[1].set()


class SynthHandler(BaseHTTPRequestHandler):
    def setup(self):
        self.request.settimeout(8)
        super().setup()

    def log_message(self, format, *args):
        LOG.debug(format, *args)

    def empty(self, status):
        self.send_response(status)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self.empty(200 if self.path == "/health" else 404)

    def do_DELETE(self):
        rid = self.path.removeprefix("/synthesis/")
        if not REQUEST_ID.fullmatch(rid):
            self.empty(404)
            return
        self.server.cancel(rid)
        self.empty(204)

    def do_POST(self):
        if self.server.voice is None:
            self.empty(503)
            return
        rid = self.path.removeprefix("/synthesis/")
        if not REQUEST_ID.fullmatch(rid):
            self.empty(404)
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(length)) if 0 < length <= 2048 else None
            phrase = body.get("text") if isinstance(body, dict) else None
            if not isinstance(phrase, str) or not 0 < len(phrase.strip()) <= MAX_TEXT:
                raise ValueError("invalid phrase")
        except (ValueError, OSError):
            self.empty(400)
            return

        stop = self.server.claim(rid)
        if stop is None:
            self.empty(409)
            return
        try:
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.end_headers()
            self.stream(phrase, stop)
        except OSError:
            stop.set()
        finally:
            self.server.release()

    def stream(self, phrase, stop):
        start = monotonic()
        first = None
        samples = 0
        try:
            for pcm in self.server.voice.generate(phrase, stop):
                if first is None:
                    first = (monotonic() - start) * 1000
                samples += len(pcm) // 2
                try:
                    for offset in range(0, len(pcm), 3840):
                        self.wfile.write(record(b"A", pcm[offset:offset + 3840]))
                    self.wfile.flush()
                except OSError:
                    stop.set()  # drain the Pocket generator before another request is admitted
        except Exception:
            LOG.exception("Pocket TTS generation failed")
            self.wfile.write(json_record(b"E", {"message": "Pocket TTS generation failed"}))
            return
        elapsed = (monotonic() - start) * 1000
        duration = samples * 1000 / PCM_RATE
        data = {"compute_first_ms": first, "generation_ms": elapsed, "audio_ms": duration,
                "rtf": elapsed / duration if duration else None, "cancelled": stop.is_set()}
        self.wfile.write(json_record(b"D", data))
        LOG.info("Pocket synthesis %s", data)


def benchmark(voice, repeat):
    phrases = (
        "Hello, how can I help you with your HeartBug device today?",
        "Open the recordings screen to view your most recent recording and its upload status.",
        "Check that Bluetooth is enabled and keep the device close to your phone while it connects.",
    )
    firsts, factors = [], []
    for index in range(repeat + 1):
        start = monotonic()
        first = None
        samples = 0
        for pcm in voice.generate(phrases[index % len(phrases)], Event()):
            if first is None:
                first = (monotonic() - start) * 1000
            samples += len(pcm) // 2
        if first is None or not samples:
            raise RuntimeError("Pocket TTS returned no audio")
        rtf = (monotonic() - start) / (samples / PCM_RATE)
        if index:
            firsts.append(first)
            factors.append(rtf)
    print(json.dumps({"runs": repeat, "first_audio_ms": percentiles(firsts), "rtf": percentiles(factors)}))


def main():
    import os
    import signal

    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    logging.getLogger("httpx").setLevel(logging.WARNING)
    parser = argparse.ArgumentParser()
    parser.add_argument("action", nargs="?", choices=("serve", "preload", "benchmark"), default="serve")
    parser.add_argument("--repeat", type=int, default=9, choices=range(1, 101), metavar="1..100")
    args = parser.parse_args()
    standby = args.action == "serve" and os.environ.get("TTS_BACKEND") == "dots"
    voice = None if standby else PocketVoice(VoiceConfig.read())
    if args.action == "preload":
        return
    if args.action == "benchmark":
        benchmark(voice, args.repeat)
        return
    if voice is not None:
        warm_stop = Event()
        for _ in voice.generate("Hello, this is Bugsy.", warm_stop):
            warm_stop.set()  # warm up prefill and the first decoder frame, then drain

    with SynthServer(("0.0.0.0", 8090), voice) as server:
        def stop(*_):
            server.stop_active()
            Thread(target=server.shutdown, daemon=True).start()
        signal.signal(signal.SIGTERM, stop)
        LOG.info("Pocket TTS idle for the Dots backend" if standby else "Pocket TTS ready at 24 kHz")
        server.serve_forever()
        server.idle.wait(5)


if __name__ == "__main__":
    main()
