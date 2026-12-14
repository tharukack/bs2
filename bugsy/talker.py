"""Pocket implementation of the BatchedEngine TalkerPool/SessionTalker contract."""

from collections import deque
from contextlib import closing
from dataclasses import dataclass, field
import http.client
import json
import logging
from threading import Condition, Event, Thread
from time import monotonic
from urllib.parse import urlsplit
from uuid import uuid4

from bugsy.phrases import PhraseBuffer
from bugsy.wire import records

LOG = logging.getLogger(__name__)
RATE = 24000
MAX_LEAD = RATE * 8 // 10
MAX_BUFFER = RATE * 2
MAX_PENDING_CHARS = 4000


class SynthesisClient:
    def __init__(self, url):
        target = urlsplit(url)
        if target.scheme != "http" or not target.hostname or target.path not in ("", "/"):
            raise ValueError("TTS_URL must be an internal HTTP origin")
        self.host, self.port = target.hostname, target.port or 80

    def connect(self):
        return http.client.HTTPConnection(self.host, self.port, timeout=8)

    def health(self):
        with closing(self.connect()) as conn:
            conn.request("GET", "/health")
            if conn.getresponse().status != 200:
                raise RuntimeError("Pocket TTS service is unhealthy")

    def cancel(self, rid):
        try:
            with closing(self.connect()) as conn:
                conn.request("DELETE", f"/synthesis/{rid}")
                conn.getresponse().close()
        except (OSError, http.client.HTTPException):
            LOG.warning("Pocket TTS cancellation request could not reach the sidecar")

    def stream(self, rid, phrase, stop):
        for attempt in range(12):
            if stop.is_set():
                return
            with closing(self.connect()) as conn:
                conn.request("POST", f"/synthesis/{rid}", json.dumps({"text": phrase}).encode(),
                             {"Content-Type": "application/json"})
                with closing(conn.getresponse()) as response:
                    if response.status == 200:
                        yield from records(response)
                        return
                    if response.status != 409 or attempt == 11:
                        raise OSError(f"Pocket TTS responded with HTTP {response.status}")
            stop.wait(.05)


@dataclass
class Reply:
    rid: int
    buffer: PhraseBuffer
    token_ids: list[int] = field(default_factory=list)
    decoded: str = ""
    pcm: deque = field(default_factory=deque)
    buffered: int = 0
    sent: int = 0
    played: int = 0
    finished: bool = False
    closed: bool = False
    end_sent: bool = False
    playing_job: str | None = None
    stop: Event = field(default_factory=Event)
    drain_deadline: float = 0
    generated: int = 0
    phrases: list[tuple[str, int]] = field(default_factory=list)
    error: str | None = None


class SessionTalker:
    def __init__(self, pool, sid):
        self.pool, self.sid = pool, sid
        self.replies = {}
        self.events = deque()
        self.next_reply_at = 0.0

    def send(self, message):
        pool = self.pool
        kind = message[0]
        if kind in {"frame", "next_patch", "tool_wait"}:
            return
        with pool.changed:
            rid = message[1]
            if kind == "start":
                self.replies[rid] = Reply(rid, PhraseBuffer(*pool.phrase_settings))
            elif kind == "yield":
                for reply in list(self.replies.values()):
                    self.cancel(reply, "yield")
                self.next_reply_at = 0
            elif rid in self.replies:
                reply = self.replies[rid]
                if kind == "token" and not reply.stop.is_set():
                    reply.token_ids.append(message[2])
                    decoded = pool.decode(reply.token_ids)
                    if not decoded.endswith("\ufffd") and decoded.startswith(reply.decoded):
                        reply.buffer.append(decoded[len(reply.decoded):], monotonic())
                        reply.decoded = decoded
                    # Limit non-spoken or unbroken text and backlog independently of the PCM queue.
                    if len(reply.buffer.pending) > MAX_PENDING_CHARS or len(reply.token_ids) > 4096:
                        self.cancel(reply, "tts_error")
                        self.events.append(("metrics", rid, {"error": "Speech input exceeded the Talker buffer"}))
                elif kind == "finished":
                    reply.finished = True
                elif kind == "end":
                    self.cancel(reply, "cut")
            pool.changed.notify_all()

    def cancel(self, reply, reason):
        reply.stop.set()
        reply.pcm.clear()
        reply.buffer.pending = ""
        self.replies.pop(reply.rid, None)
        if reply.playing_job:
            self.pool.cancel_jobs.append(reply.playing_job)
        heard = " ".join(phrase for phrase, end in reply.phrases if end <= reply.played)
        self.events.extend((("cancel", reply.rid, reason, reply.played, heard), ("done", reply.rid, reason)))

    def poll(self):
        with self.pool.changed:
            result = list(self.events)
            self.events.clear()
            first = next(iter(self.replies.values()), None)
            now = monotonic()
            if first is None or now < self.next_reply_at:
                return result
            while first.pcm and first.sent - first.played + len(first.pcm[0]) // 2 <= MAX_LEAD:
                pcm = first.pcm.popleft()
                n = len(pcm) // 2
                result.append(("audio24", first.rid, first.sent, pcm))
                first.sent += n
                first.buffered -= n
            if first.closed and not first.pcm:
                if not first.end_sent:
                    first.end_sent = True
                    first.drain_deadline = now + 4
                    if first.sent:
                        result.append(("end24", first.rid, first.sent))
                if first.played >= first.sent or now >= first.drain_deadline:
                    self.replies.pop(first.rid)
                    if first.played < first.sent:
                        result.append(("cancel", first.rid, "playback_timeout"))
                    if first.error:
                        result.append(("metrics", first.rid, {"error": first.error}))
                        result.append(("cancel", first.rid, "tts_error"))
                    result.append(("done", first.rid, "tts_error" if first.error else "eos"))
                    if first.sent:
                        self.next_reply_at = now + .12
            self.pool.changed.notify_all()
            return result

    def progress(self, rid, samples):
        reply = self.replies.get(rid)
        if reply is not None and reply.played <= samples <= reply.sent:
            reply.played = samples


class PocketPool:
    # The upstream engine only pauses CUDA Talker threads when ASR is behind.
    thread = False

    def __init__(self, client, phrase_settings, decode=None):
        self.client, self.phrase_settings, self.decode = client, phrase_settings, decode
        self.sessions = {}
        self.changed = Condition()
        self.cancel_jobs = deque()
        self.active = True
        self.threads = [
            Thread(target=self._serve, daemon=True, name="pocket-stream"),
            Thread(target=self._cancel, daemon=True, name="pocket-cancel"),
        ]
        for thread in self.threads:
            thread.start()

    def open(self, sid, voice=None, tags=False):
        with self.changed:
            session = SessionTalker(self, sid)
            self.sessions[sid] = session
            return session

    def close(self, sid):
        with self.changed:
            session = self.sessions.pop(sid, None)
            if session is not None:
                for reply in list(session.replies.values()):
                    session.cancel(reply, "session_end")
            self.changed.notify_all()

    def collect(self):
        pass  # events are already in session-owned queues

    def has_output(self, sid):
        with self.changed:
            session = self.sessions.get(sid)
            return session is not None and bool(session.events or session.replies)

    def status(self):
        with self.changed:
            return {"backend": "pocket-tts", "queued_audio_ms": round(sum(
                reply.buffered * 1000 / RATE
                for session in self.sessions.values() for reply in session.replies.values()
            ), 1)}

    def progress(self, sid, rid, samples):
        with self.changed:
            session = self.sessions.get(sid)
            if session is not None:
                session.progress(rid, samples)

    def shutdown(self):
        for sid in list(self.sessions):
            self.close(sid)
        with self.changed:
            self.active = False
            self.changed.notify_all()
        for thread in self.threads:
            thread.join(9)

    def _cancel(self):
        while True:
            with self.changed:
                self.changed.wait_for(lambda: self.cancel_jobs or not self.active)
                if not self.cancel_jobs:
                    return
                job = self.cancel_jobs.popleft()
            self.client.cancel(job)

    def _pick(self):
        now = monotonic()
        for session in self.sessions.values():
            reply = next(iter(session.replies.values()), None)
            if reply is None or reply.closed or now < session.next_reply_at:
                continue
            if reply.buffered >= MAX_LEAD:
                continue
            phrase = reply.buffer.take(now, reply.finished)
            if phrase and len(phrase) <= 300:
                reply.playing_job = uuid4().hex
                session.events.append(("metrics", reply.rid, {"phrase_ready_ms": now * 1000}))
                return session, reply, phrase
            if phrase:
                reply.error = "A speech phrase exceeded the configured request limit"
                reply.closed = True
            elif reply.finished:
                reply.closed = True
        return None

    def _serve(self):
        while True:
            with self.changed:
                if not self.active:
                    return
                job = self._pick()
                if job is None:
                    self.changed.wait(.025 if self.sessions else None)
                    continue
            self._synthesise(*job)

    def _synthesise(self, session, reply, phrase):
        start = monotonic()
        first = None
        job = reply.playing_job
        with self.changed:
            if not reply.stop.is_set():
                session.events.append(("metrics", reply.rid, {"synthesis_submitted_ms": start * 1000}))
        try:
            with closing(self.client.stream(job, phrase, reply.stop)) as stream:
                for kind, payload in stream:
                    if reply.stop.is_set():
                        return
                    if kind == b"E":
                        raise OSError(json.loads(payload)["message"])
                    if kind == b"D":
                        data = json.loads(payload)
                        data["first_audio_ms"] = first
                        with self.changed:
                            if not reply.stop.is_set():
                                if data.get("audio_ms", 0) > 0:
                                    reply.phrases.append((phrase, reply.generated))
                                session.events.append(("metrics", reply.rid, data))
                        return
                    if not payload or len(payload) % 2 or len(payload) > 3840:
                        raise OSError("Invalid PCM record from Pocket TTS")
                    if first is None:
                        first = (monotonic() - start) * 1000
                    size = len(payload) // 2
                    with self.changed:
                        if not self.changed.wait_for(
                            lambda: reply.stop.is_set() or reply.buffered + size <= MAX_BUFFER, timeout=5
                        ):
                            raise OSError("Playback stopped consuming speech")
                        if reply.stop.is_set():
                            return
                        reply.pcm.append(payload)
                        reply.buffered += size
                        reply.generated += size
        except (OSError, ValueError, KeyError, http.client.HTTPException) as error:
            LOG.warning("Speech synthesis failed for reply %s: %s", reply.rid, error)
            with self.changed:
                if not reply.stop.is_set():
                    reply.error = str(error)
                    reply.closed = True
        finally:
            with self.changed:
                reply.playing_job = None
                self.changed.notify_all()
