"""Generated Cove tools: a changing JSON-RPC method is sent exactly once; read methods may be retried."""
import json

import httpx
import pytest

from covedataprotection_mcp.api_client import CoveClient, GeneratedClient


class _NoLogin(CoveClient):
    async def _login(self):
        return "visa-1"


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch):
    import asyncio

    async def fast(*a, **k):
        return None

    monkeypatch.setattr(asyncio, "sleep", fast)


@pytest.mark.asyncio
@pytest.mark.parametrize("name,expected", [("RemovePartner", 1), ("ModifyUserSettings", 1), ("EnumerateRegions", 4)])
async def test_retry_policy(monkeypatch, name, expected):
    calls = []

    async def send(client, request, **kw):
        calls.append(json.loads(request.content)["method"])
        return httpx.Response(503, json={"error": {"message": "down"}}, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", send)
    gc = GeneratedClient(_NoLogin("p", "u", "pw", "https://api.backup.management/jsonapi"))
    with pytest.raises(Exception):
        await gc.request("POST", f"/jsonrpc/{name}", json_body={})
    assert calls == [name] * expected


def test_every_body_lists_its_schema_fields():
    from covedataprotection_mcp.tools.generated_ops import OPS

    for op in OPS:
        if op["body"]:
            assert "Documented fields" in op["body"]["desc"] and "(" in op["body"]["desc"], op["name"]
