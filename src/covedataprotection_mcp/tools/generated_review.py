"""Review decisions applied on top of the generated operation table (see generated_ops.py).

Only plain reads are registered. Reads that return pricing, templates or other content that cannot be shown to be free of
withheld data are restricted_read and stay unregistered. Body keys are checked against the documented fields and the
withheld-key pattern, so the free-form body cannot probe withheld columns. Lists are paged locally (limit/offset).
"""
import json
import re

DEMOTE = frozenset("covedataprotection_" + n for n in (
    "enumerate_products", "get_product_info", "get_product_info_with_extra_features", "find_product_by_name",
    "get_partner_price_currency", "enumerate_templates", "enumerate_ever_hosted_accounts",
))
PAGE_MAX = 50


def _local(py, desc):
    return {"py": py, "wire": py, "loc": "local", "req": False, "type": "integer", "item": None, "enum": None, "csv": False,
            "desc": desc, "local": True}


def apply(ops):
    for op in ops:
        if op["name"] in DEMOTE and op["cls"] == "read":
            op["cls"] = "restricted_read"
        if op["cls"] != "read" or any(p.get("local") for p in op["params"]):
            continue
        op["params"] = op["params"] + [
            _local("limit", "Items of a list to return, 1-50 (default 50). Applied locally."),
            _local("offset", "Items of a list to skip; use the offset named in a truncated reply to get the next page. Applied locally."),
        ]


def _fields(op) -> set[str]:
    desc = (op.get("body") or {}).get("desc") or ""
    tail = desc.split("):", 1)[1] if "):" in desc else ""
    return {m.group(1) for m in re.finditer(r"(\w+)\*? \(", tail)}


def _bad_keys(o, pattern) -> bool:
    if isinstance(o, dict):
        return any(pattern.search(str(k).lower()) or _bad_keys(v, pattern) for k, v in o.items())
    if isinstance(o, list):
        return any(_bad_keys(v, pattern) for v in o)
    return False


async def guard(op, kw, client):
    """Refuse, before any request, a body that names withheld or undocumented fields and a bad limit/offset."""
    from . import generated as g

    def deny(msg):
        return g.error_envelope("invalid_argument", msg)

    limit, offset = kw.get("limit"), kw.get("offset")
    if limit is not None and not 1 <= int(limit) <= PAGE_MAX:
        return deny(f"limit must be between 1 and {PAGE_MAX}")
    if offset is not None and int(offset) < 0:
        return deny("offset must be 0 or more")
    body = kw.get("body")
    if op.get("body") and body is not None:
        if not isinstance(body, dict):
            return deny("body must be a JSON object")
        unknown = sorted(set(body) - _fields(op))
        if unknown:
            return deny(f"Unknown body field(s): {', '.join(map(str, unknown))}. Documented fields: {', '.join(sorted(_fields(op)))}")
        if _bad_keys(body, g.DROP_PATTERN):
            return deny("Body field names that match withheld data are not allowed")
    return None


def _emit(obj, g) -> str:
    return json.dumps(g.slim(obj), ensure_ascii=False, separators=(",", ":"))


def _has_cut(o) -> bool:
    if isinstance(o, dict):
        return "_truncated" in o or any(_has_cut(v) for v in o.values())
    return isinstance(o, list) and any(_has_cut(v) for v in o)


def shape(op, kw, data):
    """Page a list reply locally and say how to get the rest; any cut reply carries an instruction."""
    from . import generated as g

    paged = any(p.get("local") for p in op["params"])
    key = None
    if isinstance(data, list):
        rows = data
    elif isinstance(data, dict) and paged:
        lists = {k: v for k, v in data.items() if isinstance(v, list) and len(v) > 1}
        key = max(lists, key=lambda k: len(json.dumps(lists[k], default=str)), default=None)
        rows = lists.get(key) if key is not None else None
    else:
        rows = None
    if rows is not None and paged:
        skip = max(int(kw.get("offset") or 0), 0)
        n = min(max(int(kw.get("limit") or PAGE_MAX), 1), PAGE_MAX, max(len(rows) - skip, 0))
        left = rows[skip:]

        def build(m):
            page = left[:m]
            if key is None:
                return {"items": page, "count": len(page)}
            return {**data, key: page}

        m = n
        while len(_emit(build(m), g)) > g.MAX_CHARS and m > 1:
            m = max(m // 2, 1)
        out = build(m)
        if m < len(left) or skip:
            out = g.slim(out)
            more = len(left) - m
            if more > 0:
                out["next"] = f"{more} more items remain: call again with offset={skip + m} (same limit) to get the next page."
                out["truncated"] = True
            return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
    text = g.render(data)
    try:
        parsed = json.loads(text)
    except ValueError:
        return text
    note = None
    if isinstance(parsed, dict) and parsed.get("truncated") is True and "partial" in parsed:
        note = ("The reply was cut at 24000 characters. " +
                ("Use limit/offset to page the list." if paged else "Narrow the request; this tool cannot page."))
    elif _has_cut(parsed):
        note = "Some lists were cut at 50 items; this tool cannot page inside them. Narrow the request."
    if note is None:
        return text
    out = {**parsed, "next": note} if isinstance(parsed, dict) else {"items": parsed, "next": note, "truncated": True}
    return json.dumps(out, ensure_ascii=False, separators=(",", ":"))
