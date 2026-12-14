# Browser protocol

Connect to same-origin `/ws` using WebSocket. The public port comes from Nginx. `GET /status` provides model and format metadata. `GET /health` can be used for readiness.

## Client to server

| Frame | Payload |
| --- | --- |
| JSON `session.start` | First message, with no required options |
| Binary microphone audio | Exactly 640 bytes of little-endian mono PCM16 per 20 ms at 16 kHz. While muted, the client transmits silence so the Thinker clock continues. |
| JSON `audio.played` | `rid` as a decimal string and cumulative rendered source-rate `samples` for that reply |
| JSON `clock.ping` | Client correlation `id`, echoed by the server |
| JSON `session.end` | End this conversation and release resources |

## Server to client

- `session.ready` includes model, enabled features and audio rates. `session.ended` completes the call.
- `reply.started`, `reply.text` (`delta`), `reply.done`, `yield` and `user.text` use the underlying AmphionLive event meanings. The gateway adds reply IDs when known. `user.speech.started` and `user.speech.ended` are native VAD observations.
- `audio.start` declares a reply's first audio. Every binary audio packet has a 12-byte big-endian header consisting of unsigned 64-bit reply ID and unsigned 32-bit offset in source-rate samples. The remainder is little-endian mono PCM16. Sample rate is 24 kHz for Pocket or 48 kHz for Dots. Offsets start at zero and increase by the number of samples sent.
- `audio.end` declares the final offset. `audio.cancel` clears an individual `rid` or, if `through` is present, all IDs up to and including that value. The optional `played_samples` and `played_text` reflect the last render acknowledgement and complete Pocket phrases. These fields are approximate around a barge-in.
- `tool.call`, `tool.result`, and `tool.error` share a per-session `id`. `input.read` reflects a native model insert. `tool.held` and `tool.released` reflect upstream result deferral.
- `stats`, `tts.stats`, and `metrics.updated` carry measured telemetry. `clock.pong` supplies server monotonic milliseconds for clock offset estimation. `session.continued` identifies a context reopen. `error` includes a user-readable message.

The private CPU service answers `POST /synthesis/<id>` with a stream of records. Each record is one ASCII type byte and a four-byte big-endian payload length. `A` holds up to 80 ms of 24 kHz PCM16, `D` holds completion metrics as JSON, and `E` holds an error as JSON. `DELETE /synthesis/<id>` cancels generation. Only the internal voice service uses this protocol.
