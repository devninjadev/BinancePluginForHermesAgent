from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from http.client import HTTPException
import json
import math
import socket
import ssl
from threading import Lock
from time import monotonic, sleep
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .endpoints import ENDPOINTS, InvalidInput, InvalidResponse, normalize


MAX_BYTES = 512 * 1024
EXCHANGE_INFO_TTL = 120
EXCHANGE_INFO_CAPACITY = 128


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class Failure:
    kind: str
    message: str
    http_status: int | None = None
    binance_code: int | None = None
    retry_after_seconds: int | None = None

    def envelope(self):
        return {"error": {
            "kind": self.kind, "http_status": self.http_status, "binance_code": self.binance_code,
            "message": self.message, "retry_after_seconds": self.retry_after_seconds,
        }}


def _read_json(response):
    content = response.read(MAX_BYTES + 1)
    if len(content) > MAX_BYTES:
        raise InvalidResponse("Binance response exceeded the size limit.")
    try:
        return json.loads(content)
    except (ValueError, RecursionError) as exc:
        raise InvalidResponse("Binance did not return valid JSON.") from exc


def _retry_after(value, utc_now):
    if not value:
        return None
    value = value.strip()
    if len(value) <= 18 and value.isascii() and value.isdecimal():
        return int(value)
    try:
        when = parsedate_to_datetime(value)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, math.ceil((when - utc_now).total_seconds()))
    except (TypeError, ValueError, OverflowError):
        return None


def _weight(headers):
    return {key.lower(): int(value) for key, value in headers.items()
            if key.lower().startswith("x-mbx-used-weight-") and value.isascii() and value.isdecimal() and len(value) <= 18}


def _http_failure(status, headers, payload, now):
    code = payload.get("code") if isinstance(payload, dict) else None
    code = code if type(code) is int and -999999 <= code < 0 else None
    retry_after = _retry_after(headers.get("Retry-After"), now)
    if status == 429:
        kind, message = "rate_limited", "Binance rate limit reached. Wait before trying again."
    elif status == 418:
        kind, message = "ip_banned", "Binance temporarily banned this IP. Stop requests until the ban expires."
    elif status == 407:
        kind, message = "proxy", "The network proxy requires authentication."
    elif status == 401 or code in (-2014, -2015):
        kind, message = "authentication_required", "Unexpected authentication requirement on a public endpoint. No credentials were sent."
    elif status in (403, 451):
        kind, message = "access_restricted", "Binance or the network denied access. No fallback host was used."
    elif 300 <= status < 400:
        kind, message = "redirect", "Binance request returned a redirect, which was not followed."
    elif code == -1121:
        kind, message = "invalid_symbol", "Binance does not recognize this Spot symbol."
    elif 500 <= status < 600:
        kind, message = "upstream", "Binance returned a server error."
    elif code is not None:
        kind, message = "binance_error", "Binance rejected the market-data request."
    else:
        kind, message = "http_error", "The public endpoint returned an HTTP error without a Binance error code."
    return Failure(kind, message, status, code, retry_after)


def _network_failure(exc):
    reason = exc.reason if isinstance(exc, URLError) else exc
    if isinstance(reason, socket.gaierror):
        return Failure("dns", "Could not resolve the endpoint or proxy hostname.")
    if isinstance(reason, ssl.SSLError):
        return Failure("tls", "Could not establish or verify the HTTPS connection.")
    if isinstance(reason, TimeoutError):
        return Failure("timeout", "The Binance HTTPS request timed out.")
    if "tunnel connection failed" in str(reason).lower() or "proxy" in str(reason).lower():
        return Failure("proxy", "The network proxy could not connect to Binance.")
    return Failure("connection", "Could not complete the Binance HTTPS connection.")


class Client:
    def __init__(self, *, opener=None, timeout=5, clock=monotonic, pause=sleep, now=None):
        self._opener = opener if opener is not None else build_opener(NoRedirect())
        self._timeout = timeout
        self._clock = clock
        self._pause = pause
        self._now = now if now is not None else lambda: datetime.now(timezone.utc)
        self._lock = Lock()
        self._cooldown = None
        self._exchange_info = OrderedDict()

    def _read_exchange_info_cache(self, symbol):
        with self._lock:
            entry = self._exchange_info.get(symbol)
            if entry is None:
                return None
            expires, answer = entry
            if expires <= self._clock():
                del self._exchange_info[symbol]
                return None
            self._exchange_info.move_to_end(symbol)
            return {**deepcopy(answer), "cache_hit": True, "served_at_utc": _utc(self._now())}

    def _save_exchange_info(self, symbol, answer):
        with self._lock:
            self._exchange_info[symbol] = (self._clock() + EXCHANGE_INFO_TTL, deepcopy(answer))
            self._exchange_info.move_to_end(symbol)
            if len(self._exchange_info) > EXCHANGE_INFO_CAPACITY:
                self._exchange_info.popitem(last=False)

    def _blocked(self):
        with self._lock:
            if self._cooldown:
                until, failure = self._cooldown
                remaining = math.ceil(until - self._clock())
                if remaining > 0:
                    return Failure(failure.kind, failure.message, failure.http_status, failure.binance_code, remaining)
                self._cooldown = None
        return None

    def _remember_limit(self, failure):
        fallback = 3 * 24 * 60 * 60 if failure.kind == "ip_banned" else 60
        delay = failure.retry_after_seconds if failure.retry_after_seconds is not None else fallback
        with self._lock:
            until = self._clock() + delay
            if self._cooldown is None or until > self._cooldown[0]:
                self._cooldown = (until, failure)
        return Failure(failure.kind, failure.message, failure.http_status, failure.binance_code, delay)

    def _fetch(self, request):
        try:
            with self._opener.open(request, timeout=self._timeout) as response:
                status, headers = response.status, response.headers
                payload = _read_json(response)
        except HTTPError as exc:
            status, headers = exc.code, exc.headers
            with exc:
                try:
                    payload = _read_json(exc)
                except (InvalidResponse, OSError, HTTPException):
                    payload = None
            return _http_failure(status, headers, payload, self._now())
        except InvalidResponse as exc:
            return Failure("invalid_response", str(exc), 200)
        except (OSError, HTTPException) as exc:
            return _network_failure(exc)
        if status != 200 or (isinstance(payload, dict) and type(payload.get("code")) is int and payload["code"] < 0):
            return _http_failure(status, headers, payload, self._now())
        return payload, headers

    def call(self, market: str, operation: str, args: dict) -> dict:
        endpoint = ENDPOINTS.get((market, operation))
        if endpoint is None:
            return Failure("invalid_input", "Unsupported Binance market or operation.").envelope()
        try:
            query = endpoint.query(args)
        except InvalidInput as exc:
            return Failure("invalid_input", str(exc)).envelope()
        cacheable = (market, operation) == ("spot", "exchange_info")
        if cacheable and (cached := self._read_exchange_info_cache(query["symbol"])) is not None:
            return cached
        request = Request(endpoint.url(query), method="GET", headers={"Accept": "application/json", "User-Agent": "Hermes-Binance-Market-Data/0.2.0"})
        for attempt in range(2):
            if (blocked := self._blocked()) is not None:
                return blocked.envelope()
            result = self._fetch(request)
            if not isinstance(result, Failure):
                break
            if result.kind in ("rate_limited", "ip_banned"):
                return self._remember_limit(result).envelope()
            if attempt == 1 or result.kind not in ("connection", "timeout", "upstream") or result.retry_after_seconds is not None:
                return result.envelope()
            self._pause(0.25)
        payload, headers = result
        now = self._now()
        try:
            body = normalize(operation, payload, query, int(now.timestamp() * 1000))
        except InvalidResponse as exc:
            return Failure("invalid_response", str(exc), 200).envelope()
        answer = {
            "source": f"https://{endpoint.host}{endpoint.path}", "market": market, "operation": operation,
            "symbol": query["symbol"], "fetched_at_utc": _utc(now), **body,
        }
        if weights := _weight(headers):
            answer["rate_limit"] = {"used_weight": weights}
        if cacheable:
            self._save_exchange_info(query["symbol"], answer)
        return answer


def _utc(now):
    return now.isoformat(timespec="milliseconds").replace("+00:00", "Z")