"""Round-2 review fixes: withheld keys, demoted reads, body guard, local paging, old write 429."""
import json

import httpx
import pytest

from covedataprotection_mcp.api_client import CoveClient, CoveError
from covedataprotection_mcp.tools import generated as g
from covedataprotection_mcp.tools import generated_review as r
from covedataprotection_mcp.tools.generated_ops import OPS

BY = {o["name"]: o for o in OPS}

LEAKS = """partnerUrl publicUrl remoteAccessUrl apiKey encryptionKey privateKey certificate autoDeployCommandLine command commandLine
script scriptOutput output log logs trace stackTrace notes comment comments connectionLocator RemoteAccessEndpoint connectionString
requestBody Custom_1 fee billing invoice amount partner_url api_key command_line script_output stack_trace connection_string
request_body setupFee unitPrice hourlyRate cost password token email phone""".split()
KEEP = ["partnerId", "name", "fullName", "customerId", "description", "subscriptionState", "cost_centre", "costCentre", "currency",
        "exchangeRate", "tax_rate", "location", "locationId", "catalog", "features", "feedback", "state", "country"]


@pytest.mark.parametrize("key", LEAKS)
def test_leaks_dropped_any_shape(key):
    out = g.slim({"keep": 1, key: "x", "n": {"l": [{key: "y", "ok": 2}]}, "p": [{"name": key, "value": "v", "display": "d"}]})
    assert key not in out and key not in out["n"]["l"][0] and out["n"]["l"][0] == {"ok": 2}
    assert out["keep"] == 1 and "value" not in out["p"][0]


@pytest.mark.parametrize("key", KEEP)
def test_keep_list(key):
    assert g.slim({key: "v"}) == {key: "v"}


def test_demoted_reads():
    for n in r.DEMOTE:
        assert BY[n]["cls"] == "restricted_read"


def test_reads_page_params_and_no_body_leak():
    reads = [o for o in OPS if o["cls"] == "read"]
    assert reads and all({"limit", "offset"} <= {p["py"] for p in o["params"]} for o in reads)
    for o in reads:  # documented body fields themselves must not be withheld names
        assert not r._bad_keys({k: 1 for k in r._fields(o)}, g.DROP_PATTERN), o["name"]


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [{"partnerId": 1, "apiKey": "x"}, {"partnerId": 1, "extra": 1}, {"partnerId": {"cost": 1}}, [1]])
async def test_guard_rejects_body(body):
    d = await r.guard(BY["covedataprotection_get_partner_state"], {"body": body}, object())
    assert d and "invalid_argument" in d


@pytest.mark.asyncio
async def test_guard_accepts_and_limits():
    op = BY["covedataprotection_get_partner_state"]
    assert await r.guard(op, {"body": {"partnerId": 1}}, object()) is None
    for kw in ({"limit": 0}, {"limit": 51}, {"offset": -1}):
        assert await r.guard(op, kw | {"body": {"partnerId": 1}}, object())


def test_shape_paging_and_hints():
    op = BY["covedataprotection_enumerate_all_labels"]
    data = [{"id": i} for i in range(120)]
    t = json.loads(r.shape(op, {}, data))
    assert t["count"] == 50 and "offset=50" in t["next"]
    t = json.loads(r.shape(op, {"limit": 10, "offset": 110}, data))
    assert len(t["items"]) == 10 and "next" not in t
    t = json.loads(r.shape(op, {"limit": 20, "offset": 100}, data))
    assert len(t["items"]) == 20 and "next" not in t
    t = json.loads(r.shape(op, {"limit": 20, "offset": 90}, data))
    assert "offset=110" in t["next"]
    # dict wrapper
    t = json.loads(r.shape(op, {}, {"rows": data, "total": 120}))
    assert len(t["rows"]) == 50 and t["total"] == 120 and "offset=50" in t["next"]
    # small list unchanged
    assert json.loads(r.shape(op, {}, [{"a": 1}])) == [{"a": 1}]


def test_shape_char_cut_and_nested_hints():
    op = BY["covedataprotection_get_partner_state"] | {"params": []}
    wide = {"v": ["x" * 100 for _ in range(60)], "w": 1}
    t = json.loads(r.shape(op, {}, wide))
    assert "50 items" in t["next"]
    huge = {f"k{i}": "y" * 590 for i in range(80)}
    t = json.loads(r.shape(op, {}, huge))
    assert t["truncated"] is True and "cut at 24000" in t["next"]
    t = json.loads(r.shape(BY["covedataprotection_enumerate_all_labels"], {}, [{"z": "c" * 590} for _ in range(45)]))
    assert t["count"] < 45 and "offset=%d" % t["count"] in t["next"]


class _NoLogin(CoveClient):
    async def _login(self):
        return "visa"


@pytest.mark.asyncio
async def test_old_write_429_not_executed_retryable_sent_once(monkeypatch):
    calls = []

    async def send(client, request, **kw):
        calls.append(1)
        return httpx.Response(429, json={"error": {"message": "slow down"}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    c = _NoLogin("p", "u", "pw", "https://x.invalid/jsonapi")
    with pytest.raises(CoveError) as ei:
        await c.call("RemovePartner", {"partnerId": 1})
    env = json.loads(ei.value.to_envelope())["error"]
    assert calls == [1] and env["retryable"] is True and env["code"] == "rate_limited"
    assert "Not executed" in env["message"] and "try again later" in env["message"]


@pytest.mark.asyncio
async def test_old_write_5xx_still_not_retryable(monkeypatch):
    async def send(client, request, **kw):
        return httpx.Response(503, json={"error": {"message": "down"}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    c = _NoLogin("p", "u", "pw", "https://x.invalid/jsonapi")
    with pytest.raises(CoveError) as ei:
        await c.call("RemovePartner", {"partnerId": 1})
    assert json.loads(ei.value.to_envelope())["error"]["retryable"] is False
