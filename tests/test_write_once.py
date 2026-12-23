"""A change is sent to the vendor once, and an unclear outcome is reported as such (T-862)."""

import json

import httpx
import pytest

from covedataprotection_mcp import api_client as api

WRITES = [
    "AddAccount", "ModifyAccount", "RemoveAccount", "SetAccountFeatures", "AddPartner", "ModifyPartner",
    "RemovePartner", "AddUser", "ModifyUser", "RemoveUser",
]
SENT = [httpx.ReadTimeout, httpx.WriteTimeout, httpx.ReadError, httpx.WriteError, httpx.RemoteProtocolError]
NOT_SENT = [httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout]


@pytest.fixture
def upstream(monkeypatch):
    async def no_sleep(_):
        return None

    monkeypatch.setattr(api.asyncio, "sleep", no_sleep)
    seen = []

    def client(outcome):
        def handler(request):
            if json.loads(request.content)["method"] == "Login":
                return httpx.Response(200, json={"visa": "v", "result": {}})
            seen.append(request)
            if isinstance(outcome, int):
                return httpx.Response(outcome, json={"message": "vendor says no"}, headers={"Retry-After": "1"})
            raise outcome("boom", request=request)

        http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        monkeypatch.setattr(api, "_get_http_client", lambda: http)
        return api.CoveClient("p", "u", "s", "https://cove.test/api")

    client.seen = seen
    return client


async def failure(client, write):
    with pytest.raises(api.CoveError) as caught:
        await client.call(write, {})
    return json.loads(caught.value.to_envelope())["error"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [302, 307, 500, 502, 503, 504, 408, *SENT])
async def test_unclear_write_is_sent_once_and_says_so(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already have been carried out" in error["message"] and "do not run it again" in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
@pytest.mark.parametrize("outcome", [400, 401, 403, 404, 409, 422, *NOT_SENT])
async def test_refused_or_never_sent_is_not_called_unclear(upstream, outcome, write):
    error = await failure(upstream(outcome), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is False
    assert "may already" not in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", [429, 503, httpx.ReadTimeout])
async def test_reads_are_still_retried(upstream, outcome):
    error = await failure(upstream(outcome), "EnumerateAccounts")
    assert len(upstream.seen) == api._MAX_RETRIES + 1
    assert error["retryable"] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("body", [b"", b"<html>proxy</html>", b'{"error": {"code": -32603, "message": "Internal error"}}'])
async def test_no_real_answer_to_a_write_is_unclear(monkeypatch, body):
    def handler(request):
        if json.loads(request.content)["method"] == "Login":
            return httpx.Response(200, json={"visa": "v"})
        return httpx.Response(200, content=body)

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(api, "_get_http_client", lambda: http)
    error = await failure(api.CoveClient("p", "u", "s", "https://cove.test/api"), "AddUser")
    assert "may already have been carried out" in error["message"] and error["retryable"] is False


@pytest.mark.asyncio
async def test_a_refusal_inside_http_200_is_not_unclear(monkeypatch):
    def handler(request):
        if json.loads(request.content)["method"] == "Login":
            return httpx.Response(200, json={"visa": "v"})
        return httpx.Response(200, json={"error": {"code": -32000, "message": "Access denied"}})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    monkeypatch.setattr(api, "_get_http_client", lambda: http)
    error = await failure(api.CoveClient("p", "u", "s", "https://cove.test/api"), "AddUser")
    assert "Access denied" in error["message"] and "may already" not in error["message"]


@pytest.mark.asyncio
@pytest.mark.parametrize("write", WRITES)
async def test_write_429_is_not_executed_and_retryable(upstream, write):
    error = await failure(upstream(429), write)
    assert len(upstream.seen) == 1
    assert error["retryable"] is True
    assert "Not executed" in error["message"] and "try again later" in error["message"]
    assert "may already" not in error["message"]
