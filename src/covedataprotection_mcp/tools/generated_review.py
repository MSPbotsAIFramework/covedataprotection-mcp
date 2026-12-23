"""Review decisions applied on top of the generated operation table (see generated_ops.py).

Reads that return pricing, templates or other content that cannot be shown to be free of withheld data are
restricted_read. Body keys of a read are checked against the documented fields and the withheld-key pattern, so the
free-form body cannot probe withheld columns. Lists are paged locally (limit/offset). Two reads return a credential
(an installer command line, a remote-access locator): they say so first and are the only place it is returned.
"""
import json
import re

DEMOTE = frozenset("covedataprotection_" + n for n in (
    "enumerate_products", "get_product_info", "get_product_info_with_extra_features", "find_product_by_name",
    "get_partner_price_currency", "enumerate_templates", "enumerate_ever_hosted_accounts",
))
PAGE_MAX = 50
# Not constant at the vendor (or sent once by the client): treated as changes, so an unclear outcome is never retryable.
CHANGING_GETS = frozenset("covedataprotection_" + n for n in (
    "get_eula_info", "get_partner_eula_info", "get_end_customer_eula_state", "get_auto_deploy_command_line",
    "generate_reinstallation_passphrase", "resolve_storage_node_executor",
))
SECRET_READS = {
    "covedataprotection_get_auto_deploy_command_line": "the installer command line, which carries the partner's deployment credentials",
    "covedataprotection_get_remote_client_connection_locator": "the remote-access connection locator of a backup device",
    "covedataprotection_generate_reinstallation_passphrase": "a newly generated reinstallation passphrase of a backup device",
    "covedataprotection_get_encryption_key_by_passphrase": "the encryption key of a backup device, looked up with its passphrase",
    "covedataprotection_get_auto_login_url": "a single sign-on login URL for a partner, which logs in whoever opens it",
    "covedataprotection_get_user_passport": "a signed passport with session and authentication tokens for the user",
}
SECRET_CAP = 200000  # a secret is never cut at the usual string limit; only an absurd reply is refused


def _local(py, desc):
    return {"py": py, "wire": py, "loc": "local", "req": False, "type": "integer", "item": None, "enum": None, "csv": False,
            "desc": desc, "local": True}


def apply(ops):
    for op in ops:
        if op["name"] in CHANGING_GETS and op["cls"] in ("read", "restricted_read"):
            op["cls"] = "high_risk" if op["name"] in SECRET_READS else "write"
        if op["name"] in DEMOTE and op["cls"] == "read":
            op["cls"] = "restricted_read"
        if op["name"] in SECRET_READS and not op["summary"].startswith("Returns a password / secret"):
            op["summary"] = f"Returns a password / secret in plain text: {SECRET_READS[op['name']]}. " + op["summary"]
        if op["name"] in SECRET_READS or op["cls"] not in ("read", "restricted_read") or any(p.get("local") for p in op["params"]):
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


def _nested(op, body):
    """Keys below the documented top-level fields (the top-level names are checked against the documented list)."""
    return [v for v in body.values() if isinstance(v, (dict, list))]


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
        if op["cls"] in ("read", "restricted_read") and _bad_keys(_nested(op, body), g.DROP_PATTERN):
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

    if op["name"] in SECRET_READS:  # the one place the value is returned as the vendor sent it: no key drop, no string cap
        text = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
        if len(text) > SECRET_CAP:
            return g.error_envelope("upstream_error", "The reply is too large to return.", True)
        return text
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
