# SPDX-License-Identifier: AGPL-3.0-only
"""Stage 9: a bounded BFS walk over the knowledge provenance graph.

``walk(graph, start, depth, limit)`` explores the graph produced by
:func:`knit.mi_provenance.build` from one starting node: it answers *what
is reachable from this node, how far, through which citations, and what the
walk cost*. The walk is breadth-first, so every reported node is reached by
a shortest chain of typed edges from ``start``; each reported node carries
the explanation of its presence — the depth at which it was reached, the
edge that reached it and the full edge path from ``start``.

Design rules
------------
* The graph is a plain dict (the output of ``build``): nodes are the dicts
  of the sections ``entities``, ``claims``, ``sources``, ``versions`` and
  ``evidence``; edges are ``{"type", "from", "to"}`` dicts. The walk is
  read-only: it copies node dicts, never mutates the graph and never
  touches the database.
* Traversal follows every edge in both directions, so starting from a
  source reaches its claims and starting from a claim reaches its source;
  ``types`` restricts the walk to a subset of :data:`EDGE_TYPES`.
* Both budgets are enforced: ``depth`` bounds the edge distance from
  ``start`` (``start`` itself is depth 0) and ``limit`` bounds the number
  of reported nodes. When the node budget runs out mid-level the walk
  stops and reports ``truncated: True``; the depth budget never truncates,
  it is a parameter, not a loss.
* Cycles are safe: a node is reported once, at its shortest depth, and a
  self-loop or a cyclic hand-built graph terminates immediately.
* A missing ``start`` node is reported, not raised: ``found`` is ``False``
  and the result is empty. Invalid arguments (a non-dict graph, an empty
  start, negative depth, a limit below one, edge types outside
  :data:`EDGE_TYPES`) raise ``TypeError``/``ValueError``.
* The output is deterministic: nodes are sorted by ``(depth, id)``, edges
  by ``(type, from, to)``, and identical graphs always yield identical
  ``json.dumps`` results.
* Source content stays untrusted data: quotes are copied verbatim and are
  never interpreted.
"""
from typing import Any, Dict, List, Optional, Set, Tuple

from .mi_provenance import EDGE_TYPES

__all__ = ["walk"]

#: The node sections of a provenance graph, in ID-prefix order.
_SECTIONS = ("entities", "claims", "sources", "versions", "evidence")

#: An edge identity ``(type, from, to)``.
_EdgeKey = Tuple[str, str, str]


def _edge_dict(key: _EdgeKey) -> Dict[str, str]:
    """The graph-shaped edge dict ``{"type", "from", "to"}`` of a key."""
    return {"type": key[0], "from": key[1], "to": key[2]}


def walk(graph: dict, start: str, depth: int = 2, limit: int = 50,
         types: Optional[Any] = None) -> dict:
    """Bounded breadth-first walk over a knowledge provenance graph.

    Args:
        graph: a provenance graph — the dict returned by
            :func:`knit.mi_provenance.build`. Sections missing from the
            dict are treated as empty; malformed node or edge entries are
            ignored, so a hand-built graph only needs the parts it uses.
        start: the ID of the node to start from, ``"<kind>:<sha1-hex>"``.
            A start that is not a node of the graph is reported via
            ``found: False`` rather than raised.
        depth: maximum edge distance from ``start``; ``start`` itself is
            depth 0. Must be a non-negative integer.
        limit: maximum number of reported nodes. Must be an integer >= 1.
            When the budget runs out mid-level the walk stops and reports
            ``truncated: True``.
        types: optional iterable restricting the walk to these edge types,
            each one a member of :data:`EDGE_TYPES`. ``None`` means all
            four types.

    Returns:
        A deterministic, JSON-compatible dict with the keys ``start``,
        ``found``, ``nodes``, ``edges``, ``depth``, ``truncated`` and
        ``counts``. Every entry of ``nodes`` is a copy of the graph's node
        dict with the traversal keys ``depth``, ``via`` (the edge that
        reached the node, ``None`` for ``start``) and ``path`` (the list
        of edge dicts from ``start`` to the node, empty for ``start``).

    Raises:
        TypeError: when ``graph`` is not a dict.
        ValueError: when ``start`` is not a non-empty string, ``depth`` is
            negative, ``limit`` is below one, or ``types`` is empty or
            contains anything that is not one of :data:`EDGE_TYPES`.
    """
    if not isinstance(graph, dict):
        raise TypeError("walk requires a provenance graph dict")
    if not isinstance(start, str) or not start:
        raise ValueError("empty start")
    if isinstance(depth, bool) or not isinstance(depth, int) or depth < 0:
        raise ValueError("invalid depth")
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise ValueError("invalid limit")
    wanted: Optional[Set[str]] = None
    if types is not None:
        if isinstance(types, (str, bytes)):
            raise ValueError("invalid edge types")
        wanted = set(types)
        if not wanted or not wanted <= set(EDGE_TYPES):
            raise ValueError("invalid edge types")

    # Node index: the sections are the authoritative node set; the first
    # section that declares an ID owns it, so duplicate IDs are safe.
    nodes_index: Dict[str, dict] = {}
    for section in _SECTIONS:
        for node in graph.get(section) or ():
            if not isinstance(node, dict):
                continue
            node_id = node.get("id")
            if isinstance(node_id, str) and node_id not in nodes_index:
                nodes_index[node_id] = node

    # Adjacency in both directions, filtered by type, deduplicated; every
    # endpoint must be a node of the graph, so dangling edges are ignored.
    adjacency: Dict[str, List[_EdgeKey]] = {}
    seen_edges: Set[_EdgeKey] = set()
    for edge in graph.get("edges") or ():
        if not isinstance(edge, dict):
            continue
        key = (edge.get("type"), edge.get("from"), edge.get("to"))
        if not all(isinstance(part, str) for part in key):
            continue
        if wanted is not None and key[0] not in wanted:
            continue
        if key in seen_edges:
            continue
        if key[1] not in nodes_index or key[2] not in nodes_index:
            continue
        seen_edges.add(key)
        adjacency.setdefault(key[1], []).append(key)
        adjacency.setdefault(key[2], []).append(key)
    for neighbours in adjacency.values():
        neighbours.sort()

    found = start in nodes_index
    visited: Dict[str, Tuple[int, _EdgeKey]] = {}
    parent: Dict[str, _EdgeKey] = {}
    if found:
        visited[start] = (0, ("", "", ""))
    frontier: List[str] = [start] if found else []
    max_depth = 0
    truncated = False
    level = 0

    while frontier and level < depth:
        # One BFS level: candidates are collected from the whole frontier,
        # sorted by ID, and admitted while the node budget lasts.
        candidates: Dict[str, _EdgeKey] = {}
        for node_id in sorted(frontier):
            for key in adjacency.get(node_id, ()):
                neighbour = key[2] if key[1] == node_id else key[1]
                if neighbour == node_id or neighbour in visited:
                    continue
                candidates.setdefault(neighbour, key)
        admitted: List[str] = []
        for neighbour in sorted(candidates):
            if len(visited) >= limit:
                truncated = True
                break
            visited[neighbour] = (level + 1, candidates[neighbour])
            parent[neighbour] = candidates[neighbour]
            admitted.append(neighbour)
        frontier = admitted
        level += 1
        if admitted:
            max_depth = level
        if len(visited) >= limit:
            break

    node_entries: List[dict] = []
    for node_id in sorted(visited, key=lambda nid: (visited[nid][0], nid)):
        node_depth, via_key = visited[node_id]
        entry = dict(nodes_index[node_id])
        entry["depth"] = node_depth
        entry["via"] = None if via_key == ("", "", "") else _edge_dict(via_key)
        path: List[Dict[str, str]] = []
        current = node_id
        while current != start:
            key = parent[current]
            path.append(_edge_dict(key))
            current = key[1] if key[2] == current else key[2]
        path.reverse()
        entry["path"] = path
        node_entries.append(entry)

    edge_entries = [_edge_dict(key) for key in sorted(parent.values())]
    by_depth: Dict[int, int] = {}
    by_type: Dict[str, int] = {}
    for node_depth, via_key in visited.values():
        by_depth[node_depth] = by_depth.get(node_depth, 0) + 1
        if via_key != ("", "", ""):
            by_type[via_key[0]] = by_type.get(via_key[0], 0) + 1

    return {
        "start": start,
        "found": found,
        "nodes": node_entries,
        "edges": edge_entries,
        "depth": max_depth,
        "truncated": truncated,
        "counts": {
            "nodes": len(node_entries),
            "edges": len(edge_entries),
            "by_depth": by_depth,
            "by_type": by_type,
        },
    }