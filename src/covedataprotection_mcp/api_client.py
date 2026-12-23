import asyncio
from typing import Any

import httpx

from ._json import error_envelope

_TIMEOUT = httpx.Timeout(connect=5.0, read=30.0, write=10.0, pool=5.0)
_RETRYABLE_STATUS = {429, 500, 502, 503, 504}
_MAX_RETRIES = 3
_MAX_BACKOFF_SECONDS = 20.0

# One shared connection pool for the process lifetime. No credentials are
# ever stored on it: partner/username/password are passed per-call and used
# only to perform a fresh Login for that call (see CoveClient.call below),
# so sharing this pool across tenants/requests is safe — it carries no
# tenant-identifying state (see server.py's contextvar-based credential
# isolation, which is what actually keeps tenants apart).
_http_client: httpx.AsyncClient | None = None


def _get_http_client() -> httpx.AsyncClient:
    global _http_client
    if _http_client is None:
        _http_client = httpx.AsyncClient(timeout=_TIMEOUT)
    return _http_client


# status_code -> (error code, retryable). status_code 0 means a network/
# connection-level failure (no response at all).
_STATUS_TO_CODE: dict[int, tuple[str, bool]] = {
    0: ("upstream_error", True),
    400: ("invalid_argument", False),
    401: ("unauthorized", False),
    403: ("unauthorized", False),
    404: ("not_found", False),
    422: ("invalid_argument", False),
    429: ("rate_limited", True),
}


def _classify(status_code: int) -> tuple[str, bool]:
    if status_code in _STATUS_TO_CODE:
        return _STATUS_TO_CODE[status_code]
    if status_code >= 500:
        return "upstream_error", True
    return "invalid_argument", False


# A write that failed this way never reached the vendor; any other failure without an answer may have.
_NOT_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


class CoveError(Exception):
    """``write`` marks a failed change: it is never reported as retryable."""

    def __init__(self, status_code: int, message: str, *, write: bool = False):
        self.status_code = status_code
        self.message = message
        self.write = write
        super().__init__(f"Cove Data Protection API error {status_code}: {message}")

    def to_envelope(self) -> str:
        code, retryable = _classify(self.status_code)
        return error_envelope(code, self.message, retryable and (not self.write or self.status_code == 429))


def _write_error(status_code: int, *, sent: bool = True, detail: str = "") -> CoveError:
    """The error for a change that got no clear answer. It is sent once and never again (T-862)."""
    if not sent:
        return CoveError(0, "Could not connect to Cove Data Protection. The request was not sent.", write=True)
    what = f"Cove Data Protection answered HTTP {status_code}" if status_code else "Cove Data Protection did not answer"
    if detail:
        what += f" ({detail[:300]})"
    return CoveError(
        status_code if status_code >= 500 else 0,  # never filed as a bad argument
        f"Result unknown: {what}. The change may already have been carried out. "
        "Check in Cove Data Protection first; do not run it again before that.",
        write=True,
    )


class CoveClient:
    """Async httpx client wrapping the Cove Data Protection (N-able Backup
    Manager) JSON-RPC Management Service API.

    Unlike a static API key, this API requires an explicit Login exchange
    (partner/username/password) that returns a short-lived "visa" session
    token (valid ~15 minutes). Rather than caching a visa across requests —
    which would mean persisting cross-request state derived from a tenant's
    credentials — this client logs in fresh on every call() and discards the
    visa afterward, trading one extra HTTP round trip per call for full
    statelessness. The visa is never written to any module-level or global
    store, so concurrent requests from different tenants never observe each
    other's session.

    Reuses the module-level shared connection pool (see _get_http_client)
    across every request made through this instance, rather than opening a
    new connection per request.
    """

    def __init__(self, partner: str, username: str, password: str, base_url: str):
        self._partner = partner
        self._username = username
        self._password = password
        self._base_url = base_url

    async def call(self, method: str, params: dict | None = None, *, retry: bool | None = None) -> Any:
        visa = await self._login()
        return await self._invoke(method, params, visa, retry=retry)

    async def _login(self) -> str:
        body = {
            "jsonrpc": "2.0",
            "id": "login",
            "method": "Login",
            "params": {
                "partner": self._partner,
                "username": self._username,
                "password": self._password,
            },
        }
        try:
            data = await self._post(body)
        except CoveError as e:
            # Cove rejects bad credentials with HTTP 200 + a JSON-RPC error (e.g. data 2100),
            # which _raise_for_error files under 400. On Login that is a credential problem,
            # so report it as unauthorized; network (0) / 5xx / 429 keep their own codes.
            if e.status_code in (400, 422):
                raise CoveError(401, e.message) from e
            raise
        visa = data.get("visa")
        if not visa:
            raise CoveError(401, "Login succeeded but no visa was returned")
        return visa

    async def _invoke(self, method: str, params: dict | None, visa: str, *, retry: bool | None = None) -> Any:
        body = {
            "jsonrpc": "2.0",
            "visa": visa,
            "id": "jsonrpc",
            "method": method,
            "params": params or {},
        }
        # Every call is a POST, so the method name decides: anything that is not a known read is a
        # change and is sent once. After a timeout or a 5xx Cove may already have done it.
        write = (not method.startswith(("Enumerate", "Get"))) if retry is None else not retry
        data = await self._post(body, write=write)
        if write and (not data or "raw_response" in data):
            raise CoveError(502, "Result unknown: Cove Data Protection gave an unreadable answer. The change may "
                            "already have been carried out. Check in Cove Data Protection first; do not run it "
                            "again before that.", write=True)
        return data.get("result")

    async def _post(self, body: dict, *, write: bool = False) -> dict:
        client = _get_http_client()
        retries = 0 if write else _MAX_RETRIES

        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                resp = await client.post(self._base_url, json=body)
            except httpx.RequestError as e:
                last_exc = e
                if attempt < retries:
                    await asyncio.sleep(min(2**attempt, _MAX_BACKOFF_SECONDS))
                    continue
                if write:
                    raise _write_error(0, sent=not isinstance(e, _NOT_SENT)) from e
                raise CoveError(0, f"{e or type(e).__name__} (url={self._base_url})") from e

            if resp.status_code in _RETRYABLE_STATUS and attempt < retries:
                delay = self._retry_delay(resp, attempt)
                await asyncio.sleep(delay)
                continue

            if write and 300 <= resp.status_code < 400:  # an unfollowed redirect is no confirmation
                raise _write_error(resp.status_code)
            data = self._parse_body(resp)
            try:
                self._raise_for_error(resp, data)
            except CoveError as e:
                err = data.get("error")
                internal = isinstance(err, dict) and err.get("code") == -32603  # JSON-RPC "Internal error"
                if write and (resp.status_code >= 500 or resp.status_code == 408 or internal):
                    raise _write_error(resp.status_code, detail=str(e.message)) from e
                if write and resp.status_code == 429:
                    raise CoveError(429, "Not executed: Cove Data Protection is rate limiting requests (HTTP 429). "
                                    "The change was not carried out; try again later.", write=True) from e
                e.write = write
                raise
            return data

        # Unreachable in practice (loop always returns or raises above), but
        # keeps type checkers happy and guards against future edits.
        if last_exc:
            raise CoveError(0, f"{last_exc}") from last_exc
        raise CoveError(0, "request failed with no response")

    def _retry_delay(self, resp: httpx.Response, attempt: int) -> float:
        retry_after = resp.headers.get("Retry-After")
        if retry_after:
            try:
                return min(float(retry_after), _MAX_BACKOFF_SECONDS)
            except ValueError:
                pass
        return min(2**attempt, _MAX_BACKOFF_SECONDS)

    def _parse_body(self, resp: httpx.Response) -> dict:
        if not resp.content:
            return {}
        try:
            parsed = resp.json()
            return parsed if isinstance(parsed, dict) else {"raw_response": parsed}
        except ValueError:
            return {"raw_response": resp.text}

    def _raise_for_error(self, resp: httpx.Response, data: dict) -> None:
        if "error" in data:
            err = data["error"]
            if isinstance(err, dict):
                msg = err.get("message") or err.get("code") or str(err)
            else:
                msg = str(err)
            raise CoveError(resp.status_code if resp.status_code >= 400 else 400, msg)
        if resp.status_code >= 400:
            raise CoveError(resp.status_code, data.get("raw_response") or resp.text)


# Get* methods the vendor schema marks as not constant: sent once like a change.
_NON_IDEMPOTENT_GETS = frozenset(("GetAutoDeployCommandLine", "GetEndCustomerEulaState", "GetEulaInfo", "GetPartnerEulaInfo", "GetUserPassport"))
_READ_PREFIXES = ("Get", "Enumerate", "Find", "Is", "Lookup", "Verify")


class GeneratedClient:
    """Adapter for spec-generated tools (tools/generated.py): the generated path is /jsonrpc/<Method>,
    the body is the JSON-RPC params object. Only read-type methods are retried (429/5xx/network);
    every other method is sent exactly once so a change can never run twice."""

    def __init__(self, client: CoveClient) -> None:
        self._client = client

    async def request(self, method: str, path: str, *, params=None, json_body=None, **_unused: Any) -> Any:
        if method != "POST" or not path.startswith("/jsonrpc/"):
            raise CoveError(400, "Invalid path")
        name = path[len("/jsonrpc/"):]
        if not name.isalnum():
            raise CoveError(400, "Invalid method name")
        return await self._client.call(name, json_body if isinstance(json_body, dict) else {}, retry=name.startswith(_READ_PREFIXES) and name not in _NON_IDEMPOTENT_GETS)
