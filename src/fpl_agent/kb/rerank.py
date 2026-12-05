"""Cross-encoder reranking of hybrid-retrieval candidates (ADR 0010).

RRF fuses ranks without reading the passage against the question; a cross-encoder scores
each (question, passage) pair jointly, so "Caicedo scored a goal" stops outranking "Caicedo
has a knock". It runs on CPU through ONNX (fastembed): Ollama has no rerank endpoint, and
GGUF rerankers lose the LM head the yes/no-logprob trick needs.
"""

import threading
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol


class Reranker(Protocol):
    model: str

    def score(self, query: str, passages: list[str]) -> list[float]: ...


@dataclass
class CrossEncoderReranker:
    """Loaded on first use (~1s once cached; the first run downloads ~130MB from Hugging
    Face into `cache_dir`)."""

    model: str
    cache_dir: Path | None = None
    _encoder: Any = field(default=None, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    def warm_in_background(self) -> threading.Thread:
        """Load the model on a daemon thread; errors surface on the first real call."""

        def run() -> None:
            with suppress(Exception):
                self.score("warm-up", ["warm-up"])

        thread = threading.Thread(target=run, name="rerank-warm", daemon=True)
        thread.start()
        return thread

    def score(self, query: str, passages: list[str]) -> list[float]:
        if not passages:
            return []
        with self._lock:  # the warm-up thread and the first question may race to load
            self._load()
        return [float(s) for s in self._encoder.rerank(query, passages)]

    def _load(self) -> None:
        if self._encoder is None:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            self._encoder = TextCrossEncoder(
                self.model, cache_dir=str(self.cache_dir) if self.cache_dir else None
            )
