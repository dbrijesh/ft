"""Mapping canvas <-> profile definition (spec 11.5).

Graph shape (canvas_json):
  {"nodes": [{"id", "type", "position": {"x", "y"}, "data": {...}}], "edges": [{"id", "source", "sourceHandle", "target", "targetHandle"}],
   "viewport": {...}}

Node types
  source      one node; output handles "col:<column name>"
  target      one node; input handles "field:<canonical path>"; data.order keeps the definition order
  format | convert | combine | condition | lookup | company_map
              function nodes: data.fn and data.args, each arg {"input": n} (input handle "in<n>") or {"literal": "<expr text>"};
              data.kwargs {name: "<expr text>"}; output handle "out"
  constant    data.value; output "out"
  expression  data.expr, free text; "$in0", "$in1"... are replaced by the inputs; output "out".
              Edges into handle "ref" only show which columns the text reads and are ignored by the compiler.
  split       data.by -> grouping.by           aggregate  data -> aggregate
  filter      data.condition -> source.row_filter
  validate    data -> one validation rule       note       sticky note, ignored

compile_graph(graph, base) returns a definition; decompile(definition) returns a graph. For any valid definition,
normalize(compile_graph(decompile(d), d)) == normalize(d).
"""
from __future__ import annotations

import re
from typing import Any

from lark import Token, Tree

from app.modules.mapping import expr as X

FN_KIND = {
    **{f: "format" for f in ("trim", "upper", "lower", "left", "right", "substr", "pad_left", "pad_right", "replace", "regex_extract")},
    **{f: "convert" for f in ("to_number", "to_minor", "parse_date", "format_date", "abs", "round", "next_business_day", "add_days")},
    **{f: "combine" for f in ("concat", "split", "coalesce")},
    "if": "condition", "lookup": "lookup", "company_map": "company_map",
}
FUNCTION_NODES = {"format", "convert", "combine", "condition", "lookup", "company_map"}
PROFILE_NODES = {"split", "aggregate", "filter", "validate"}


class GraphError(ValueError):
    pass


# ============================================================================ canonical printer
_PREC = {"or_": 1, "and_": 2, "not_": 3, "compare": 4, "in_": 4, "not_in": 4, "binop+": 5, "binop*": 6, "neg": 7}


def _prec(t) -> int:
    if not isinstance(t, Tree):
        return 99
    if t.data == "binop":
        return _PREC["binop+"] if str(t.children[1]) in "+-" else _PREC["binop*"]
    return _PREC.get(t.data, 99)


def _q(s: str) -> str:
    return "'" + s.replace("\\", "\\\\").replace("'", "\\'") + "'"


def unparse(t: Tree | Token) -> str:
    if isinstance(t, Token):
        return str(t)
    d, c = t.data, t.children

    def wrap(child, min_prec: int) -> str:
        s = unparse(child)
        return f"({s})" if _prec(child) < min_prec else s
    if d == "number":
        return str(c[0])
    if d == "string":
        return _q(X._unquote(str(c[0])))
    if d in ("true", "false", "null"):
        return d
    if d == "var":
        return str(c[0])
    if d == "call":
        return f"{c[0]}({_args(c[1:])})"
    if d == "method":
        return f"{wrap(c[0], 99)}.{c[1]}({_args(c[2:])})"
    if d == "attr":
        return f"{wrap(c[0], 99)}.{c[1]}"
    if d == "index":
        return f"{wrap(c[0], 99)}[{unparse(c[1])}]"
    if d == "list_":
        return "[" + ", ".join(unparse(x) for x in c if x is not None) + "]"
    if d == "neg":
        return "-" + wrap(c[0], _PREC["neg"])
    if d == "not_":
        return "not " + wrap(c[0], _PREC["not_"])
    if d in ("or_", "and_"):
        p = _PREC[d]
        word = "or" if d == "or_" else "and"
        return f"{wrap(c[0], p)} {word} {wrap(c[1], p + 1)}"
    if d == "compare":
        return f"{wrap(c[0], 5)} {c[1]} {wrap(c[2], 5)}"
    if d == "in_":
        return f"{wrap(c[0], 5)} in {wrap(c[1], 5)}"
    if d == "not_in":
        return f"{wrap(c[0], 5)} not in {wrap(c[1], 5)}"
    if d == "binop":
        p = _prec(t)
        return f"{wrap(c[0], p)} {c[1]} {wrap(c[2], p + 1)}"
    raise GraphError(f"Cannot print expression part {d}.")


def _args(children: list) -> str:
    parts = []
    for a in children:
        if a is None:
            continue
        if isinstance(a, Tree) and a.data == "args":
            parts.extend(_one_arg(x) for x in a.children)
        else:
            parts.append(_one_arg(a))
    return ", ".join(parts)


def _one_arg(a) -> str:
    if isinstance(a, Tree) and a.data == "kwarg":
        return f"{a.children[0]}={unparse(a.children[1])}"
    return unparse(a)


def normalize_expr(src: str) -> str:
    return unparse(X.parse(src))


def normalize(defn: dict) -> dict:
    """Definition with every expression in canonical form (used to prove the round trip)."""
    d = {**defn}
    d["field_mappings"] = [{**m, "expr": normalize_expr(m["expr"])} if m.get("expr") is not None else
                           {k: v for k, v in m.items() if k != "expr" or v is not None} for m in defn.get("field_mappings") or []]
    for m in d["field_mappings"]:
        if m.get("expr") is not None:
            m.pop("const", None)
        elif "const" in m:
            m.pop("expr", None)
    return d


# ============================================================================ decompile
def _is_col(t) -> str | None:
    if isinstance(t, Tree) and t.data == "call" and str(t.children[0]) == "col":
        args = [a for a in t.children[1:] if a is not None]
        if len(args) == 1 and isinstance(args[0], Tree) and args[0].data == "args":
            args = args[0].children
        if len(args) == 1 and isinstance(args[0], Tree) and args[0].data == "string":
            return X._unquote(str(args[0].children[0]))
    return None


def _is_literal(t) -> bool:
    if isinstance(t, Tree) and t.data in ("number", "string", "true", "false", "null"):
        return True
    if isinstance(t, Tree) and t.data == "neg":
        return _is_literal(t.children[0])
    if isinstance(t, Tree) and t.data == "list_":
        return all(_is_literal(x) for x in t.children if x is not None)
    return False


def _call_args(t: Tree) -> list:
    out = []
    for a in t.children[1:]:
        if a is None:
            continue
        if isinstance(a, Tree) and a.data == "args":
            out.extend(a.children)
        else:
            out.append(a)
    return out


def _cols_in(t) -> list[str]:
    found = []
    if isinstance(t, Tree):
        c = _is_col(t)
        if c is not None:
            return [c]
        for ch in t.children:
            found += _cols_in(ch)
    return found


class _Builder:
    def __init__(self):
        self.nodes: list[dict] = []
        self.edges: list[dict] = []
        self.n = 0
        self.columns: list[str] = []

    def nid(self, prefix: str) -> str:
        self.n += 1
        return f"{prefix}{self.n}"

    def edge(self, source: str, sh: str, target: str, th: str) -> None:
        self.edges.append({"id": f"e{len(self.edges) + 1}", "source": source, "sourceHandle": sh, "target": target, "targetHandle": th})

    def col(self, name: str) -> tuple[str, str]:
        if name not in self.columns:
            self.columns.append(name)
        return "source", f"col:{name}"

    def build(self, t) -> tuple[str, str]:
        """Returns (node id, output handle) producing the value of t."""
        c = _is_col(t)
        if c is not None:
            return self.col(c)
        if isinstance(t, Tree) and t.data == "call" and str(t.children[0]) in FN_KIND:
            args = _call_args(t)
            spec_args, kwargs, inputs = [], {}, []
            for a in args:
                if isinstance(a, Tree) and a.data == "kwarg":
                    if not _is_literal(a.children[1]):
                        return self.expression(t)
                    kwargs[str(a.children[0])] = unparse(a.children[1])
                elif _is_literal(a):
                    spec_args.append({"literal": unparse(a)})
                else:
                    spec_args.append({"input": len(inputs)})
                    inputs.append(a)
            fn = str(t.children[0])
            nid = self.nid("n")
            self.nodes.append({"id": nid, "type": FN_KIND[fn], "position": {"x": 0, "y": 0},
                               "data": {"fn": fn, "args": spec_args, "kwargs": kwargs}})
            for i, a in enumerate(inputs):
                src, sh = self.build(a)
                self.edge(src, sh, nid, f"in{i}")
            return nid, "out"
        return self.expression(t)

    def expression(self, t) -> tuple[str, str]:
        nid = self.nid("x")
        self.nodes.append({"id": nid, "type": "expression", "position": {"x": 0, "y": 0}, "data": {"expr": unparse(t)}})
        for c in dict.fromkeys(_cols_in(t)):
            src, sh = self.col(c)
            self.edge(src, sh, nid, "ref")
        return nid, "out"


def decompile(defn: dict, source_columns: list[str] | None = None) -> dict:
    b = _Builder()
    b.columns = list(source_columns or [])
    order = []
    for m in defn.get("field_mappings") or []:
        tgt = m["target"]
        order.append(tgt)
        if m.get("expr") is None:
            nid = b.nid("c")
            b.nodes.append({"id": nid, "type": "constant", "position": {"x": 0, "y": 0}, "data": {"value": m.get("const")}})
            b.edge(nid, "out", "target", f"field:{tgt}")
            continue
        src, sh = b.build(X.parse(m["expr"]))
        b.edge(src, sh, "target", f"field:{tgt}")
    extra = []
    if (defn.get("grouping") or {}).get("by"):
        extra.append({"id": "split", "type": "split", "data": {"by": list(defn["grouping"]["by"])}})
    if defn.get("aggregate"):
        extra.append({"id": "aggregate", "type": "aggregate", "data": dict(defn["aggregate"])})
    if (defn.get("source") or {}).get("row_filter"):
        extra.append({"id": "filter", "type": "filter", "data": {"condition": defn["source"]["row_filter"]}})
    for i, v in enumerate(defn.get("validations") or []):
        extra.append({"id": f"v{i + 1}", "type": "validate", "data": {k: val for k, val in v.items() if val not in (None, [], "")}})
    for e in extra:
        e["position"] = {"x": 0, "y": 0}
    nodes = [{"id": "source", "type": "source", "position": {"x": 0, "y": 0}, "data": {"columns": b.columns}},
             *b.nodes, *extra,
             {"id": "target", "type": "target", "position": {"x": 0, "y": 0}, "data": {"format": defn.get("target"), "order": order}}]
    return layout({"nodes": nodes, "edges": b.edges})


def layout(graph: dict) -> dict:
    """Simple left-to-right layered layout (the browser tidies with elkjs)."""
    incoming: dict[str, list[str]] = {}
    for e in graph["edges"]:
        incoming.setdefault(e["target"], []).append(e["source"])
    depth: dict[str, int] = {}

    def d(nid: str, seen: frozenset = frozenset()) -> int:
        if nid in depth:
            return depth[nid]
        if nid == "source" or nid in seen:
            return 0
        v = 1 + max((d(s, seen | {nid}) for s in incoming.get(nid, [])), default=0)
        depth[nid] = v
        return v
    for n in graph["nodes"]:
        d(n["id"])
    maxd = max([v for k, v in depth.items() if k != "target"] + [1])
    rows: dict[int, int] = {}
    for n in graph["nodes"]:
        if n["id"] == "source":
            col = 0
        elif n["id"] == "target":
            col = maxd + 1
        elif n["type"] in PROFILE_NODES or n["type"] == "note":
            col = maxd + 2
        else:
            col = depth.get(n["id"], 1)
        r = rows.get(col, 0)
        rows[col] = r + 1
        n["position"] = {"x": col * 300, "y": r * 110}
    return graph


# ============================================================================ compile
def _lit(v: Any) -> str:
    if v is None:
        return "null"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, list):
        return "[" + ", ".join(_lit(x) for x in v) + "]"
    return _q(str(v))


def _builder(graph: dict):
    """(nodes by id, edges into each input, value(node, handle) -> expression text)."""
    nodes = {n["id"]: n for n in graph.get("nodes") or []}
    into: dict[tuple[str, str], tuple[str, str]] = {}
    for e in graph.get("edges") or []:
        th = e.get("targetHandle") or "in0"
        if th == "ref":
            continue
        key = (e["target"], th)
        if key in into:
            raise GraphError(f"Two edges feed the same input ({e['target']} {th}). Remove one.")
        into[key] = (e["source"], e.get("sourceHandle") or "out")

    def value(nid: str, handle: str, stack: tuple = ()) -> str:
        if nid in stack:
            raise GraphError("The canvas has a loop. Remove an edge so values flow left to right.")
        n = nodes.get(nid)
        if n is None:
            raise GraphError(f"An edge points to a node that no longer exists ({nid}).")
        t, data = n["type"], n.get("data") or {}
        if t == "source":
            if not handle.startswith("col:"):
                raise GraphError("Connect from a source column.")
            return f"col({_q(handle[4:])})"
        if t == "constant":
            return _lit(data.get("value"))
        if t in FUNCTION_NODES:
            parts = []
            for a in data.get("args") or []:
                if "input" in a:
                    src = into.get((nid, f"in{a['input']}"))
                    if src is None:
                        raise GraphError(f"The {data.get('fn')} node has an empty input. Connect it or remove the node.")
                    parts.append(value(*src, stack=stack + (nid,)))
                else:
                    parts.append(a["literal"])
            parts += [f"{k}={v}" for k, v in (data.get("kwargs") or {}).items()]
            return f"{data['fn']}({', '.join(parts)})"
        if t == "expression":
            text = data.get("expr") or ""
            if not text.strip():
                raise GraphError("An expression node is empty.")

            def sub(m):
                src = into.get((nid, f"in{m.group(1)}"))
                if src is None:
                    raise GraphError(f"The expression uses $in{m.group(1)} but nothing is connected to it.")
                return f"({value(*src, stack=stack + (nid,))})"
            return re.sub(r"\$in(\d+)", sub, text)
        raise GraphError(f"A {t} node cannot feed a field.")
    return nodes, into, value


def compile_graph(graph: dict, base: dict) -> dict:
    nodes, into, value = _builder(graph)
    order = list(((nodes.get("target") or {}).get("data") or {}).get("order") or [])
    mappings: dict[str, dict] = {}
    for (tid, th), (src, sh) in into.items():
        if tid != "target" or not th.startswith("field:"):
            continue
        path = th[6:]
        n = nodes.get(src)
        if n is not None and n["type"] == "constant":
            mappings[path] = {"target": path, "const": (n.get("data") or {}).get("value")}
        else:
            text = value(src, sh)
            X.parse(text)  # type/syntax check on save
            mappings[path] = {"target": path, "expr": text}
    ordered = [mappings[p] for p in order if p in mappings] + [m for p, m in mappings.items() if p not in order]
    out = {**base, "field_mappings": ordered}
    by_type = {}
    for n in nodes.values():
        by_type.setdefault(n["type"], []).append(n)
    out["grouping"] = {"by": list((by_type["split"][0].get("data") or {}).get("by") or [])} if by_type.get("split") else {"by": []}
    out["aggregate"] = dict(by_type["aggregate"][0]["data"]) if by_type.get("aggregate") else None
    src = dict(base.get("source") or {})
    src["row_filter"] = (by_type["filter"][0].get("data") or {}).get("condition") if by_type.get("filter") else None
    out["source"] = src
    vals = sorted(by_type.get("validate") or [], key=lambda n: int(n["id"][1:]) if re.fullmatch(r"v\d+", n["id"]) else 10**6)
    out["validations"] = [dict(n.get("data") or {}) for n in vals]
    return out


# ============================================================================ live values (spec 11.5 "Live data on the canvas")
def _type_of(v: Any) -> str:
    from datetime import date as _d
    from decimal import Decimal
    if v is None or v == "":
        return "empty"
    if isinstance(v, bool):
        return "bool"
    if isinstance(v, (int, float, Decimal)):
        return "number"
    if isinstance(v, _d):
        return "date"
    if isinstance(v, (list, tuple)):
        return "list"
    return "text"


def _show(v: Any) -> Any:
    from datetime import date as _d
    from decimal import Decimal
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    if isinstance(v, _d):
        return v.isoformat()
    if isinstance(v, (list, tuple)):
        return [_show(x) for x in v]
    return v


def live_values(graph: dict, base: dict, data: bytes, ref, row_index: int = 0, max_rows: int = 100) -> dict:
    """Values entering and leaving every node for one sample row, and a success rate per target field over all rows."""
    from app.formats import sources
    from app.modules.mapping.engine import _field_types, normalize as norm_field
    nodes, into, value = _builder(graph)
    src_spec = dict((base.get("source") or {}))
    it, meta = sources.read(data, src_spec)
    rows = []
    for r in it:
        rows.append(r)
        if len(rows) >= max_rows:
            break
    if not rows:
        return {"rows": 0, "row_index": 0, "nodes": {}, "fields": {}, "columns": meta.headers}
    row_index = max(0, min(row_index, len(rows) - 1))
    exprs: dict[str, str] = {}
    problems: dict[str, str] = {}
    for nid, n in nodes.items():
        if n["type"] in ("source", "target", "note") or n["type"] in PROFILE_NODES:
            continue
        try:
            exprs[nid] = value(nid, "out")
        except GraphError as e:
            problems[nid] = str(e)
    compiled = {}
    for nid, e in exprs.items():  # one half-typed node must not blank the live values of the others
        try:
            compiled[nid] = X.compile_tree(X.parse(e))
        except X.ExprError as err:
            problems[nid] = str(err)

    def env_for(r):
        return X.Env(row=r.values, raw=r.raw, ref=ref, header_rows=meta.header_rows, footer_rows=meta.footer_rows, seqs={})
    env = env_for(rows[row_index])
    out_nodes: dict[str, dict] = {}
    for nid, f in compiled.items():
        try:
            v = f(env)
            out_nodes[nid] = {"out": _show(v), "type": _type_of(v)}
        except Exception as e:  # noqa: BLE001
            out_nodes[nid] = {"error": str(e)}
    for nid, msg in problems.items():
        out_nodes[nid] = {"error": msg}
    for (tid, th), (sid, sh) in into.items():
        if tid in out_nodes or tid in compiled:
            if sid == "source":
                v = rows[row_index].values.get(sh[4:])
                out_nodes.setdefault(tid, {}).setdefault("in", {})[th] = _show(v)
            elif sid in out_nodes and "out" in out_nodes[sid]:
                out_nodes.setdefault(tid, {}).setdefault("in", {})[th] = out_nodes[sid]["out"]
    ftypes = _field_types(base.get("target") or "canonical_payment")
    fields: dict[str, dict] = {}
    for (tid, th), (sid, sh) in into.items():
        if tid != "target" or not th.startswith("field:"):
            continue
        path = th[6:]
        n = nodes.get(sid)
        if n is not None and n["type"] == "constant":
            fields[path] = {"ok": len(rows), "total": len(rows), "failing_rows": [], "value": _show((n.get("data") or {}).get("value")),
                            "type": _type_of((n.get("data") or {}).get("value"))}
            continue
        if sid == "source":
            f = X.compile_tree(X.parse(f"col({_q(sh[4:])})"))
        elif sid in compiled:
            f = compiled[sid]
        else:
            fields[path] = {"ok": 0, "total": len(rows), "failing_rows": [], "error": problems.get(sid, "Not connected")}
            continue
        ok, failing, cur, raw_cur = 0, [], None, None
        for i, r in enumerate(rows):
            try:
                raw = f(env_for(r))
                v = norm_field(raw, ftypes.get(path, "any"))
                ok += 1
                if i == row_index:
                    cur, raw_cur = v, raw
            except Exception as e:  # noqa: BLE001
                failing.append({"row": r.no, "message": str(e)[:200]})
        want = ftypes.get(path, "any")
        got = _type_of(raw_cur)
        mismatch = (want in ("number", "money") and got not in ("number", "empty")) or (want == "date" and got not in ("date", "empty"))
        fields[path] = {"ok": ok, "total": len(rows), "failing_rows": failing[:20], "value": _show(cur), "type": got, "expected": want,
                        "type_mismatch": mismatch}
    return {"rows": len(rows), "row_index": row_index, "row_no": rows[row_index].no, "columns": meta.headers,
            "source": {k: _show(v) for k, v in rows[row_index].values.items()}, "nodes": out_nodes, "fields": fields}
