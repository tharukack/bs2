# Architecture and upstream audit

## Verified sources

| Component | Revision and role |
| --- | --- |
| [AmphionLive](https://github.com/AmphionTeam/AmphionLive/tree/8e3ecb2b01454370f0c544c22f98da75835af54b) | Apache-2.0 source, CUDA batched engine and native session contract |
| [AmphionLive 1.7B](https://huggingface.co/AmphionLive/AmphionLive-1.0-1.7B/tree/12944596d746d842ad263c8604055da16349c7a7) | Merged Qwen3 model with BF16 stored weights, Apache-2.0 model with MIT chat template, transformer shards plus projector and duplex-head safetensors |
| [AmphionLive 4B](https://huggingface.co/AmphionLive/AmphionLive-1.0-4B/tree/d6e0cf426d42ba80bda9b7777465d41eb74b85b9) | Same merged Hugging Face layout and license arrangement |
| [NVIDIA Nemotron 3.5 ASR Streaming 0.6B](https://huggingface.co/nvidia/nemotron-3.5-asr-streaming-0.6b/tree/ea30d66debe3740a08b573244286791d423d6b3e) | OpenMDW-1.1 model, official `.nemo` encoder, 16 kHz PCM input, attention context `[56, 1]`, 76 prime frames |
| [NeMo Speech](https://github.com/NVIDIA-NeMo/Speech/tree/097dfe9e2f55baf653b83035868bdc89849f1b47) | Streaming encoder runtime at the pin used by AmphionLive |
| [Dots Talker](https://huggingface.co/AmphionLive/AmphionLive-1.0-Talker/tree/17eeb472c61fc8394625926bc725562c5c1aae39) | Apache-2.0 model, optional reference backend using [Dots source](https://github.com/rednote-hilab/dots.tts/tree/b65ca7149fb43b8fb8d52916aa12738deda7b188) |
| [Pocket TTS](https://github.com/kyutai-labs/pocket-tts/tree/e6d97d446bb145d0f188088e8f589753354ffe09) | MIT source, package 4.0.1, official language configurations pin tokenizer, voice state and weights |
| [Pocket weights](https://huggingface.co/kyutai/pocket-tts-without-voice-cloning) | CC BY 4.0 public weights and embeddings, with separately [gated voice-cloning weights](https://huggingface.co/kyutai/pocket-tts) and [voice attribution](https://huggingface.co/kyutai/tts-voices) |

The [research paper](https://arxiv.org/abs/2612.13684) describes the model's duplex path. The source checks covered `server.py`, `batched_server.py`, `batched_engine.py`, the pool and worker in `talker.py`, model precision, PCM ingress, tool hold and insertion, continuation, web capture and playback worklets, and the alternate MLX Audio Talker. The MLX adapter has clause and streaming paths, but uses a different frame contract and is specific to Apple Silicon.

## Runtime design

The gateway embeds the upstream `BatchedServer` as a model host. It uses the native 80 ms frame loop, encoder, projector, reply tokens, tool-envelope parser, yield head and acoustic replay, result insertion, and context management. The configured `AMPHIONLIVE_CUDA_DTYPE` selects FP16 or BF16 before the loader is imported. The optional merged-checkpoint NF4 switch uses the upstream bitsandbytes branch. FP8 exports are outside this integration.

The Pocket pool supplies the same session lifecycle and send/poll contract as the native TalkerPool. Pocket mode uses `load_model(..., with_dots=False)` and supplies an initialized pool, so the Dots worker and its GPU weights never start. Pocket receives only decoded native speech tokens. A phrase buffer keeps text ordered, avoids splitting decimal numbers and common abbreviations at their dots, protects incomplete words and flushes after a configurable wait or response end. Pocket's `generate_audio_stream()` takes a complete phrase and yields PCM as it runs. Prosody across phrases can differ from continuous native Dots.

A separate CPU sidecar isolates Pocket's NumPy 2 requirement from the pinned AmphionLive and NeMo NumPy 1.26 environment. It preloads a process-wide model and configured voice state. One synthesis request runs at a time. A dedicated voice-server worker reads the local HTTP stream independently of the GPU loop. Session admission is configurable, but multiple simultaneous speaking sessions share that single CPU worker. Test single-session latency first.

The Pocket pool bounds decoded text and pending PCM. It sends up to approximately 800 ms ahead of the browser's rendered sample acknowledgements. The browser starts after an 80 ms prime or at end-of-clip for short audio and uses a bounded AudioWorklet queue. Native yield cancels current and queued replies. The pool invalidates output immediately, clears pending work and sends a sidecar stop request. Pocket checks its stop flag between latent steps and drains the decoder, so one in-progress step, text prefill and any already submitted decoder work can outlast the cancellation. Browser cancellation clears buffered audio at the worklet boundary.

Pocket holds the native reply open after text completion until playback consumes the final samples, or until a bounded drain timeout. This gives the native yield head time to interrupt audible speech. Acknowledgements track rendered samples and give a conservative complete-phrase prefix on cancellation. The checkpoint has already generated tokens in its live KV cache, and the integration preserves upstream yield and replay instead of editing that cache. Word-level audible alignment is unavailable. The browser transcript displays generated words and marks an interrupted reply. Opt-in continuation uses the upstream reopen path and tail-trimming policy. Exhaustion without continuation ends the session with a browser error. Captions are useful if testing transcript-based continuation.

The tool registry is server-owned. The UI can observe calls, errors and simulated results. Native tools are excluded from the custom prompt, and any unregistered call generated by the model is rejected. Results use the upstream `result done` or `result failed` insertion path and the original call frame. The native hold policy can put a result behind a newer user turn. The delay runs asynchronously and leaves voice input active.

## Upstream patch

The checked [patch script](../scripts/patch_amphion.py) runs at voice-image build time against the pinned source.

- `batched_server.py` exposes its existing argument parser to the embedded host. The original CLI still uses the same parser.
- `batched_engine.py` adds optional Pocket PCM, reply IDs, drain and cancellation events, VAD observations, and context/timing telemetry for the gateway. The original upstream wire path keeps its existing events.
- `long_session.py` marks a previously logged reply as cut when its queued playback is cancelled.

Pocket TTS uses the public API at its pinned commit. Neither model is retrained, and the project stores no model weights in source control.
