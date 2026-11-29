"""Download voice models into the model cache (``make models``).

Models are NOT committed. They go to ``$SOUS_CHEF_MODELS`` (default ``~/.cache/sous_chef/models``):
- faster-whisper STT models (CTranslate2 int8-ready), from Hugging Face ``Systran/faster-whisper-*``.
- Piper TTS voices, from Hugging Face ``rhasspy/piper-voices``.

Silero VAD is small and vendored in ``backend/app/voice/models/`` instead.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

# Plain HTTPS downloads via the CDN; the Xet transfer protocol needs extra hosts some
# sandboxed networks don't allow.
os.environ.setdefault("HF_HUB_DISABLE_XET", "1")

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from app.voice.models import (  # noqa: E402
    PIPER_VOICES,
    WHISPER_MODELS,
    model_dir,
    piper_voice_paths,
    whisper_model_path,
)


def fetch_piper(voice: str) -> Path:
    """Download a Piper voice (.onnx + .onnx.json)."""
    from huggingface_hub import hf_hub_download

    onnx, cfg = piper_voice_paths(voice)
    rel = PIPER_VOICES[voice]
    for path, name in ((onnx, f"{rel}.onnx"), (cfg, f"{rel}.onnx.json")):
        if not path.exists():
            got = hf_hub_download("rhasspy/piper-voices", name, local_dir=model_dir() / "piper")
            print(f"  {name} -> {got}")
    return onnx


def fetch_whisper(size: str) -> Path:
    """Download a faster-whisper model snapshot."""
    from huggingface_hub import snapshot_download

    target = whisper_model_path(size)
    if not (target / "model.bin").exists():
        snapshot_download(WHISPER_MODELS[size], local_dir=target)
    print(f"  whisper {size} -> {target}")
    return target


def main(argv: list[str] | None = None) -> int:
    """CLI."""
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--whisper", nargs="*", default=["base.en"], help="whisper sizes")
    ap.add_argument("--piper", nargs="*", default=list(PIPER_VOICES), help="piper voices")
    args = ap.parse_args(argv)
    print(f"model dir: {model_dir()}")
    for v in args.piper:
        fetch_piper(v)
    for s in args.whisper:
        fetch_whisper(s)
    from app.recipes.embeddings import download

    print("embedding model for duplicate detection (BAAI/bge-small-en-v1.5)")
    download()
    return 0


if __name__ == "__main__":
    sys.exit(main())
