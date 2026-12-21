"""Flat baseline: concatenate all documents into a single text, truncate to a
fixed length, and answer questions via keyword overlap ranking.

No BM25, no vector embeddings, no hierarchical memory.
"""

from __future__ import annotations

import re
from typing import Any

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

DEFAULT_MAX_CONTEXT_CHARS: int = 12_000
DEFAULT_SOURCE_SEPARATOR: str = "\n---\n"
DEFAULT_LINE_PREFIX: str = "[{source}]"
DEFAULT_MAX_CITATIONS: int = 5
DEFAULT_MIN_QUESTION_WORDS: int = 1

_STOP_WORDS: frozenset[str] = frozenset(
    """
    a an the is are was were be been being have has had do does did will would
    shall should may might can could of in on at by for with from into about
    above after again all also am any as because before below between both but
    through during further here how many more most other than that then there
    these those this to too under until up very what when where which who whom
    why how it its if not no nor only own same so some such t don just me
    """.split()
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _tokenize(text: str) -> list[str]:
    """Lowercase split into word tokens, dropping punctuation-only fragments."""
    return [t for t in re.split(r"\W+", text.lower()) if len(t) > 1]


def _content_tokens(text: str) -> set[str]:
    """Return content-bearing tokens (no stop words)."""
    return {t for t in _tokenize(text) if t not in _STOP_WORDS}


def _score_line(question_tokens: set[str], line: str) -> float:
    """Simple overlap score: fraction of question content tokens found in line."""
    if not question_tokens:
        return 0.0
    line_tokens = _content_tokens(line)
    if not line_tokens:
        return 0.0
    overlap = question_tokens & line_tokens
    return len(overlap) / len(question_tokens)


# ---------------------------------------------------------------------------
# Citation
# ---------------------------------------------------------------------------

class Citation:
    """A single citation linking an answer fragment to a source document."""

    __slots__ = ("source", "line_index", "text")

    def __init__(self, source: str, line_index: int, text: str) -> None:
        self.source = source
        self.line_index = line_index
        self.text = text

    def __repr__(self) -> str:
        return f"Citation(source={self.source!r}, line={self.line_index})"

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "line_index": self.line_index,
            "text": self.text,
        }


# ---------------------------------------------------------------------------
# Answer result
# ---------------------------------------------------------------------------

class BaselineAnswer:
    """Container for a baseline answer with citations."""

    __slots__ = ("question", "answer", "citations", "refused")

    def __init__(
        self,
        question: str,
        answer: str,
        citations: list[Citation],
        refused: bool = False,
    ) -> None:
        self.question = question
        self.answer = answer
        self.citations = citations
        self.refused = refused

    def __repr__(self) -> str:
        status = "REFUSED" if self.refused else "OK"
        return (
            f"BaselineAnswer(status={status}, "
            f"citations={len(self.citations)}, "
            f"question={self.question!r})"
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "question": self.question,
            "answer": self.answer,
            "refused": self.refused,
            "citations": [c.to_dict() for c in self.citations],
        }


# ---------------------------------------------------------------------------
# FlatBaseline
# ---------------------------------------------------------------------------

class FlatBaseline:
    """Flat baseline retrieval and question-answering engine.

    All documents are concatenated into a single text with source annotations.
    The combined text is truncated to *max_context_chars* characters.
    Questions are answered by ranking lines against keyword overlap with the
    question.  If no line scores above *min_score*, the engine refuses.

    Parameters
    ----------
    max_context_chars:
        Maximum total character length of the concatenated corpus.
    max_citations:
        Maximum number of citations to return with an answer.
    min_score:
        Minimum overlap score for a line to be included as evidence.
    source_separator:
        String inserted between documents from different sources.
    line_prefix_template:
        Format string for annotating each line with its source.  Must contain
        ``{source}``.
    """

    def __init__(
        self,
        *,
        max_context_chars: int = DEFAULT_MAX_CONTEXT_CHARS,
        max_citations: int = DEFAULT_MAX_CITATIONS,
        min_score: float = 0.1,
        source_separator: str = DEFAULT_SOURCE_SEPARATOR,
        line_prefix_template: str = DEFAULT_LINE_PREFIX,
    ) -> None:
        self._max_context_chars = max_context_chars
        self._max_citations = max_citations
        self._min_score = min_score
        self._source_separator = source_separator
        self._line_prefix_template = line_prefix_template

        # Ordered list of (source_name, body) pairs.
        self._documents: list[tuple[str, str]] = []
        # Lazily built flat text and indexed lines.
        self._flat_text: str = ""
        self._lines: list[tuple[str, str]] = []  # (source, line_text)
        self._dirty: bool = True

    # ------------------------------------------------------------------
    # Document management
    # ------------------------------------------------------------------

    def add_document(self, name: str, body: str) -> None:
        """Register a named document.  Triggers a rebuild on next access."""
        self._documents.append((name, body))
        self._dirty = True

    def remove_document(self, name: str) -> bool:
        """Remove the *last* document with the given name.

        Returns ``True`` if a document was removed.
        """
        for i in range(len(self._documents) - 1, -1, -1):
            if self._documents[i][0] == name:
                self._documents.pop(i)
                self._dirty = True
                return True
        return False

    def clear(self) -> None:
        """Remove all documents."""
        self._documents.clear()
        self._dirty = True

    @property
    def document_names(self) -> list[str]:
        """Return the names of all registered documents in insertion order."""
        return [name for name, _ in self._documents]

    @property
    def document_count(self) -> int:
        return len(self._documents)

    # ------------------------------------------------------------------
    # Corpus building
    # ------------------------------------------------------------------

    def _rebuild(self) -> None:
        """Concatenate all documents, annotate with source, and truncate."""
        if not self._documents:
            self._flat_text = ""
            self._lines = []
            self._dirty = False
            return

        parts: list[str] = []
        total = 0
        sep = self._source_separator

        for name, body in self._documents:
            prefix = self._line_prefix_template.format(source=name)
            annotated = f"{prefix} {body}"
            chunk = annotated + sep

            if total + len(chunk) > self._max_context_chars:
                # Truncate this chunk to fit.
                remaining = self._max_context_chars - total
                if remaining > 0:
                    parts.append(chunk[:remaining])
                break
            parts.append(chunk)
            total += len(chunk)

        self._flat_text = "".join(parts)
        self._build_lines()
        self._dirty = False

    def _build_lines(self) -> None:
        """Split the flat text into annotated lines for retrieval."""
        self._lines = []
        if not self._flat_text:
            return

        current_source = ""
        for raw_line in self._flat_text.split("\n"):
            stripped = raw_line.strip()
            if not stripped:
                continue
            # Try to extract source from prefix annotation.
            source = self._extract_source(stripped)
            if source:
                current_source = source
            self._lines.append((current_source, stripped))

    def _extract_source(self, line: str) -> str:
        """Extract source name from a line prefix annotation."""
        # Match pattern like [source_name] at the beginning.
        m = re.match(r"\[([^\]]+)\]", line)
        if m:
            return m.group(1)
        return ""

    def _ensure_built(self) -> None:
        if self._dirty:
            self._rebuild()

    # ------------------------------------------------------------------
    # Retrieval
    # ------------------------------------------------------------------

    def _retrieve_lines(
        self, question: str, limit: int | None = None
    ) -> list[tuple[float, str, str]]:
        """Return top-scoring lines as (score, source, text), sorted desc."""
        self._ensure_built()
        if not self._lines:
            return []

        max_results = limit if limit is not None else self._max_citations
        q_tokens = _content_tokens(question)
        if not q_tokens:
            return []

        scored: list[tuple[float, str, str]] = []
        for source, text in self._lines:
            s = _score_line(q_tokens, text)
            if s >= self._min_score:
                scored.append((s, source, text))

        scored.sort(key=lambda x: x[0], reverse=True)
        return scored[:max_results]

    # ------------------------------------------------------------------
    # Question answering
    # ------------------------------------------------------------------

    def ask(self, question: str) -> BaselineAnswer:
        """Answer *question* using flat retrieval.

        Returns a :class:`BaselineAnswer` with the best-matching lines as
        citations.  If no line scores above the threshold, the answer is
        refused.
        """
        question = question.strip()
        if not question:
            return BaselineAnswer(
                question=question,
                answer="",
                citations=[],
                refused=True,
            )

        hits = self._retrieve_lines(question)

        if not hits:
            return BaselineAnswer(
                question=question,
                answer="Недостаточно данных для ответа.",
                citations=[],
                refused=True,
            )

        # Build answer text from top hits.
        answer_parts: list[str] = []
        citations: list[Citation] = []

        for rank, (score, source, text) in enumerate(hits, start=1):
            # Strip the source prefix from the displayed text.
            display = re.sub(r"^\[[^\]]+\]\s*", "", text)
            answer_parts.append(display)
            line_idx = self._find_line_index(source, text)
            citations.append(
                Citation(source=source, line_index=line_idx, text=text)
            )

        answer_text = "\n".join(answer_parts)

        return BaselineAnswer(
            question=question,
            answer=answer_text,
            citations=citations,
            refused=False,
        )

    def _find_line_index(self, source: str, text: str) -> int:
        """Find the index of *text* among lines from *source*."""
        for i, (src, line) in enumerate(self._lines):
            if src == source and line == text:
                return i
        return -1

    # ------------------------------------------------------------------
    # Introspection
    # ------------------------------------------------------------------

    @property
    def flat_text(self) -> str:
        """Return the current concatenated corpus text."""
        self._ensure_built()
        return self._flat_text

    @property
    def lines(self) -> list[tuple[str, str]]:
        """Return the indexed lines as (source, text) pairs."""
        self._ensure_built()
        return list(self._lines)

    @property
    def context_length(self) -> int:
        """Return the character length of the current flat text."""
        self._ensure_built()
        return len(self._flat_text)

    def stats(self) -> dict[str, Any]:
        """Return summary statistics about the current state."""
        self._ensure_built()
        return {
            "document_count": len(self._documents),
            "document_names": self.document_names,
            "context_length": len(self._flat_text),
            "max_context_chars": self._max_context_chars,
            "line_count": len(self._lines),
            "truncated": len(self._flat_text) >= self._max_context_chars,
        }

    def __repr__(self) -> str:
        return (
            f"FlatBaseline(documents={len(self._documents)}, "
            f"context_len={self.context_length}, "
            f"max_chars={self._max_context_chars})"
        )

    # ------------------------------------------------------------------
    # Compatibility helpers
    # ------------------------------------------------------------------

    def load_from_memory(self, memory: Any) -> None:
        """Load all current documents from a :class:`Memory` instance.

        This is a convenience method for integrating with the existing
        project memory layer.
        """
        rows = memory.current()
        self.clear()
        for name, version, body in rows:
            self.add_document(name, body)

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        """Search for *query* and return matching lines as dicts.

        Compatible with the project's search interface expectations.
        """
        hits = self._retrieve_lines(query, limit=limit)
        return [
            {
                "score": score,
                "source": source,
                "text": text,
                "line_index": self._find_line_index(source, text),
            }
            for score, source, text in hits
        ]

    def answer(
        self,
        question: str,
        mode: str = "baseline",
        limit: int = 3,
    ) -> dict[str, Any]:
        """Answer *question* and return a dict result.

        Compatible with :func:`search.answer` interface.
        """
        result = self.ask(question)
        return result.to_dict()

    def __len__(self) -> int:
        return len(self._documents)

    def __contains__(self, name: str) -> bool:
        return any(n == name for n, _ in self._documents)
