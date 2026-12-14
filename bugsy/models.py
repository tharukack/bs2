"""Download immutable checkpoint snapshots into the model volume."""

from bugsy.config import DOTS, ENCODER, THINKERS, Settings


def download(cfg):
    from huggingface_hub import snapshot_download

    repo, revision = THINKERS[cfg.thinker]
    snapshot_download(repo, revision=revision, local_dir=cfg.model_dir / cfg.thinker)
    repo, revision, file = ENCODER
    snapshot_download(repo, revision=revision, local_dir=cfg.model_dir / "encoder", allow_patterns=[file])
    if cfg.tts == "dots":
        repo, revision = DOTS
        snapshot_download(repo, revision=revision, local_dir=cfg.model_dir / "dots")


if __name__ == "__main__":
    download(Settings.read())
