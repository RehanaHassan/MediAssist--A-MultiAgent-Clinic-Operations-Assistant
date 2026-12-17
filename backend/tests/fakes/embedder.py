"""A stand-in for the multilingual-e5-small model: fast, offline and deterministic.

Each lower-cased word is hashed into one of DIMENSIONS buckets and the vector is
normalised, so texts that share words are close. Good enough to check that a
document's own words find it; real cross-language matching needs the real model."""

import hashlib
import math
import re
from collections.abc import Sequence

DIMENSIONS = 256


def _vector(text: str) -> list[float]:
    vector = [0.0] * DIMENSIONS
    for word in re.findall(r"\w+", text.lower()):
        vector[int(hashlib.md5(word.encode()).hexdigest(), 16) % DIMENSIONS] += 1.0
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


class FakeEmbedder:
    def __init__(self) -> None:
        self.passages_embedded = 0

    def embed_passages(self, texts: Sequence[str]) -> list[list[float]]:
        self.passages_embedded += len(texts)
        return [_vector(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return _vector(text)
