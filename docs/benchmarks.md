# Verification and EC2 acceptance

## Local verification

Fourteen Python tests and two AudioWorklet tests passed. The headless Chrome smoke passed with a fake microphone, scripted duplex runtime, interruption, tool output, mute and stop. The real Pocket HTTP smoke passed streaming, cancellation and subsequent synthesis. Both Compose variants parsed, the CPU and web images built, and the upstream patch applied and compiled. Docker Desktop completed the AMD64 CUDA dependency installation and original patch layer but failed to export the image while local storage was critically low. T4 model inference, real native tool selection, long conversation and audible user interruption remain EC2 checks.

The real Pocket benchmark on Apple Silicon in Docker Desktop measured a 125.57 ms first-chunk P50 and 129.68 ms P95 over six post-warm-up phrases, with RTF P50 0.62 and P95 0.76. This is CPU-only local data.

## Hardware acceptance on EC2

Run the CPU benchmark and optional real service smoke test:

```bash
docker compose run --rm --no-deps tts python -m bugsy.synth benchmark --repeat 30
docker compose run --rm --no-deps -v "$PWD/tests:/tests:ro" tts python /tests/real_pocket_smoke.py
```

Stop the live voice service before the isolated Thinker benchmark so it has the full GPU:

```bash
docker compose stop web voice
docker compose run --rm --no-deps -v "$PWD/scripts:/checks:ro" voice python /checks/benchmark_thinker.py
docker compose up -d --wait --wait-timeout 900
```

The Thinker benchmark measures single-row CUDA decode time on synthetic cache state at three context positions. Browser calls measure the complete acoustic path.

- **First response and continuity.** Start a fresh call and say “Hello Bugsy, how are you?” Then ask “Explain how HeartBug connects for thirty seconds.” Repeat short and long replies ten times. Save browser and server P50/P95/P99 and underrun totals. Targets are under 700 ms from the end of speech to first output where practical, under 200 ms for the first Pocket chunk, and a Pocket RTF below 0.33.
- **Interruption.** Ask for a long explanation, then speak over it and say “Wait, one sentence please.” Confirm the worklet silences previously buffered audio and the next reply plays. Repeat mid-phrase, across a phrase boundary, and while a tool finishes. A short acknowledgement or a pause mid-sentence should not cause a false interruption. Aim for under 150 ms from the model's yield event to the playback stop. Also record utterance-onset-to-yield with a local recording if that delay matters for the evaluation.
- **Tools.** Ask whether the HeartBug is connected, ask for the latest recording, say “show the recordings screen,” and ask how to connect. Repeat at `TOOL_DELAY_MS=0`, `500`, `1000`, `3000` and `5000`. Ask a second question during an outstanding tool call. Verify results in the tool panel and native `input.read` events. Tool quality depends on the model actually selecting the appropriate registered function.
- **Long call.** Hold a conversation for at least five minutes using the default context. Track context utilisation, memory, CPU, underruns and warnings. Separately test `MAX_CONTEXT_SLOTS=2048` to force a clear exhaustion message and a successful restart. In another run test `CONTEXT_CONTINUATION=true` with captions enabled.
- **Resource usage.** Record `docker stats` and `nvidia-smi --query-gpu=timestamp,name,memory.used,utilization.gpu --format=csv -l 1`. Compare Pocket and Dots as separate deployments. Only voice has a GPU reservation. The browser shows voice-process CPU and resident memory. Use Docker stats for the CPU sidecar and total container usage.

Server timestamps use a monotonic clock. Browser output timing is estimated using the AudioContext output timestamp and the smallest clock-probe RTT. The VAD boundary is the receipt time of the last classified 80 ms speech block, so it can differ from the acoustic end of an utterance. An utterance that overlaps a reply may have no first-output figure. Queue metrics are reported independently by voice server and browser. Pocket generation duration includes stream delivery and can increase under backpressure. Percentiles are rolling, with sample counts in diagnostics. Use external playback capture to validate audible timing on the target machine.

## Troubleshooting

- **CUDA or driver unavailable.** Run the Docker GPU probe from the README and verify Linux AMD64, GPU reservation and the NVIDIA driver.
- **GPU memory exhausted.** Check `nvidia-smi`. Use 1.7B FP16, one session and Pocket. Try a smaller context or disabling CUDA graphs to isolate warm-up memory issues. Eager execution can increase frame time.
- **Missing checkpoints.** Run the downloader after changing Thinker size or enabling Dots. Check named volumes and image startup logs. An HTTP 401 for the gated Pocket weights is expected with no token when the loader falls back to the public checkpoint. Reference WAV conditioning needs the gated checkpoint.
- **Playback stalls.** Inspect encoder timings, Thinker backlog, Pocket generation RTF and browser underruns. Test the smaller official Pocket variants or try reserving more CPU capacity.
- **Microphone unavailable.** A remote HTTP page is normally ineligible for browser microphone capture. For the local fixture use `localhost`. Also check site microphone permissions and operating-system input selection.
