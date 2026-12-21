"""Reranker adapter for FastEmbed TextCrossEncoder cross-encoder reranking."""

from __future__ import annotations

import logging
import threading
from typing import Any

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "jinaai/jina-reranker-v2-base-multilingual"
DEFAULT_MAX_CANDIDATES = 64
DEFAULT_TOP_K = 10


class _RerankerState:
    """Mutable container for lazy-loaded model state."""

    __slots__ = ("model", "model_name", "loaded", "lock")

    def __init__(self) -> None:
        self.model: Any = None
        self.model_name: str = ""
        self.loaded: bool = False
        self.lock = threading.Lock()


_state = _RerankerState()


def _load_model(model_name: str = DEFAULT_MODEL) -> Any:
    """Load the cross-encoder model, reusing if already loaded."""
    with _state.lock:
        if _state.loaded and _state.model_name == model_name:
            return _state.model
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder

            model = TextCrossEncoder(model_name=model_name)
            _state.model = model
            _state.model_name = model_name
            _state.loaded = True
            logger.info("Loaded reranker model: %s", model_name)
            return model
        except Exception:
            logger.warning(
                "Failed to load reranker model %s; reranking disabled",
                model_name,
                exc_info=True,
            )
            _state.model = None
            _state.model_name = ""
            _state.loaded = False
            return None


def _is_available(model_name: str = DEFAULT_MODEL) -> bool:
    """Check whether the reranker model can be loaded."""
    try:
        import fastembed  # noqa: F401
        return True
    except ImportError:
        return False


def rerank(
    query: str,
    documents: list[str],
    *,
    model_name: str = DEFAULT_MODEL,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    top_k: int = DEFAULT_TOP_K,
) -> list[tuple[int, float]]:
    """Rerank *documents* against *query* using a cross-encoder.

    Returns a list of ``(original_index, score)`` tuples sorted by
    descending score.  *original_index* refers to the position in the
    input *documents* list, preserving the caller's ability to map
    results back to source identifiers.

    If the model is unavailable the function falls back to returning
    the first *top_k* indices with uniform scores of ``1.0``.
    """
    if not documents:
        return []

    if not query or not query.strip():
        return [(i, 1.0) for i in range(min(len(documents), top_k))]

    candidates = documents[:max_candidates]

    model = _load_model(model_name)
    if model is None:
        return _fallback_rerank(candidates, top_k)

    try:
        scores = _score_with_model(model, query, candidates)
    except Exception:
        logger.warning(
            "Reranking failed; falling back to original order",
            exc_info=True,
        )
        return _fallback_rerank(candidates, top_k)

    indexed = list(enumerate(scores))
    indexed.sort(key=lambda pair: pair[1], reverse=True)
    return indexed[:top_k]


def _score_with_model(model: Any, query: str, documents: list[str]) -> list[float]:
    """Compute relevance scores using the cross-encoder model."""
    rank_fn = getattr(model, "rank", None)
    if rank_fn is not None:
        raw = rank_fn(query, documents)
        return [float(s) for s in raw]

    rerank_fn = getattr(model, "rerank", None)
    if rerank_fn is not None:
        raw = rerank_fn(query, documents)
        return [float(s) for s in raw]

    predict_fn = getattr(model, "predict", None)
    if predict_fn is not None:
        raw = predict_fn(documents, query=query)
        return [float(s) for s in raw]

    raise RuntimeError(
        "TextCrossEncoder model does not expose a compatible scoring method"
    )


def _fallback_rerank(documents: list[str], top_k: int) -> list[tuple[int, float]]:
    """Return original ordering with uniform scores when reranking is unavailable."""
    return [(i, 1.0) for i in range(min(len(documents), top_k))]


def rerank_with_ids(
    query: str,
    documents: list[str],
    ids: list[Any],
    *,
    model_name: str = DEFAULT_MODEL,
    max_candidates: int = DEFAULT_MAX_CANDIDATES,
    top_k: int = DEFAULT_TOP_K,
) -> list[tuple[Any, float]]:
    """Rerank documents and return results keyed by *ids* instead of indices.

    Each element of *ids* corresponds positionally to *documents*.
    The returned list contains ``(id, score)`` pairs sorted by
    descending score.  The length of *ids* must match *documents*.
    """
    if len(ids) != len(documents):
        raise ValueError(
            f"Length mismatch: {len(ids)} ids vs {len(documents)} documents"
        )

    ranked = rerank(
        query,
        documents,
        model_name=model_name,
        max_candidates=max_candidates,
        top_k=top_k,
    )

    return [(ids[idx], score) for idx, score in ranked]


def reset() -> None:
    """Unload the cached model and free resources."""
    with _state.lock:
        _state.model = None
        _state.model_name = ""
        _state.loaded = False


def is_loaded() -> bool:
    """Return whether the reranker model is currently loaded."""
    return _state.loaded


def current_model_name() -> str:
    """Return the name of the currently loaded model, or empty string."""
    return _state.model_name
