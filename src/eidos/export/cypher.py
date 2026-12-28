"""Idempotent Cypher script (docling-graph MERGE pattern): one uniqueness constraint per node label, nodes
MERGEd on their stable id with SET for the other properties, relationships MERGEd on relationship_id between
MATCHed endpoints. Re-running the script against the same database changes nothing.

Written in the same streaming pass as nodes.jsonl / edges.jsonl - the graph never sits in memory."""

from __future__ import annotations

import json
import math
import re
from typing import Any, TextIO

_PLAIN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def label(kind: str) -> str:
    """Node kind -> Neo4j label: toc_node -> TocNode."""
    return "".join(p.capitalize() for p in str(kind).split("_")) or "Node"


def _esc(v: str) -> str:
    return (v.replace("\\", "\\\\").replace("'", "\\'").replace('"', '\\"').replace("\n", "\\n")
            .replace("\r", "\\r"))


def _q(v: str) -> str:
    return f'"{_esc(v)}"'


def _key(name: str) -> str:
    return name if _PLAIN.match(name) else "`" + name.replace("`", "``") + "`"


def value(v: Any) -> str:
    """Cypher literal: bool/int/finite float as-is, homogeneous scalar lists as lists, everything else JSON text."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, float):
        return repr(v) if math.isfinite(v) else _q(str(v))
    if isinstance(v, str):
        return _q(v)
    if isinstance(v, (list, tuple)):
        vals = list(v)
        if vals and all(isinstance(x, str) for x in vals):
            return "[" + ", ".join(_q(x) for x in vals) + "]"
        if vals and all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in vals):
            return "[" + ", ".join(value(x) for x in vals) + "]"
        if not vals:
            return "[]"
    return _q(json.dumps(v, ensure_ascii=False, sort_keys=True, default=str))


def _props(d: dict) -> str:
    items = [(k, v) for k, v in sorted(d.items()) if v is not None]
    return ", ".join(f"x.{_key(k)} = {value(v)}" for k, v in items)


class CypherWriter:
    def __init__(self, f: TextIO, kinds: list[str]):
        self.f = f
        f.write("// Eidos graph export - idempotent: safe to re-run (nodes and relationships MERGEd on id).\n")
        f.write("// Load with: cypher-shell -f graph.cypher\n\n// --- Constraints ---\n")
        for k in sorted(kinds):
            lab = label(k)
            f.write(f"CREATE CONSTRAINT {lab.lower()}_id IF NOT EXISTS FOR (n:{lab}) REQUIRE n.id IS UNIQUE;\n")
        f.write("\n// --- Nodes ---\n")
        self._edges_started = False
        self.nodes = 0
        self.edges = 0

    def node(self, rec: dict) -> None:
        props = {"kind": rec["kind"], "type": rec["type"], "status": rec["status"], "confidence": rec["confidence"],
                 "document_version_id": rec["document_version_id"], "schema_version": rec["schema_version"],
                 "source_refs": rec["source_refs"] or None}
        for k, v in (rec.get("attributes") or {}).items():
            props.setdefault(f"a_{k}" if k in props or k == "id" else k, v)
        self.f.write(f"MERGE (x:{label(rec['kind'])} {{id: {_q(rec['id'])}}})")
        body = _props(props)
        self.f.write(f" SET {body};\n" if body else ";\n")
        self.nodes += 1

    def edge(self, rec: dict) -> None:
        if not self._edges_started:
            self.f.write("\n// --- Relationships ---\n")
            self._edges_started = True
        rel = re.sub(r"[^A-Za-z0-9_]", "_", rec["relationship_type"]).upper() or "RELATED_TO"
        props = {"relationship_type": rec["relationship_type"], "method": rec["method"], "tier": rec["tier"],
                 "status": rec["status"], "confidence": rec["confidence"], "origin": rec["origin"],
                 "evidence_refs": rec["evidence_refs"] or None,
                 "attributes": rec["attributes"] or None}
        self.f.write(f"MATCH (a:{label(rec['source_kind'])} {{id: {_q(rec['source_node_id'])}}}) "
                     f"MATCH (b:{label(rec['target_kind'])} {{id: {_q(rec['target_node_id'])}}}) "
                     f"MERGE (a)-[x:{rel} {{id: {_q(rec['relationship_id'])}}}]->(b) SET {_props(props)};\n")
        self.edges += 1
