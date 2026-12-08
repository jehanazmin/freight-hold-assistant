"""Local embeddings (no cross-border transfer for indexing).

Default: intfloat/multilingual-e5-large via fastembed (ONNX, ~2.2 GB, English + Malay; uses the
"query:"/"passage:" prefixes the model was trained with). Smaller option: paraphrase-multilingual-MiniLM-L12-v2. If the model cannot be loaded (offline test machine) a deterministic hashing
embedder is used and clearly reported, so tests still run."""
import hashlib
import os
import re
import sys

import numpy as np

from .. import config  # noqa: F401  (loads .env before the settings below are read)

MODEL = os.getenv("EMBEDDING_MODEL", "intfloat/multilingual-e5-large")
E5 = "e5" in MODEL.lower()   # e5 models need "query: " / "passage: " prefixes


class _Fast:
    def __init__(self):
        from fastembed import TextEmbedding
        self.m = TextEmbedding(MODEL)
        self.name = MODEL

    def _norm(self, vs):
        vs = np.array(list(vs), dtype=np.float32)
        return vs / (np.linalg.norm(vs, axis=1, keepdims=True) + 1e-9)

    def embed_passages(self, texts):
        return self._norm(self.m.embed([("passage: " + t) if E5 else t for t in texts], batch_size=16))

    def embed_query(self, text):
        return self._norm(self.m.embed([("query: " + text) if E5 else text]))[0]


class _Hash:
    """Fallback: bag of hashed word + bigram features (keyword-like; only for offline tests)."""
    name = "hashing-fallback-512"

    def _v(self, t):
        v = np.zeros(512, dtype=np.float32)
        w = re.findall(r"[a-z0-9]+", (t or "").lower())
        for tok in w + [a + "_" + b for a, b in zip(w, w[1:])]:
            v[int(hashlib.md5(tok.encode()).hexdigest(), 16) % 512] += 1
        return v / (np.linalg.norm(v) + 1e-9)

    def embed_passages(self, texts):
        return np.array([self._v(t) for t in texts])

    def embed_query(self, text):
        return self._v(text)


_E = None


def embedder():
    global _E
    if _E is None and os.getenv("FHA_OFFLINE_EMBED"):
        _E = _Hash()
    if _E is None:
        try:
            _E = _Fast()
        except Exception as e:  # pragma: no cover
            print(f"WARNING: local embedding model unavailable ({type(e).__name__}); using hashing fallback",
                  file=sys.stderr)
            _E = _Hash()
    return _E
