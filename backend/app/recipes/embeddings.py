"""Text embeddings for duplicate detection.

Primary: ``BAAI/bge-small-en-v1.5`` through fastembed (ONNX, 384 dims, about 65 MB, downloaded
by ``make models`` into ``~/.cache/sous_chef/models/fastembed``). Fallback when the model isn't
present: hashed character 3-gram vectors (cosine over L2-normalized counts), which catch spelling
and word overlap but not meaning. ``backend_name`` says which is in use; the dedupe report shows
both.
"""

from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache
from pathlib import Path
from typing import Protocol

import numpy as np
import numpy.typing as npt

MODEL = "BAAI/bge-small-en-v1.5"
CACHE = (
    Path(os.environ.get("SOUS_CHEF_MODELS", Path.home() / ".cache" / "sous_chef" / "models"))
    / "fastembed"
)
Vec = npt.NDArray[np.float32]


class Embedder(Protocol):
    """Embeds texts as L2-normalized vectors."""

    name: str

    def embed(self, texts: list[str]) -> list[Vec]:
        """One vector per text."""


class HashedNgrams:
    """Character 3-gram hashing (2048 dims). Deterministic, no model needed."""

    name = "hashed-char-3gram"

    def __init__(self, dims: int = 2048) -> None:
        self.dims = dims

    def embed(self, texts: list[str]) -> list[Vec]:
        out = []
        for t in texts:
            v = np.zeros(self.dims, dtype=np.float32)
            s = f"  {re.sub(r'[^a-z0-9 ]', ' ', t.lower())}  "
            for i in range(len(s) - 2):
                h = int.from_bytes(
                    hashlib.blake2s(s[i : i + 3].encode(), digest_size=4).digest(), "little"
                )
                v[h % self.dims] += 1.0
            n = float(np.linalg.norm(v)) or 1.0
            out.append(v / n)
        return out


class FastEmbed:
    """fastembed ONNX model (only if already downloaded; never fetched at request time)."""

    name = MODEL

    def __init__(self) -> None:
        from fastembed import TextEmbedding

        self.model = TextEmbedding(MODEL, cache_dir=str(CACHE), local_files_only=True)

    def embed(self, texts: list[str]) -> list[Vec]:
        return [np.asarray(v, dtype=np.float32) for v in self.model.embed(texts)]


def model_present() -> bool:
    """Whether the fastembed model files are in the cache."""
    return CACHE.exists() and any(CACHE.glob("**/*.onnx"))


@lru_cache(maxsize=1)
def default_embedder() -> Embedder:
    """The model if downloaded, else the hashing fallback."""
    if os.environ.get("SOUS_CHEF_EMBEDDER") == "hash" or not model_present():
        return HashedNgrams()
    try:
        return FastEmbed()
    except Exception:  # pragma: no cover - broken cache
        return HashedNgrams()


def download() -> None:
    """Fetch the model (``make models``)."""
    os.environ.setdefault("HF_HUB_DISABLE_XET", "1")
    from fastembed import TextEmbedding

    TextEmbedding(MODEL, cache_dir=str(CACHE))


def recipe_text(name: str, ingredients: list[str]) -> str:
    """What gets embedded: the canonical name plus sorted ingredient names."""
    return f"{name}. Ingredients: {', '.join(sorted({i.lower() for i in ingredients}))}"


def cosine(a: Vec, b: Vec) -> float:
    """Cosine of two normalized vectors."""
    return float(np.dot(a, b))
