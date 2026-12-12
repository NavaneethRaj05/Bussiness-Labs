"""Lightweight deterministic text embeddings with optional sentence-transformers backend."""

from __future__ import annotations

import hashlib
import os
import re
from functools import lru_cache

import numpy as np

EMBED_DIM = 384
TOKEN_RE = re.compile(r"[a-z0-9]{2,}")


def _char_ngrams(token: str, n: int = 3) -> list[str]:
    if len(token) <= n:
        return [token]
    return [token[i : i + n] for i in range(len(token) - n + 1)]


@lru_cache(maxsize=1)
def _load_st_model():
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer("all-MiniLM-L6-v2")


def embed_text(text: str) -> list[float]:
    """Return a unit-normalized 384-d vector for semantic similarity search."""
    if os.getenv("KB_EMBEDDER", "hash") == "st":
        model = _load_st_model()
        vec = model.encode(text, normalize_embeddings=True)
        return [float(x) for x in vec]

    vec = np.zeros(EMBED_DIM, dtype=np.float32)
    tokens = TOKEN_RE.findall(text.lower())
    if not tokens:
        return vec.tolist()

    for tok in tokens:
        # Word-level hash gets higher weight than character trigrams.
        h = int.from_bytes(hashlib.blake2b(tok.encode("utf-8"), digest_size=4).digest(), "little")
        idx = h % EMBED_DIM
        sign = 1.0 if ((h >> 16) & 1) == 0 else -1.0
        vec[idx] += 2.0 * sign

        for gram in _char_ngrams(tok, 3):
            gh = int.from_bytes(
                hashlib.blake2b(gram.encode("utf-8"), digest_size=4).digest(), "little"
            )
            gidx = gh % EMBED_DIM
            gsign = 1.0 if ((gh >> 16) & 1) == 0 else -1.0
            vec[gidx] += 0.5 * gsign

    norm = float(np.linalg.norm(vec))
    if norm > 0:
        vec /= norm
    return [round(float(x), 6) for x in vec]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    va = np.asarray(a, dtype=np.float32)
    vb = np.asarray(b, dtype=np.float32)
    denom = float(np.linalg.norm(va) * np.linalg.norm(vb))
    if denom == 0.0:
        return 0.0
    return float(np.dot(va, vb) / denom)
