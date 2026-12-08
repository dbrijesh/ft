"""Mapping expression language (spec 10.4). Parsed with lark, compiled to closures, never eval'd.

Grammar covers: literals, lists, col()/row[...]/footer_row.col(n)/header_row.col(n), attribute access
(company_map(x).account), function calls with keyword args, arithmetic, comparisons, and/or/not, in.
"""
from __future__ import annotations

import hashlib
import re
import uuid as _uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import lru_cache
from typing import Any, Callable

from lark import Lark, Token, Tree
from lark.exceptions import LarkError, UnexpectedInput

GRAMMAR = r"""
?start: expr
?expr: or_expr
?or_expr: and_expr
        | or_expr "or" and_expr           -> or_
?and_expr: not_expr
         | and_expr "and" not_expr        -> and_
?not_expr: "not" not_expr                 -> not_
         | comparison
?comparison: sum
           | sum COMP_OP sum              -> compare
           | sum "in" sum                 -> in_
           | sum "not" "in" sum           -> not_in
?sum: product
    | sum ADD_OP product                  -> binop
?product: unary
        | product MUL_OP unary            -> binop
?unary: "-" unary                         -> neg
      | postfix
?postfix: atom
        | postfix "." NAME "(" [args] ")" -> method
        | postfix "." NAME                -> attr
        | postfix "[" expr "]"            -> index
?atom: NUMBER                             -> number
     | STRING                             -> string
     | "true"                             -> true
     | "false"                            -> false
     | "null"                             -> null
     | NAME "(" [args] ")"                -> call
     | NAME                               -> var
     | "(" expr ")"
     | "[" [expr ("," expr)*] "]"         -> list_
args: arg ("," arg)*
?arg: NAME "=" expr                       -> kwarg
    | expr
COMP_OP: "==" | "!=" | "<=" | ">=" | "<" | ">"
ADD_OP: "+" | "-"
MUL_OP: "*" | "/"
NAME: /[A-Za-z_][A-Za-z0-9_]*/
STRING: /'(?:[^'\\]|\\.)*'/ | /"(?:[^"\\]|\\.)*"/
NUMBER: /\d+(\.\d+)?/
%import common.WS
%ignore WS
"""

_parser = Lark(GRAMMAR, parser="lalr", maybe_placeholders=False)


class ExprError(Exception):
    def __init__(self, message: str, column: str | None = None):
        super().__init__(message)
        self.column = column


class ExprSyntaxError(ExprError):
    pass


class Obj(dict):
    """Result of company_map()/routing_info()/bic_info(); attribute access returns '' for missing keys."""


@dataclass
class RefData:
    lookups: dict[str, dict[str, Any]] = field(default_factory=dict)
    company_maps: dict[str, dict] = field(default_factory=dict)  # external id (upper) -> beneficiary info
    routing: dict[str, dict] = field(default_factory=dict)
    bic: dict[str, dict] = field(default_factory=dict)
    holidays: set = field(default_factory=set)
    today: date = field(default_factory=date.today)


@dataclass
class Env:
    row: dict[str, Any]
    raw: list[Any]
    ref: RefData
    vars: dict[str, Any] = field(default_factory=dict)
    header_rows: list[list[str]] = field(default_factory=list)
    footer_rows: list[list[str]] = field(default_factory=list)
    seqs: dict[str, int] = field(default_factory=dict)
    group: list[dict] | None = None  # aggregate context: canonical records in the group
    last_column: str | None = None


# ----------------------------------------------------------------- helpers
def _s(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, date):
        return v.isoformat()
    return str(v)


def _num(v: Any) -> Decimal:
    if isinstance(v, (int, float, Decimal)) and not isinstance(v, bool):
        return Decimal(str(v))
    s = _s(v).strip()
    if s == "":
        raise ExprError("Expected a number but the value is blank.")
    neg = s.startswith("(") and s.endswith(")")
    s2 = re.sub(r"[\s,$€£¥()]|USD|EUR|GBP", "", s)
    if s2.endswith("-"):
        neg, s2 = True, s2[:-1]
    try:
        d = Decimal(s2)
    except InvalidOperation:
        raise ExprError(f"{s!r} is not a number.")
    return -d if neg else d


def _pattern_to_strptime(p: str) -> str:
    out = p
    for a, b in (("YYYY", "%Y"), ("YY", "%y"), ("MM", "%m"), ("DD", "%d"), ("HH", "%H"), ("mm", "%M"), ("SS", "%S")):
        out = out.replace(a, b)
    out = re.sub(r"(?<!%)M", "%m", out)
    out = re.sub(r"(?<!%)D", "%d", out)
    return out


def _to_date(v: Any) -> date:
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = _s(v).strip()
    try:
        return date.fromisoformat(s[:10])
    except ValueError:
        raise ExprError(f"{s!r} is not a date (expected YYYY-MM-DD). Use parse_date(value, pattern).")


def _truthy(v: Any) -> bool:
    if isinstance(v, str):
        return v.strip() != ""
    return bool(v)


# ----------------------------------------------------------------- functions
FUNCS: dict[str, dict] = {}


def fn(name: str, min_args: int, max_args: int | None, returns: str, kwargs: tuple[str, ...] = (), lazy: bool = False,
       doc: str = ""):
    def deco(f: Callable):
        FUNCS[name] = {"f": f, "min": min_args, "max": max_args, "returns": returns, "kwargs": kwargs, "lazy": lazy, "doc": doc}
        return f
    return deco


@fn("col", 1, 1, "any", doc="Value of a source column by name or 1-based position")
def _col(env: Env, key):
    if isinstance(key, (int, Decimal, float)) and not isinstance(key, bool):
        i = int(key) - 1
        env.last_column = f"#{i + 1}"
        if env.raw and 0 <= i < len(env.raw):
            return env.raw[i]
        vals = list(env.row.values())
        return vals[i] if 0 <= i < len(vals) else ""
    k = _s(key)
    env.last_column = k
    if k in env.row:
        return env.row[k]
    # tolerant match: case/space-insensitive
    norm = re.sub(r"\s+", "", k).lower()
    for kk, vv in env.row.items():
        if re.sub(r"\s+", "", str(kk)).lower() == norm:
            return vv
    raise ExprError(f"The file has no column named {k!r}.", k)


@fn("trim", 1, 1, "text")
def _trim(env, v): return _s(v).strip()
@fn("upper", 1, 1, "text")
def _upper(env, v): return _s(v).upper()
@fn("lower", 1, 1, "text")
def _lower(env, v): return _s(v).lower()
@fn("left", 2, 2, "text")
def _left(env, v, n): return _s(v)[:int(n)]
@fn("right", 2, 2, "text")
def _right(env, v, n): return _s(v)[-int(n):] if int(n) else ""
@fn("substr", 2, 3, "text", doc="substr(value, start(1-based), length)")
def _substr(env, v, start, length=None):
    s = _s(v)
    st = int(start) - 1
    return s[st:] if length is None else s[st:st + int(length)]
@fn("pad_left", 2, 3, "text")
def _pad_left(env, v, n, ch=" "): return _s(v).rjust(int(n), _s(ch)[:1] or " ")
@fn("pad_right", 2, 3, "text")
def _pad_right(env, v, n, ch=" "): return _s(v).ljust(int(n), _s(ch)[:1] or " ")
@fn("replace", 3, 3, "text")
def _replace(env, v, a, b): return _s(v).replace(_s(a), _s(b))
@fn("regex_extract", 2, 3, "text")
def _regex_extract(env, v, pattern, group=0):
    try:
        m = re.search(_s(pattern), _s(v))
    except re.error as e:
        raise ExprError(f"Bad pattern: {e}")
    return m.group(int(group)) if m else ""
@fn("concat", 1, None, "text")
def _concat(env, *vs): return "".join(_s(v) for v in vs)
@fn("split", 2, 3, "any")
def _split(env, v, sep, idx=None):
    parts = _s(v).split(_s(sep))
    if idx is None:
        return [p.strip() for p in parts]
    i = int(idx)
    return parts[i].strip() if -len(parts) <= i < len(parts) else ""
@fn("len", 1, 1, "number")
def _len(env, v): return len(v) if isinstance(v, (list, dict)) else len(_s(v))
@fn("to_number", 1, 1, "number")
def _to_number(env, v): return _num(v)
@fn("to_minor", 1, 2, "number", doc="Money text to integer minor units")
def _to_minor(env, v, ccy="USD"):
    d = _num(v)
    exp = 0 if _s(ccy).upper() in ("JPY", "KRW") else 2
    return int((d * (10 ** exp)).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
@fn("abs", 1, 1, "number")
def _abs(env, v): return abs(_num(v))
@fn("round", 1, 2, "number")
def _round(env, v, digits=0): return _num(v).quantize(Decimal(1).scaleb(-int(digits)), rounding=ROUND_HALF_UP)
@fn("parse_date", 2, 2, "date")
def _parse_date(env, v, pattern):
    s = _s(v).strip()
    if not s:
        raise ExprError("The date is blank.")
    try:
        return datetime.strptime(s, _pattern_to_strptime(_s(pattern))).date()
    except ValueError:
        raise ExprError(f"{s!r} does not match the date pattern {_s(pattern)}.")
@fn("format_date", 2, 2, "text")
def _format_date(env, v, pattern): return _to_date(v).strftime(_pattern_to_strptime(_s(pattern)))
@fn("today", 0, 0, "date")
def _today(env): return env.ref.today
@fn("next_business_day", 1, 1, "date")
def _nbd(env, v):
    d = _to_date(v) + timedelta(days=1)
    while d.weekday() >= 5 or d in env.ref.holidays:
        d += timedelta(days=1)
    return d
@fn("add_days", 2, 2, "date")
def _add_days(env, v, n): return _to_date(v) + timedelta(days=int(n))
@fn("if", 3, 3, "any", lazy=True)
def _if(env, c, a, b): return a(env) if _truthy(c(env)) else b(env)
@fn("coalesce", 1, None, "any", lazy=True)
def _coalesce(env, *vs):
    for v in vs:
        try:
            x = v(env)
        except ExprError:
            continue
        if x not in (None, "") and not (isinstance(x, list) and not x):
            return x
    return ""
@fn("is_blank", 1, 1, "bool")
def _is_blank(env, v): return v is None or _s(v).strip() == ""
@fn("lookup", 2, 2, "any", kwargs=("default",))
def _lookup(env, table, key, default=None):
    t = env.ref.lookups.get(_s(table))
    if t is None:
        raise ExprError(f"There is no lookup table named {_s(table)!r}.")
    k = _s(key).strip()
    if k in t:
        return t[k]
    if default is not None:
        return default
    raise ExprError(f"{k!r} is not in lookup table {_s(table)!r}.")
@fn("company_map", 1, 1, "object")
def _company_map(env, ext):
    k = _s(ext).strip().upper()
    hit = env.ref.company_maps.get(k)
    if hit is None:
        raise ExprError(f"No company map entry for {_s(ext)!r}. Add it under Payments > Company maps.")
    return Obj(hit)
@fn("routing_info", 1, 1, "object")
def _routing_info(env, aba):
    from app.formats.nacha import aba_valid
    a = _s(aba).strip()
    info = env.ref.routing.get(a)
    return Obj({"valid": aba_valid(a), "found": info is not None, **(info or {})})
@fn("bic_info", 1, 1, "object")
def _bic_info(env, b):
    k = _s(b).strip().upper()
    info = env.ref.bic.get(k) or env.ref.bic.get(k[:8])
    return Obj({"found": info is not None, **(info or {})})
@fn("uuid", 0, 0, "text")
def _uuid_fn(env): return str(_uuid.uuid4())
@fn("seq", 1, 1, "number", doc="Per-run sequence")
def _seq(env, name):
    n = env.seqs.get(_s(name), 0) + 1
    env.seqs[_s(name)] = n
    return n
@fn("hash", 1, None, "text")
def _hash(env, *vs): return hashlib.sha256("|".join(_s(v) for v in vs).encode()).hexdigest()[:16]
@fn("sum_list", 2, 2, "number", doc="Sum a key across a nested list")
def _sum_list(env, items, key):
    if not isinstance(items, list):
        raise ExprError("sum_list needs a list.")
    return sum((_num(i.get(_s(key)) if isinstance(i, dict) else i) for i in items), Decimal(0))
@fn("pluck", 2, 2, "list", doc="Collect a key from a nested list")
def _pluck(env, items, key):
    if not isinstance(items, list):
        raise ExprError("pluck needs a list.")
    return [_s(i.get(_s(key))) if isinstance(i, dict) else _s(i) for i in items]


def _group_values(env: Env, path: str) -> list:
    if env.group is None:
        raise ExprError("Group functions can only be used in the aggregate section.")
    out = []
    for rec in env.group:
        cur: Any = rec
        for p in _s(path).split("."):
            cur = cur.get(p) if isinstance(cur, dict) else None
        out.append(cur)
    return out


@fn("sum_group", 1, 1, "number", doc="Sum a canonical field over the records in the group")
def _sum_group(env, path): return sum((_num(v) for v in _group_values(env, path) if v not in (None, "")), Decimal(0))
@fn("collect_group", 1, 1, "list")
def _collect_group(env, path):
    out = []
    for v in _group_values(env, path):
        if isinstance(v, list):
            out.extend(v)
        elif v not in (None, ""):
            out.append(v)
    return out
@fn("count_group", 0, 0, "number")
def _count_group(env): return len(env.group or [])
@fn("first_group", 1, 1, "any")
def _first_group(env, path):
    vals = _group_values(env, path)
    return vals[0] if vals else ""


# ----------------------------------------------------------------- compiler
class _RowProxy:
    def __init__(self, kind: str):
        self.kind = kind


def _unquote(tok: str) -> str:
    body = tok[1:-1]
    return re.sub(r"\\(.)", r"\1", body)


@lru_cache(maxsize=4096)
def parse(src: str) -> Tree:
    try:
        return _parser.parse(src)
    except UnexpectedInput as e:
        col = getattr(e, "column", "?")
        raise ExprSyntaxError(f"Syntax error at position {col}: check quotes, commas and brackets.")
    except LarkError as e:
        raise ExprSyntaxError(f"Syntax error: {e}")


def _cmp(op: str, a: Any, b: Any) -> bool:
    def norm(x):
        if isinstance(x, (int, float, Decimal)) and not isinstance(x, bool):
            return Decimal(str(x))
        if isinstance(x, date):
            return x.isoformat()
        return x
    a, b = norm(a), norm(b)
    if isinstance(a, Decimal) and isinstance(b, str):
        try:
            b = Decimal(b)
        except InvalidOperation:
            a = str(a)
    if isinstance(b, Decimal) and isinstance(a, str):
        try:
            a = Decimal(a)
        except InvalidOperation:
            b = str(b)
    try:
        return {"==": a == b, "!=": a != b}[op] if op in ("==", "!=") else {
            "<": lambda: a < b, "<=": lambda: a <= b, ">": lambda: a > b, ">=": lambda: a >= b}[op]()
    except TypeError:
        raise ExprError(f"Cannot compare {a!r} with {b!r}.")


def compile_tree(t: Tree | Token) -> Callable[[Env], Any]:
    if isinstance(t, Token):
        raise ExprSyntaxError(f"Unexpected {t}")
    d = t.data
    c = t.children
    if d == "number":
        v = Decimal(str(c[0]))
        v = int(v) if v == v.to_integral_value() and "." not in str(c[0]) else v
        return lambda env: v
    if d == "string":
        s = _unquote(str(c[0]))
        return lambda env: s
    if d == "true":
        return lambda env: True
    if d == "false":
        return lambda env: False
    if d == "null":
        return lambda env: None
    if d == "list_":
        items = [compile_tree(x) for x in c if x is not None]
        return lambda env: [f(env) for f in items]
    if d == "var":
        name = str(c[0])
        if name == "row":
            return lambda env: env.row
        if name in ("footer_row", "header_row"):
            return lambda env, n=name: _RowProxy(n)
        def _var(env, name=name):
            if name in env.vars:
                return env.vars[name]
            raise ExprError(f"Unknown name {name!r}.")
        return _var
    if d in ("or_", "and_"):
        parts = [compile_tree(x) for x in c]
        if d == "or_":
            return lambda env: any(_truthy(p(env)) for p in parts)
        return lambda env: all(_truthy(p(env)) for p in parts)
    if d == "not_":
        f = compile_tree(c[0])
        return lambda env: not _truthy(f(env))
    if d == "neg":
        f = compile_tree(c[0])
        return lambda env: -_num(f(env))
    if d == "compare":
        a, op, b = compile_tree(c[0]), str(c[1]), compile_tree(c[2])
        return lambda env: _cmp(op, a(env), b(env))
    if d in ("in_", "not_in"):
        a, b = compile_tree(c[0]), compile_tree(c[1])
        def _in(env):
            hay = b(env)
            x = a(env)
            res = x in hay if isinstance(hay, (list, dict)) else _s(x) in _s(hay)
            return res if d == "in_" else not res
        return _in
    if d == "binop":
        a, op, b = compile_tree(c[0]), str(c[1]), compile_tree(c[2])
        def _bin(env):
            x, y = a(env), b(env)
            if op == "+" and (isinstance(x, str) and not _isnum(x) or isinstance(y, str) and not _isnum(y)):
                return _s(x) + _s(y)
            if op == "+" and isinstance(x, date):
                return x + timedelta(days=int(y))
            xn, yn = _num(x), _num(y)
            if op == "+":
                return xn + yn
            if op == "-":
                return xn - yn
            if op == "*":
                return xn * yn
            if yn == 0:
                raise ExprError("Division by zero.")
            return xn / yn
        return _bin
    if d == "attr":
        base, name = compile_tree(c[0]), str(c[1])
        def _attr(env):
            o = base(env)
            if isinstance(o, dict):
                return o.get(name, "")
            raise ExprError(f"Cannot read .{name} here.")
        return _attr
    if d == "index":
        base, key = compile_tree(c[0]), compile_tree(c[1])
        def _index(env):
            o, k = base(env), key(env)
            if o is env.row:
                return _col(env, k)
            if isinstance(o, list):
                i = int(k)
                return o[i] if -len(o) <= i < len(o) else ""
            if isinstance(o, dict):
                return o.get(_s(k), "")
            raise ExprError("Cannot index this value.")
        return _index
    if d == "method":
        base, name = compile_tree(c[0]), str(c[1])
        args = [compile_tree(x) for x in (c[2].children if len(c) > 2 and c[2] is not None else [])]
        def _method(env):
            o = base(env)
            if isinstance(o, _RowProxy) and name == "col":
                n = int(_num(args[0](env))) if args else 1
                rows = env.footer_rows if o.kind == "footer_row" else env.header_rows
                if not rows:
                    raise ExprError(f"The file has no {o.kind.replace('_', ' ')}.")
                r = rows[-1] if o.kind == "footer_row" else rows[0]
                return r[n - 1].strip() if 0 < n <= len(r) else ""
            raise ExprError(f"Unknown method .{name}().")
        return _method
    if d == "call":
        name = str(c[0])
        spec = FUNCS.get(name)
        if spec is None:
            raise ExprSyntaxError(f"Unknown function {name}().")
        raw_args = c[1].children if len(c) > 1 and c[1] is not None else []
        pos, kw = [], {}
        for a in raw_args:
            if isinstance(a, Tree) and a.data == "kwarg":
                kw[str(a.children[0])] = compile_tree(a.children[1])
            else:
                pos.append(compile_tree(a))
        f = spec["f"]
        if spec["lazy"]:
            return lambda env: f(env, *pos)
        def _call(env):
            return f(env, *[p(env) for p in pos], **{k: v(env) for k, v in kw.items()})
        return _call
    if d == "args":
        raise ExprSyntaxError("Unexpected argument list.")
    raise ExprSyntaxError(f"Unsupported expression ({d}).")


def _isnum(s: str) -> bool:
    try:
        Decimal(s)
        return True
    except InvalidOperation:
        return False


@lru_cache(maxsize=4096)
def compile_expr(src: str) -> Callable[[Env], Any]:
    return compile_tree(parse(src))


def evaluate(src: str, env: Env) -> Any:
    return compile_expr(src)(env)


# ----------------------------------------------------------------- type checker
@dataclass
class CheckIssue:
    severity: str
    message: str


TARGET_KINDS = {"number": {"number", "any"}, "date": {"date", "text", "any"}, "text": {"text", "any", "number", "date"},
                "list": {"list", "any"}, "bool": {"bool", "any"}, "any": {"text", "number", "date", "list", "bool", "any", "object"}}


def _infer(t: Tree | Token, issues: list[CheckIssue], headers: list[str] | None, allowed_vars: set[str]) -> str:
    if isinstance(t, Token):
        return "any"
    d, c = t.data, t.children
    if d == "number":
        return "number"
    if d == "string":
        return "text"
    if d in ("true", "false"):
        return "bool"
    if d == "null":
        return "any"
    if d == "list_":
        for x in c:
            if x is not None:
                _infer(x, issues, headers, allowed_vars)
        return "list"
    if d == "var":
        name = str(c[0])
        if name not in ("row", "footer_row", "header_row") and name not in allowed_vars:
            issues.append(CheckIssue("error", f"Unknown name {name!r}."))
        return "any"
    if d in ("or_", "and_", "not_", "compare", "in_", "not_in"):
        for x in c:
            if isinstance(x, Tree):
                _infer(x, issues, headers, allowed_vars)
        return "bool"
    if d == "neg":
        _infer(c[0], issues, headers, allowed_vars)
        return "number"
    if d == "binop":
        a = _infer(c[0], issues, headers, allowed_vars)
        b = _infer(c[2], issues, headers, allowed_vars)
        if str(c[1]) == "+" and "text" in (a, b):
            return "text"
        return "number"
    if d == "attr":
        _infer(c[0], issues, headers, allowed_vars)
        return "text"
    if d == "index":
        base = c[0]
        if isinstance(base, Tree) and base.data == "var" and str(base.children[0]) == "row":
            k = c[1]
            if headers is not None and isinstance(k, Tree) and k.data == "string":
                name = _unquote(str(k.children[0]))
                if name not in headers:
                    issues.append(CheckIssue("warning", f"The sample file has no column {name!r}."))
            return "any"
        _infer(base, issues, headers, allowed_vars)
        _infer(c[1], issues, headers, allowed_vars)
        return "any"
    if d == "method":
        if str(c[1]) != "col":
            issues.append(CheckIssue("error", f"Unknown method .{c[1]}()."))
        return "text"
    if d == "call":
        name = str(c[0])
        spec = FUNCS.get(name)
        raw_args = c[1].children if len(c) > 1 and c[1] is not None else []
        if spec is None:
            issues.append(CheckIssue("error", f"Unknown function {name}()."))
            return "any"
        pos = [a for a in raw_args if not (isinstance(a, Tree) and a.data == "kwarg")]
        kws = [str(a.children[0]) for a in raw_args if isinstance(a, Tree) and a.data == "kwarg"]
        if len(pos) < spec["min"] or (spec["max"] is not None and len(pos) > spec["max"]):
            rng = f"{spec['min']}" if spec["min"] == spec["max"] else f"{spec['min']} to {spec['max'] if spec['max'] is not None else 'any number of'}"
            issues.append(CheckIssue("error", f"{name}() takes {rng} argument(s); {len(pos)} given."))
        for k in kws:
            if k not in spec["kwargs"]:
                issues.append(CheckIssue("error", f"{name}() has no option {k}=."))
        for a in raw_args:
            node = a.children[1] if isinstance(a, Tree) and a.data == "kwarg" else a
            _infer(node, issues, headers, allowed_vars)
        if name == "col" and headers is not None and pos and isinstance(pos[0], Tree) and pos[0].data == "string":
            col_name = _unquote(str(pos[0].children[0]))
            norm = {re.sub(r"\s+", "", h).lower() for h in headers}
            if col_name not in headers and re.sub(r"\s+", "", col_name).lower() not in norm:
                issues.append(CheckIssue("error", f"The sample file has no column {col_name!r}."))
        if name in ("parse_date", "format_date") and len(pos) == 2 and isinstance(pos[1], Tree) and pos[1].data == "string":
            pat = _unquote(str(pos[1].children[0]))
            if not re.search(r"YY|MM|DD|M|D", pat):
                issues.append(CheckIssue("error", f"Date pattern {pat!r} has no YYYY/MM/DD parts."))
        if name == "lookup" and pos and isinstance(pos[0], Tree) and pos[0].data == "string" and "lookup_tables" in allowed_vars:
            pass
        return spec["returns"]
    return "any"


def type_check(src: str, *, expected: str = "any", headers: list[str] | None = None,
               allowed_vars: set[str] | None = None, lookup_tables: set[str] | None = None) -> list[CheckIssue]:
    try:
        tree = parse(src)
    except ExprSyntaxError as e:
        return [CheckIssue("error", str(e))]
    issues: list[CheckIssue] = []
    kind = _infer(tree, issues, headers, allowed_vars or set())
    if expected in TARGET_KINDS and kind not in TARGET_KINDS[expected] and kind != "object":
        issues.append(CheckIssue("error", f"This gives a {kind} but the field needs a {expected}."))
    if lookup_tables is not None:
        for m in re.finditer(r"lookup\(\s*['\"]([^'\"]+)['\"]", src):
            if m.group(1) not in lookup_tables:
                issues.append(CheckIssue("error", f"There is no lookup table named {m.group(1)!r}."))
    return issues


def referenced_columns(src: str) -> list[str]:
    return [m.group(2) for m in re.finditer(r"(col\(|row\[)\s*['\"]([^'\"]+)['\"]", src)]


def function_catalog() -> list[dict]:
    return [{"name": k, "min": v["min"], "max": v["max"], "returns": v["returns"], "doc": v["doc"]} for k, v in sorted(FUNCS.items())]
