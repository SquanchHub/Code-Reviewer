"""Features (B-5): one per entry point, the symbols reachable from it over resolved edges.

Breadth-first from the entry (depth 0). Callees are visited in call-line order, so depth and
order are deterministic. Unresolved edges are not followed; edges into a class are kept but
not followed further (a class has no outgoing edges).
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from app.graph.edges import Edge
from app.graph.entry_points import EntryPoint


@dataclass
class Feature:
    entry: EntryPoint
    depths: dict[str, int]  # qualname -> BFS depth, in visit order


def build_features(entries: list[EntryPoint], edges: list[Edge]) -> list[Feature]:
    out: dict[str, list[tuple[int, str]]] = {}
    for e in edges:
        if e.callee is not None and e.callee != e.caller:
            out.setdefault(e.caller, []).append((e.line, e.callee))
    for callees in out.values():
        callees.sort()

    features = []
    for entry in entries:
        depths = {entry.qualname: 0}
        queue = deque([entry.qualname])
        while queue:
            q = queue.popleft()
            for _, callee in out.get(q, []):
                if callee not in depths:
                    depths[callee] = depths[q] + 1
                    queue.append(callee)
        features.append(Feature(entry, depths))
    return features
