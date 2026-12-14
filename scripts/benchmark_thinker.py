"""Single-row Thinker decode timing on the configured production model and cache."""

import json
import os
from time import perf_counter

from bugsy.config import ENCODER, Settings
from bugsy.wire import percentiles


def main():
    cfg = Settings.read()
    os.environ["AMPHIONLIVE_CUDA_DTYPE"] = cfg.dtype
    os.environ["AMPHIONLIVE_THINKER_NF4"] = "1" if cfg.quantization == "nf4" else "0"
    import torch
    from amphionlive1.batched_thinker import BatchedThinker
    from amphionlive1.model import load_model

    torch.set_num_threads(2)
    if not torch.cuda.is_available():
        raise SystemExit("This benchmark requires the Linux CUDA deployment")
    model_config = {"encoder_path": str(cfg.model_dir / "encoder" / ENCODER[2]),
                    "att_context_size": [56, 1], "encoder_prime_frames": 76,
                    "fusion_dim": 1024, "fusion_window_frames": 38, "attn_implementation": "sdpa"}
    with torch.no_grad():
        start = perf_counter()
        model, _ = load_model(model_config, str(cfg.model_dir / cfg.thinker), "cuda", with_dots=False)
        thinker = BatchedThinker(model, max_rows=1, max_len=cfg.max_slots, cuda_graph=cfg.cuda_graph)
        if cfg.cuda_graph:
            thinker.capture_all()
        torch.cuda.synchronize()
        startup = perf_counter() - start
        results = {}
        for context in sorted({128, cfg.max_slots // 2, cfg.max_slots - 128}):
            thinker.reset_row(0)
            thinker.pos[0] = context
            row = {"row": 0, "token": model.im_start, "yield_in": False, "user": None,
                   "closed": False, "bias": 0.0}
            samples = []
            for step in range(80):
                before = perf_counter()
                row["token"] = thinker.step([row], 1)[0][0]
                torch.cuda.synchronize()
                if step >= 8:
                    samples.append((perf_counter() - before) * 1000)
            results[context] = percentiles(samples)
    print(json.dumps({"model": cfg.thinker, "dtype": cfg.dtype, "gpu": torch.cuda.get_device_name(),
                      "startup_seconds": startup, "thinker_step_ms": results,
                      "peak_torch_allocated_mib": torch.cuda.max_memory_allocated() // 1024**2}, indent=2))


if __name__ == "__main__":
    main()
