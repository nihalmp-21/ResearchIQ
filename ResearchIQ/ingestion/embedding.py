"""Local BGE embeddings with a persistent content-hash cache."""
from __future__ import annotations

import hashlib
import logging
import os
import sqlite3
from contextlib import contextmanager
from threading import Lock
from pathlib import Path

import numpy as np

from config import settings

logger = logging.getLogger(__name__)
QUERY_PREFIX = "Represent this sentence for searching relevant passages: "


class EmbeddingError(Exception):
    """Embedding service failure with a user-safe message."""


class Embedder:
    def __init__(self, cache_path: Path | None = None) -> None:
        self.model = settings.embedding_model
        self.dim = settings.embedding_dim
        self._encoder = None
        self._lock = Lock()
        path = cache_path or (settings.cache_dir / "embeddings.sqlite")
        path.parent.mkdir(parents=True, exist_ok=True)
        self._db = path
        with self._conn() as c:
            c.execute("CREATE TABLE IF NOT EXISTS emb (k TEXT PRIMARY KEY, v BLOB)")
        self.cache_hits = 0

    @contextmanager
    def _conn(self):
        connection = sqlite3.connect(self._db, timeout=30)
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def _key(self, text: str) -> str:
        return hashlib.sha256(f"{self.model}|{self.dim}|{text}".encode()).hexdigest()

    def _request(self, batch: list[str]) -> list[list[float]]:
        try:
            with self._lock:
                if self._encoder is None:
                    from sentence_transformers import SentenceTransformer

                    cache = os.getenv("SENTENCE_TRANSFORMERS_HOME") or str(settings.cache_dir / "models")
                    self._encoder = SentenceTransformer(self.model, device="cpu", cache_folder=cache)
                vectors = self._encoder.encode(batch, normalize_embeddings=True, show_progress_bar=False)
        except Exception as exc:
            logger.error("Local embedding failed: %s", type(exc).__name__)
            raise EmbeddingError("The local BGE embedding model could not load or encode text.") from exc
        if vectors.shape != (len(batch), self.dim) or not np.isfinite(vectors).all():
            raise EmbeddingError("The local embedding model returned invalid vectors.")
        return vectors.tolist()

    def embed_texts(self, texts: list[str]) -> list[list[float]]:
        """Embed texts in batches; identical texts (any paper) are served from cache."""
        texts = [t or " " for t in texts]
        keys = [self._key(t) for t in texts]
        out: list[list[float] | None] = [None] * len(texts)
        with self._conn() as c:
            for i, k in enumerate(keys):
                row = c.execute("SELECT v FROM emb WHERE k=?", (k,)).fetchone()
                if row:
                    out[i] = np.frombuffer(row[0], dtype=np.float32).tolist()
                    self.cache_hits += 1
        missing = [i for i, v in enumerate(out) if v is None]
        # de-duplicate identical missing texts inside this call
        uniq: dict[str, list[int]] = {}
        for i in missing:
            uniq.setdefault(keys[i], []).append(i)
        todo = list(uniq.items())
        bs = settings.embedding_batch_size
        for s in range(0, len(todo), bs):
            part = todo[s:s + bs]
            vecs = self._request([texts[idxs[0]] for _, idxs in part])
            with self._conn() as c:
                for (k, idxs), v in zip(part, vecs):
                    c.execute("INSERT OR REPLACE INTO emb VALUES (?,?)",
                              (k, np.asarray(v, dtype=np.float32).tobytes()))
                    for i in idxs:
                        out[i] = v
        return out  # type: ignore[return-value]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_texts([QUERY_PREFIX + text])[0]
