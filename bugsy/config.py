"""Server-owned environment and input validation."""

from dataclasses import dataclass
from os import environ
from pathlib import Path


THINKERS = {
    "1.7B": ("AmphionLive/AmphionLive-1.0-1.7B", "12944596d746d842ad263c8604055da16349c7a7"),
    "4B": ("AmphionLive/AmphionLive-1.0-4B", "d6e0cf426d42ba80bda9b7777465d41eb74b85b9"),
}
ENCODER = (
    "nvidia/nemotron-3.5-asr-streaming-0.6b",
    "ea30d66debe3740a08b573244286791d423d6b3e",
    "nemotron-3.5-asr-streaming-0.6b.nemo",
)
DOTS = ("AmphionLive/AmphionLive-1.0-Talker", "17eeb472c61fc8394625926bc725562c5c1aae39")
POCKET_MODELS = (
    "english", "english_18m_2026-10", "english_7m_2026-10", "english_2m_2026-10",
)
BUILTIN_VOICES = ("alba", "anna", "cosette", "fantine", "javert", "jean", "marius")


def choice(env, key, default, choices):
    value = env.get(key, default)
    if value not in choices:
        raise ValueError(f"{key} must be one of {', '.join(choices)}")
    return value


def integer(env, key, default, lower, upper):
    try:
        value = int(env.get(key, default))
    except ValueError:
        value = lower - 1
    if not lower <= value <= upper:
        raise ValueError(f"{key} must be an integer from {lower} to {upper}")
    return value


def boolean(env, key, default):
    return choice(env, key, default, ("true", "false")) == "true"


@dataclass(frozen=True)
class VoiceConfig:
    model: str
    threads: int
    conditioning: str | Path
    reference: bool

    @classmethod
    def read(cls, env=environ):
        choice(env, "TTS_DEVICE", "cpu", ("cpu",))
        model = choice(env, "TTS_MODEL", "english", POCKET_MODELS)
        threads = integer(env, "TTS_CPU_THREADS", 2, 1, 32)
        reference = env.get("TTS_VOICE_REFERENCE", "")
        embedding = env.get("TTS_VOICE_EMBEDDING", "")
        if reference and embedding:
            raise ValueError("Set only one of TTS_VOICE_REFERENCE and TTS_VOICE_EMBEDDING")
        if reference or embedding:
            path = Path(reference or embedding)
            suffix = ".wav" if reference else ".safetensors"
            if path.suffix.lower() != suffix or not path.is_file():
                raise ValueError(f"Expected an existing {suffix} voice file at {path}")
            return cls(model, threads, path, bool(reference))
        return cls(model, threads, choice(env, "TTS_VOICE", "alba", BUILTIN_VOICES), False)


@dataclass(frozen=True)
class Settings:
    thinker: str
    dtype: str
    quantization: str
    tts: str
    tts_url: str
    max_sessions: int
    max_slots: int
    captions: bool
    continuation: bool
    cuda_graph: bool
    tools: bool
    tool_delay_ms: int
    metrics: bool
    phrase_min: int
    phrase_max: int
    phrase_wait_ms: int
    model_dir: Path
    origins: tuple[str, ...]

    @classmethod
    def read(cls, env=environ):
        choice(env, "THINKER_DEVICE", "cuda", ("cuda",))
        quant = choice(env, "THINKER_QUANTIZATION", "none", ("none", "nf4"))
        tts = choice(env, "TTS_BACKEND", "pocket-tts", ("pocket-tts", "dots"))
        if tts == "dots" and (env.get("TTS_VOICE_REFERENCE") or env.get("TTS_VOICE_EMBEDDING")):
            raise ValueError("Pocket voice settings require TTS_BACKEND=pocket-tts. Use DOTS_VOICE_REF for Dots")
        minimum = integer(env, "TTS_PHRASE_MIN", 24, 8, 100)
        maximum = integer(env, "TTS_PHRASE_MAX", 110, 24, 240)
        if minimum > maximum:
            raise ValueError("TTS_PHRASE_MIN must be at most TTS_PHRASE_MAX")
        return cls(
            choice(env, "THINKER_MODEL", "1.7B", THINKERS),
            choice(env, "THINKER_DTYPE", "float16", ("float16", "bfloat16")), quant, tts,
            env.get("TTS_URL", "http://tts:8090"),
            integer(env, "MAX_SESSIONS", 1, 1, 4),
            integer(env, "MAX_CONTEXT_SLOTS", 8192, 2048, 16384),
            boolean(env, "USER_CAPTIONS", "false"),
            boolean(env, "CONTEXT_CONTINUATION", "false"),
            boolean(env, "CUDA_GRAPH", "true"),
            boolean(env, "TOOL_MOCKS_ENABLED", "true"),
            integer(env, "TOOL_DELAY_MS", 1000, 0, 5000),
            boolean(env, "METRICS_ENABLED", "true"), minimum, maximum,
            integer(env, "TTS_PHRASE_WAIT_MS", 320, 80, 3000),
            Path(env.get("MODEL_DIR", "/models")),
            tuple(origin.strip() for origin in env.get("WEB_ALLOWED_ORIGINS", "").split(",") if origin.strip()),
        )
