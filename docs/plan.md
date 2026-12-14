# Implementation plan

1. Audit and pin the official AmphionLive, NeMo and Pocket TTS code and model snapshots.
2. Build a CPU-only Pocket TTS service, preload one voice and benchmark phrase-to-audio latency. Adapt the pinned generator so the decoder output can be read while the producer runs.
3. Inject a Pocket pool into AmphionLive's batched Talker contract. Preserve frame inference, reply overlap, yield and result injection. Keep native Dots as an opt-in backend.
4. Add a restricted gateway and an AudioWorklet test client. Carry reply IDs and playback acknowledgements across the wire.
5. Deploy the three containers with durable caches and a loopback web port. Test the audio and tool protocol with fixtures on macOS, then provide model and T4 acceptance procedures.
