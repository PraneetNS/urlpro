"""Small multilingual CPU embedding model for ranking paragraph rewrites.

No external AI APIs. Runs locally on CPU via ONNX Runtime (fastembed).
Embeddings are ONLY used to rank rewrite importance — never to dismiss an edit.
"""

from __future__ import annotations

import math
import os
from collections.abc import Sequence
from functools import lru_cache

from fastembed import TextEmbedding

MODEL_NAME = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"


@lru_cache(maxsize=1)
def get_embedder() -> TextEmbedding:
    cache_dir = os.environ.get("FASTEMBED_CACHE_PATH") or None
    return TextEmbedding(model_name=MODEL_NAME, cache_dir=cache_dir)


def embed_texts(texts: list[str]) -> list[list[float]]:
    if not texts:
        return []
    embedder = get_embedder()
    return [vec.tolist() for vec in embedder.embed(texts)]


def cosine_similarity(vec_a: Sequence[float], vec_b: Sequence[float]) -> float:
    if len(vec_a) != len(vec_b) or not vec_a:
        return 0.0
    dot = sum(a * b for a, b in zip(vec_a, vec_b, strict=True))
    norm_a = math.sqrt(sum(a * a for a in vec_a))
    norm_b = math.sqrt(sum(b * b for b in vec_b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return max(-1.0, min(1.0, dot / (norm_a * norm_b)))
