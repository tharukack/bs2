"""Create the upstream batched server with an injected Talker and restricted sessions."""

from os import environ
from pathlib import Path
import subprocess

from bugsy.config import ENCODER, THINKERS
from bugsy.talker import PocketPool, SynthesisClient
from bugsy.tools import SCHEMAS

INSTRUCTIONS = (
    "You are Bugsy, a calm, friendly Australian English voice assistant for a synthetic HeartBug demo. "
    "Keep spoken answers brief and clear. Use registered tools for device status, recordings, screen navigation "
    "and help when they are available. State when a tool fails or cannot provide an answer. "
    "All records and actions in this demonstration are simulated. Use only the supplied demo data."
)


class NativeRuntime:
    def __init__(self, cfg):
        environ["AMPHIONLIVE_CUDA_DTYPE"] = cfg.dtype
        environ["AMPHIONLIVE_THINKER_NF4"] = "1" if cfg.quantization == "nf4" else "0"
        import torch

        if not torch.cuda.is_available():
            raise RuntimeError("CUDA is unavailable. Check the NVIDIA driver and Docker GPU reservation")
        capability = torch.cuda.get_device_capability()
        if capability < (7, 5):
            raise RuntimeError("A Turing-class (SM 7.5) or newer NVIDIA GPU is required")
        if cfg.dtype == "bfloat16" and capability < (8, 0):
            raise RuntimeError("Native BF16 requires Ampere or newer. Use THINKER_DTYPE=float16 on T4")

        import yaml
        from amphionlive1.batched_server import BatchedServer, argument_parser, apply_decode_preset
        from amphionlive1.talker import mimo_decode
        from amphionlive1.tool_hold import hold_for_session

        checkpoint = cfg.model_dir / cfg.thinker
        encoder = cfg.model_dir / "encoder" / ENCODER[2]
        for path in (checkpoint / "duplex_config.json", encoder):
            if not path.is_file():
                raise RuntimeError(f"Missing checkpoint file {path}. Run docker compose run --rm voice python -m bugsy.models")
        free, _ = torch.cuda.mem_get_info()
        minimum = (7 if cfg.thinker == "1.7B" else 12) + (4 if cfg.tts == "dots" else 0)
        if cfg.quantization == "none" and free < minimum * 1024**3:
            raise RuntimeError(f"Only {free / 1024**3:.1f} GiB GPU memory free. This setup requires at least {minimum} GiB to start")
        path = Path("/tmp/bugsy-model.yaml")
        model = {"encoder_path": str(encoder), "att_context_size": [56, 1], "encoder_prime_frames": 76,
                 "fusion_dim": 1024, "fusion_window_frames": 38, "talker_bridge": False}
        flags = ["--checkpoint", str(checkpoint), "--config", str(path), "--max-sessions", str(cfg.max_sessions),
                 "--max-slots", str(cfg.max_slots), "--cpu-threads", "2"]
        if not cfg.cuda_graph:
            flags += ["--no-cuda-graph", "--no-encoder-cuda-graph"]
        if cfg.continuation:
            flags += ["--continuation", "--continue-budget", str(min(2000, cfg.max_slots // 4))]
        if cfg.captions:
            flags += ["--user-asr", "--asr-language", "en-US"]
        pool = None
        if cfg.tts == "pocket-tts":
            client = SynthesisClient(cfg.tts_url)
            client.health()
            pool = PocketPool(client, (cfg.phrase_min, cfg.phrase_max, cfg.phrase_wait_ms / 1000))
            flags += ["--talker-procs", "0"]
        else:
            dots = cfg.model_dir / "dots"
            if not (dots / "config.json").is_file():
                raise RuntimeError("Missing Dots weights. Download with TTS_BACKEND=dots")
            model["dots_path"] = str(dots)
            voice = environ.get("DOTS_VOICE_REF") or "voices/ts004-reference.wav"
            if not Path(voice).is_file():
                raise RuntimeError(f"Missing Dots voice file {voice}")
            flags += ["--talker-procs", "1", "--talker-mode", "process", "--voice-ref", voice]
        path.write_text(yaml.safe_dump(model))
        args = argument_parser().parse_args(flags)
        apply_decode_preset(args)
        args.assistant_instructions = ""
        try:
            with torch.no_grad():
                self.server = BatchedServer(args, talker=pool, start=False)
        except Exception as exc:
            if pool is not None:
                pool.shutdown()
            if isinstance(exc, torch.cuda.OutOfMemoryError):
                raise RuntimeError("GPU memory exhausted while loading or warming up. Reduce context or sessions") from exc
            raise
        if pool is not None:
            pool.decode = lambda ids: mimo_decode(self.server.model, ids)
        self.engine = self.server.engine
        self.engine.bugsy_events = True
        self.pool = pool
        self.torch, self.cfg = torch, cfg
        self.hold_for_session = hold_for_session
        self.engine.start()

    @property
    def metadata(self):
        return {
            "thinker": THINKERS[self.cfg.thinker][0],
            "dtype": self.cfg.dtype, "quantization": self.cfg.quantization,
            "tts": self.cfg.tts, "input_sample_rate": 16000,
            "output_sample_rate": 24000 if self.pool else 48000,
            "captions": self.cfg.captions, "tools": self.cfg.tools, "metrics": self.cfg.metrics,
        }

    def open(self, emit):
        from amphionlive1.layout import SessionTools

        # Keep the checkpoint's template/control IDs, and give its native tool generator only mock schemas.
        blocked = [s["name"] for s in self.server.layout.contract["tool_schemas"]]
        tools = SessionTools([item["function"] for item in SCHEMAS], blocked) if self.cfg.tools else None
        mode = "delegation" if self.cfg.tools else "qa"
        system = self.server.layout.system_text(mode, (), instructions=INSTRUCTIONS, base_prompt=False)
        voice = self.server.args.voice_ref if self.pool is None else None
        return self.engine.open(emit, mode=mode, voice=voice, session_tools=tools, system_text=system)

    def hold(self):
        return self.hold_for_session(self.server.args, self.server.decode_settings())

    def mic(self, sid, pcm16, hold, now):
        import numpy as np

        pcm = np.frombuffer(pcm16, dtype="<i2").astype(np.float32) / 32768
        hold.audio(pcm, now)
        if self.engine.inbox.qsize() >= 100:
            raise RuntimeError("Inference is not keeping up with microphone input")
        self.engine.audio(sid, self.torch.from_numpy(pcm))

    def insert(self, sid, item):
        self.engine.insert(sid, *item)

    def progress(self, sid, rid, samples):
        if self.pool is not None:
            self.pool.progress(sid, rid, samples)

    def pcm(self, audio):
        return (audio.clamp(-1, 1) * 32767).round().to(self.torch.int16).numpy().astype("<i2").tobytes()

    def diagnostics(self):
        status = self.engine.status()
        free, total = self.torch.cuda.mem_get_info()
        try:
            result = subprocess.run(["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
                                    capture_output=True, text=True, check=True, timeout=1)
            gpu_util = int(result.stdout.splitlines()[0])
        except (OSError, ValueError, IndexError, subprocess.SubprocessError):
            gpu_util = None
        return {key: status[key] for key in ("active_sessions", "encoder_ms_p50", "encoder_ms_p99", "frame_ms_p99")} | {
            **getattr(self.engine, "bugsy_encoder_span", {}),
            "thinker_start_ms": getattr(self.engine, "bugsy_thinker_start_ms", None),
            "gpu_util_percent": gpu_util,
            "gpu_used_mib": (total - free) // 1024**2,
            "gpu_total_mib": total // 1024**2,
            **(self.pool.status() if self.pool is not None else {}),
        }

    def close(self, sid):
        self.engine.close(sid)

    def shutdown(self):
        self.engine.stop()
        if self.server.talker is not None:
            self.server.talker.shutdown()
