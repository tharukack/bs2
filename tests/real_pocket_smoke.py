"""Optional CPU integration test against the real Pocket model and HTTP transport."""

from contextlib import closing
import json
from threading import Event, Thread
from time import monotonic
from uuid import uuid4

from bugsy.config import VoiceConfig
from bugsy.synth import PocketVoice, SynthServer
from bugsy.talker import SynthesisClient


def main():
    voice = PocketVoice(VoiceConfig.read())
    with SynthServer(("127.0.0.1", 0), voice) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .01}, daemon=True)
        thread.start()
        try:
            client = SynthesisClient(f"http://127.0.0.1:{server.server_port}")
            client.health()
            rid = uuid4().hex
            start = monotonic()
            with closing(client.stream(rid, "Open the Device screen and check the connection indicator.",
                                       Event())) as stream:
                first = next(stream)
                first_ms = (monotonic() - start) * 1000
                assert first[0] == b"A" and len(first[1]) > 0 and any(first[1])
                client.cancel(rid)
                cancelled = list(stream)
                assert cancelled[-1][0] == b"D"
                assert json.loads(cancelled[-1][1])["cancelled"] is True
            next_frames = list(client.stream(uuid4().hex, "The battery level is eighty-five percent.", Event()))
            assert sum(len(pcm) for kind, pcm in next_frames if kind == b"A") > 24000
            assert next_frames[-1][0] == b"D"
            print(json.dumps({"first_pcm_ms": round(first_ms, 1), "cancelled": True, "next_reply": "passed"}))
        finally:
            server.shutdown()
            thread.join()


if __name__ == "__main__":
    main()
