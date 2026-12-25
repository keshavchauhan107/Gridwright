"""Text embeddings.

``HashingEmbedder`` is deterministic and dependency-free (feature hashing of words and character trigrams),
so retrieval works offline and in tests. ``OpenAICompatibleEmbedder`` calls any OpenAI-compatible
``/embeddings`` endpoint when one is configured.
"""

from __future__ import annotations

import hashlib
import itertools
import math
import re
from typing import Protocol

import httpx

_TOKEN = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
_SYNONYMS = {
    "dt": "transformer",
    "dts": "transformer",
    "xmer": "transformer",
    "trf": "transformer",
    "cb": "breaker",
    "rmu": "switch",
    "fdr": "feeder",
    "sstn": "substation",
    "grid": "substation",
    "ug": "underground",
    "oh": "overhead",
    "kv": "kv",
    "hvds": "single phase transformer",
}


class Embedder(Protocol):
    dim: int

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


def tokens(text: str) -> list[str]:
    words = _TOKEN.findall(text.lower())
    out: list[str] = []
    for w in words:
        out.append(w)
        if w in _SYNONYMS:
            out.extend(_SYNONYMS[w].split())
    return out


def normalise(vector: list[float]) -> list[float]:
    norm = math.sqrt(sum(v * v for v in vector)) or 1.0
    return [v / norm for v in vector]


def cosine(a: list[float], b: list[float]) -> float:
    return sum(x * y for x, y in zip(a, b, strict=False))


class HashingEmbedder:
    def __init__(self, dim: int = 512) -> None:
        self.dim = dim
        self.name = f"hashing-v1-{dim}"  # stored with each embedding; change it when the features change

    def _features(self, text: str) -> list[tuple[str, float]]:
        feats: list[tuple[str, float]] = []
        toks = tokens(text)
        for t in toks:
            feats.append((f"w:{t}", 1.0))
            padded = f"#{t}#"
            feats.extend((f"c:{padded[i : i + 3]}", 0.3) for i in range(len(padded) - 2))
        feats.extend((f"b:{a}_{b}", 0.5) for a, b in itertools.pairwise(toks))
        return feats

    def embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        for feat, weight in self._features(text):
            h = int.from_bytes(hashlib.blake2b(feat.encode(), digest_size=8).digest(), "little")
            vec[h % self.dim] += weight if (h >> 63) & 1 else -weight
        return normalise(vec)

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self.embed_one(t) for t in texts]


class OpenAICompatibleEmbedder:
    def __init__(
        self, base_url: str, model: str, api_key: str, dim: int = 1536, timeout: float = 30.0
    ) -> None:
        self.dim = dim
        self.model = model
        self.name = f"openai-compatible:{model}"
        self.client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), timeout=timeout, headers={"Authorization": f"Bearer {api_key}"}
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        out: list[list[float]] = []
        for i in range(0, len(texts), 64):
            response = await self.client.post(
                "/embeddings", json={"model": self.model, "input": texts[i : i + 64]}
            )
            response.raise_for_status()
            data = sorted(response.json()["data"], key=lambda d: d["index"])
            out.extend(normalise([float(x) for x in d["embedding"]]) for d in data)
        return out
