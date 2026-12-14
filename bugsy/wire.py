"""Binary framing shared by the HTTP synthesiser and browser gateway."""

import json
import struct

RECORD = struct.Struct("!cI")
BROWSER_AUDIO = struct.Struct("!QI")  # uint64 reply ID, uint32 sample offset


def record(kind, payload):
    return RECORD.pack(kind, len(payload)) + payload


def json_record(kind, payload):
    return record(kind, json.dumps(payload, separators=(",", ":")).encode())


def records(stream):
    while header := stream.read(RECORD.size):
        if len(header) != RECORD.size:
            raise OSError("Incomplete TTS record header")
        kind, size = RECORD.unpack(header)
        if size > 16384 or kind not in {b"A", b"D", b"E"}:
            raise OSError("Invalid TTS record")
        payload = stream.read(size)
        if len(payload) != size:
            raise OSError("Incomplete TTS record")
        yield kind, payload
        if kind in {b"D", b"E"}:
            return
    raise OSError("TTS stream closed before its terminal record")


def percentiles(samples):
    if not samples:
        return {}
    values = sorted(samples)
    return {f"p{p}": round(values[max(0, (len(values) * p + 99) // 100 - 1)], 2) for p in (50, 95, 99)}
