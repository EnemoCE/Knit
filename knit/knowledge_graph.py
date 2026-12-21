# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 5: an in-memory typed knowledge graph over fact triples.

The graph is a small, deterministic, dependency-free structure (no networkx,
no I/O): nodes are string labels and edges are typed directed triples
``(subject, key, value)``. It is built from the rows produced by the memory
layer (for example ``knit.facts.Facts.list_facts``) and answers the questions
a research assistant needs on top of raw facts: what is related to what,
through which relation, and how two entities are connected.

Design rules
------------
* Every label and relation is a non-empty string; anything else raises
  ``ValueError`` with the same wording as the facts layer (``empty <field>``).
* Adding an edge creates both of its endpoints as nodes; nodes can also be
  added on their own. Repeating an add is idempotent and reports ``False``.
* Every view (``nodes``, ``edges``, ``neighbors``, ``path``,
  ``connected_components``, ``stats``) is recomputed from the current state
  and returned in a deterministic order — nodes and edges sorted — so the
  same contents always produce the same output.
* The graph never touches SQLite: it is a pure structure. Filtering of
  retracted or superseded facts is the caller's job; feed it the rows it
  should contain (see :meth:`KnowledgeGraph.from_facts`).

Public interface
---------------
class KnowledgeGraph
    add_node(label) / add_edge(src, rel, dst) / add_triple(subject, key, value)
    remove_node(label) / remove_edge(src, rel, dst)
    nodes / edges (sorted views), node_count() / edge_count()
    has_node(label) / has_edge(src, rel, dst)
    degree(label) / neighbors(label, rel=None) / predecessors(label, rel=None)
    path(src, dst) / connected_components() / stats() / to_dict()
    KnowledgeGraph.from_facts(rows)
"""
from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from typing import Dict, Iterable, List, Optional, Set, Tuple

__all__ = ["KnowledgeGraph"]


class KnowledgeGraph:
    """A directed typed graph of ``(subject, key, value)`` triples.

    The graph lives entirely in memory: nothing is persisted and no database
    connection is opened. All query methods validate their label arguments and
    return deterministic, sorted results; the same contents always yield the
    same views.
    """

    def __init__(self) -> None:
        self._nodes: Set[str] = set()
        self._edges: Set[Tuple[str, str, str]] = set()

    @staticmethod
    def _require_text(field: str, text: object) -> None:
        """Raise ``ValueError`` unless ``text`` is a non-empty string.

        Mirrors ``knit.facts.Facts._require_text`` so error wording stays
        consistent across the memory layer.
        """
        if not isinstance(text, str) or not text.strip():
            raise ValueError("empty " + field)

    # ------------------------------------------------------------------
    # construction
    # ------------------------------------------------------------------

    def add_node(self, label: str) -> bool:
        """Add a node; return True when it was not already present.

        Idempotent: a repeated add leaves the graph unchanged and returns
        False. Raises ``ValueError`` on a non-string or blank label.
        """
        self._require_text("node", label)
        if label in self._nodes:
            return False
        self._nodes.add(label)
        return True

    def add_edge(self, src: str, rel: str, dst: str) -> bool:
        """Add the directed edge ``src --rel--> dst``; True when it is new.

        Both endpoints become nodes of the graph (they are created on demand).
        Idempotent: an edge already present is not duplicated and the call
        returns False. Raises ``ValueError`` on a non-string or blank
        ``src``, ``rel`` or ``dst``.
        """
        self._require_text("subject", src)
        self._require_text("key", rel)
        self._require_text("value", dst)
        edge = (src, rel, dst)
        if edge in self._edges:
            return False
        self._edges.add(edge)
        self._nodes.add(src)
        self._nodes.add(dst)
        return True

    def add_triple(self, subject: str, key: str, value: str) -> bool:
        """Domain-flavoured alias of :meth:`add_edge` for fact triples.

        ``add_triple(subject, key, value)`` is exactly
        ``add_edge(subject, key, value)``: the subject and the value become
        nodes and the key becomes the relation between them.
        """
        return self.add_edge(subject, key, value)

    @classmethod
    def from_facts(cls, rows: Iterable[Mapping]) -> "KnowledgeGraph":
        """Build a graph from an iterable of fact-row mappings.

        Each row must be a mapping carrying the string fields ``subject``,
        ``key`` and ``value`` (the shape produced by
        ``knit.facts.Facts.list_facts``); every other field is ignored, so
        rows can come straight from the database. Duplicate triples collapse
        into one edge. Raises ``ValueError`` on the first row that is not a
        mapping or carries a missing/blank field, and on a non-iterable
        ``rows``. The graph is pure: no filtering of retracted or superseded
        facts happens here — the caller decides which rows to feed in.
        """
        graph = cls()
        try:
            iterator = iter(rows)
        except TypeError:
            raise ValueError("rows must be an iterable of row mappings") from None
        for row in iterator:
            if not isinstance(row, Mapping):
                raise ValueError("rows must be an iterable of row mappings")
            for field in ("subject", "key", "value"):
                cls._require_text(field, row.get(field))
            graph.add_edge(row["subject"], row["key"], row["value"])
        return graph

    # ------------------------------------------------------------------
    # removal
    # ------------------------------------------------------------------

    def remove_node(self, label: str) -> bool:
        """Remove a node and every edge touching it; True when it existed.

        Returns False when the node is not present and changes nothing.
        Raises ``ValueError`` on a non-string or blank label.
        """
        self._require_text("node", label)
        if label not in self._nodes:
            return False
        self._nodes.discard(label)
        self._edges = {edge for edge in self._edges if label not in edge}
        return True

    def remove_edge(self, src: str, rel: str, dst: str) -> bool:
        """Remove one edge; True when it was present.

        The endpoint nodes stay in the graph (they may carry other edges).
        Returns False when the edge is absent. Raises ``ValueError`` on a
        non-string or blank field.
        """
        self._require_text("subject", src)
        self._require_text("key", rel)
        self._require_text("value", dst)
        edge = (src, rel, dst)
        if edge not in self._edges:
            return False
        self._edges.discard(edge)
        return True

    # ------------------------------------------------------------------
    # views
    # ------------------------------------------------------------------

    @property
    def nodes(self) -> List[str]:
        """Every node label, sorted."""
        return sorted(self._nodes)

    @property
    def edges(self) -> List[Tuple[str, str, str]]:
        """Every edge as ``(src, rel, dst)`` tuples, sorted."""
        return sorted(self._edges)

    def node_count(self) -> int:
        """Number of nodes."""
        return len(self._nodes)

    def edge_count(self) -> int:
        """Number of distinct edges."""
        return len(self._edges)

    def has_node(self, label: str) -> bool:
        """True when ``label`` is a node of this graph."""
        self._require_text("node", label)
        return label in self._nodes

    def has_edge(self, src: str, rel: str, dst: str) -> bool:
        """True when the exact edge is present."""
        self._require_text("subject", src)
        self._require_text("key", rel)
        self._require_text("value", dst)
        return (src, rel, dst) in self._edges

    def degree(self, label: str) -> int:
        """In-degree plus out-degree of ``label`` (0 when it is not a node).

        A self-loop contributes 2, mirroring the usual graph convention.
        Raises ``ValueError`` on a non-string or blank label.
        """
        self._require_text("node", label)
        if label not in self._nodes:
            return 0
        total = 0
        for src, _rel, dst in self._edges:
            if src == label:
                total += 1
            if dst == label:
                total += 1
        return total

    def neighbors(self, label: str, rel: Optional[str] = None) -> List[str]:
        """Distinct outgoing neighbours of ``label``, sorted.

        With ``rel`` given, only neighbours reached through that relation are
        returned. An unknown (but valid) label has no neighbours and yields
        an empty list. Raises ``ValueError`` on a non-string or blank label,
        and on a non-string or blank ``rel`` when it is not None.
        """
        self._require_text("node", label)
        if rel is not None:
            self._require_text("key", rel)
        found: Set[str] = set()
        for src, edge_rel, dst in self._edges:
            if src == label and (rel is None or edge_rel == rel):
                found.add(dst)
        return sorted(found)

    def predecessors(self, label: str, rel: Optional[str] = None) -> List[str]:
        """Distinct incoming neighbours of ``label``, sorted.

        Mirror image of :meth:`neighbors`: with ``rel`` given, only
        predecessors reached through that relation are returned.
        """
        self._require_text("node", label)
        if rel is not None:
            self._require_text("key", rel)
        found: Set[str] = set()
        for src, edge_rel, dst in self._edges:
            if dst == label and (rel is None or edge_rel == rel):
                found.add(src)
        return sorted(found)

    def path(self, src: str, dst: str) -> Optional[List[str]]:
        """A shortest directed path from ``src`` to ``dst``, or None.

        Breadth-first search over the edge direction; ties are broken
        deterministically by sorted neighbour order, so the same graph always
        yields the same path. ``src == dst`` returns ``[src]`` when the node
        exists. Missing nodes or unreachable targets yield None. Raises
        ``ValueError`` on a non-string or blank label.
        """
        self._require_text("node", src)
        self._require_text("node", dst)
        if src not in self._nodes or dst not in self._nodes:
            return None
        if src == dst:
            return [src]
        parent: Dict[str, Optional[str]] = {src: None}
        queue = deque([src])
        while queue:
            node = queue.popleft()
            steps = sorted({edge[2] for edge in self._edges if edge[0] == node})
            for step in steps:
                if step in parent:
                    continue
                parent[step] = node
                if step == dst:
                    chain = [dst]
                    while chain[-1] != src:
                        chain.append(parent[chain[-1]])
                    return list(reversed(chain))
                queue.append(step)
        return None

    def connected_components(self) -> List[List[str]]:
        """Weakly connected components, each a sorted list of labels.

        Edges are treated as undirected here: two nodes share a component when
        a chain of edges connects them in either direction. Components are
        returned sorted by their contents; an empty graph yields ``[]``.
        """
        adjacency: Dict[str, Set[str]] = {node: set() for node in self._nodes}
        for src, _rel, dst in self._edges:
            adjacency[src].add(dst)
            adjacency[dst].add(src)
        seen: Set[str] = set()
        components: List[List[str]] = []
        for node in sorted(self._nodes):
            if node in seen:
                continue
            component: List[str] = []
            queue = deque([node])
            seen.add(node)
            while queue:
                current = queue.popleft()
                component.append(current)
                for step in sorted(adjacency[current]):
                    if step not in seen:
                        seen.add(step)
                        queue.append(step)
            components.append(sorted(component))
        components.sort()
        return components

    def stats(self) -> dict:
        """Deterministic aggregate counts over the whole graph.

        Always returns the keys ``nodes``, ``edges``, ``components``,
        ``isolated`` (nodes without any incident edge) and ``self_loops``
        (edges whose endpoints are the same node).
        """
        degrees: Dict[str, int] = {node: 0 for node in self._nodes}
        self_loops = 0
        for src, _rel, dst in self._edges:
            degrees[src] += 1
            degrees[dst] += 1
            if src == dst:
                self_loops += 1
        return {
            "nodes": len(self._nodes),
            "edges": len(self._edges),
            "components": len(self.connected_components()),
            "isolated": sum(1 for value in degrees.values() if value == 0),
            "self_loops": self_loops,
        }

    def to_dict(self) -> dict:
        """A JSON-serialisable plain dict: sorted nodes and edges.

        Edges are plain lists ``[src, rel, dst]`` so the result survives
        ``json.dumps`` untouched.
        """
        return {
            "nodes": self.nodes,
            "edges": [list(edge) for edge in self.edges],
        }

    def __contains__(self, label: object) -> bool:
        """``label in graph`` mirrors :meth:`has_node`."""
        if not isinstance(label, str):
            return False
        return label in self._nodes

    def __len__(self) -> int:
        """``len(graph)`` is the node count."""
        return len(self._nodes)

    def __repr__(self) -> str:
        return "<KnowledgeGraph nodes={} edges={}>".format(
            len(self._nodes), len(self._edges))