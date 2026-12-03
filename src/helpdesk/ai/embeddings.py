"""Text embeddings and nearest-neighbour search without external services.

The Claude API has no embeddings endpoint, so the default embedder is a
hashed bag-of-words vector (unigrams + bigrams, sublinear term frequency,
L2 normalised). It is deterministic, dependency-free and good enough to
rank a few thousand tickets or knowledge-base articles. The interface is
small so a hosted embedding service can be dropped in later.
"""

import hashlib
import math
import re
import zlib
from itertools import pairwise

from helpdesk import settings as helpdesk_settings

try:
    import numpy as np
except ImportError:  # pragma: no cover
    np = None

_TOKEN_RE = re.compile(r"[a-z0-9]+")
_STOPWORDS = frozenset(
    [
        "a",
        "an",
        "and",
        "are",
        "as",
        "at",
        "be",
        "but",
        "by",
        "for",
        "from",
        "has",
        "have",
        "i",
        "if",
        "in",
        "is",
        "it",
        "its",
        "me",
        "my",
        "not",
        "of",
        "on",
        "or",
        "our",
        "so",
        "that",
        "the",
        "their",
        "them",
        "then",
        "there",
        "these",
        "they",
        "this",
        "to",
        "was",
        "we",
        "were",
        "what",
        "when",
        "which",
        "who",
        "will",
        "with",
        "would",
        "you",
        "your",
    ]
)


def text_hash(text):
    return hashlib.sha1((text or "").encode("utf-8")).hexdigest()


class HashingEmbedder:
    name = "hashing-v1"

    def __init__(self, dimensions=None):
        self.dimensions = (
            dimensions or helpdesk_settings.HELPDESK_AI_EMBEDDING_DIMENSIONS
        )

    def tokens(self, text):
        words = [
            w for w in _TOKEN_RE.findall((text or "").lower()) if w not in _STOPWORDS
        ]
        return words + [f"{a} {b}" for a, b in pairwise(words)]

    def embed(self, text):
        counts = {}
        for token in self.tokens(text):
            counts[token] = counts.get(token, 0) + 1
        vector = [0.0] * self.dimensions
        for token, count in counts.items():
            data = token.encode("utf-8")
            bucket = zlib.crc32(data) % self.dimensions
            sign = 1.0 if zlib.crc32(data + b"#") & 1 else -1.0
            vector[bucket] += sign * (1.0 + math.log(count))
        norm = math.sqrt(sum(v * v for v in vector))
        if norm == 0:
            return vector
        return [v / norm for v in vector]


def get_embedder():
    name = helpdesk_settings.HELPDESK_AI_EMBEDDING_BACKEND
    if name == "hashing":
        return HashingEmbedder()
    raise ValueError(f"unknown HELPDESK_AI_EMBEDDING_BACKEND {name!r}")


def cosine(a, b):
    if np is not None:
        return float(np.dot(np.asarray(a), np.asarray(b)))
    return sum(x * y for x, y in zip(a, b))


def cosine_top_k(query, rows, k=5, threshold=0.0):
    """Rank ``rows`` of ``(key, vector)`` by cosine similarity to ``query``.

    Vectors are assumed L2-normalised, so the dot product is the cosine.
    Returns ``[(key, score)]`` sorted best first, at most ``k`` items, all
    with ``score >= threshold``.
    """
    if not rows:
        return []
    if np is not None:
        matrix = np.asarray([vec for _, vec in rows], dtype=float)
        scores = matrix @ np.asarray(query, dtype=float)
        scored = [(rows[i][0], float(scores[i])) for i in range(len(rows))]
    else:
        scored = [(key, cosine(query, vec)) for key, vec in rows]
    scored = [item for item in scored if item[1] >= threshold]
    scored.sort(key=lambda item: item[1], reverse=True)
    return scored[:k]
