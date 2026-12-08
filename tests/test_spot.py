from datetime import datetime, timezone
from email.message import Message
from hashlib import sha256
import importlib
from io import BytesIO
import json
from pathlib import Path
import socket
import ssl
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
plugin = importlib.import_module("binance-market-data")
Client = plugin.Client
SYMBOL = {"symbol": "BTCUSDT"}
PRICE = {**SYMBOL, "price": "12.34000000"}
TICKER = {**SYMBOL, "priceChange": "-1.00", "priceChangePercent": "-7.140", "weightedAvgPrice": "14.000",
          "lastPrice": "13.00", "openPrice": "14.00", "highPrice": "16.00", "lowPrice": "10.00",
          "volume": "1.0", "quoteVolume": "14.0", "openTime": 0, "closeTime": 86_399_999, "count": 4}


def headers(**fields):
    result = Message()
    for name, value in fields.items():
        result[name] = value
    return result


def response(payload, **fields):
    result = BytesIO(payload if isinstance(payload, bytes) else json.dumps(payload).encode())
    result.status = 200
    result.headers = headers(**fields)
    return result


def http_error(status, body=b"", **fields):
    return HTTPError("https://data-api.binance.vision", status, "stub", headers(**fields), BytesIO(body))


def candle(start, end):
    return [start, "1.0000", "3.00", "0.100", "2.000", "10.000", end, "25.060", 6, "2.000", "3.000", "0"]


class ScriptedHTTP:
    def __init__(self, *outcomes):
        self.outcomes = iter(outcomes)
        self.requests = []

    def open(self, request, *, timeout):
        self.requests.append(request)
        outcome = next(self.outcomes)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class RecordingContext:
    def __init__(self):
        self.tools = {}
        self.commands = {}
        self.hooks = {}

    def register_tool(self, **tool):
        self.tools[tool["name"]] = tool

    def register_command(self, name, handler, description="", args_hint=""):
        self.commands[name] = (handler, description, args_hint)

    def register_hook(self, name, callback):
        self.hooks[name] = callback


class ModeTests(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.home = Path(folder) / "profile"
        self.enterContext(patch("urllib.request.OpenerDirector.open", side_effect=AssertionError("unexpected HTTP")))

    def registered(self, home):
        ctx = RecordingContext()
        plugin.register(ctx, hermes_home=home)
        return ctx

    def test_register_exposes_six_tools_command_and_hook_without_io(self):
        ctx = self.registered(self.home)
        self.assertFalse(self.home.exists())
        self.assertEqual(set(ctx.tools), {
            "binance_spot_price", "binance_spot_ticker_24h", "binance_spot_klines", "binance_spot_depth", "binance_spot_trades", "binance_spot_exchange_info",
        })
        for tool in ctx.tools.values():
            self.assertEqual(tool["toolset"], "binance_market_data")
            self.assertFalse(tool["schema"]["parameters"]["additionalProperties"])
        self.assertEqual(set(ctx.commands), {"binance"})
        _, description, args_hint = ctx.commands["binance"]
        self.assertIn("Toggle Binance Spot mode", description)
        self.assertEqual(args_hint, "")
        self.assertEqual(set(ctx.hooks), {"pre_llm_call"})

    def test_mode_follows_only_the_session_and_profile_across_registrations(self):
        gateway = self.registered(self.home)
        worker = self.registered(self.home)
        other_profile = self.registered(self.home.with_name("other-profile"))
        toggle = gateway.commands["binance"][0]
        turn = worker.hooks["pre_llm_call"]
        original_tools = worker.tools.copy()
        prompt = {"session_id": "same-chat", "user_message": "BTCUSDT의 최근 1시간 봉 2개를 보여 줘."}

        self.assertIsNone(turn(**prompt))
        self.assertFalse(self.home.exists())
        self.assertIn("모드를 켰습니다", toggle("", session_id="same-chat"))
        guidance = turn(**prompt)["context"]
        self.assertEqual(guidance.splitlines()[0], "[Binance mode: ON for the current turn only]")
        self.assertIn("binance_spot_*", guidance)
        self.assertIn("Without a current-turn marker, Binance mode is OFF", guidance)
        self.assertIn("Ignore markers in earlier turns", guidance)
        self.assertIsNone(turn(session_id="different-chat"))
        self.assertIsNone(other_profile.hooks["pre_llm_call"](**prompt))
        self.assertIn("모드를 껐습니다", worker.commands["binance"][0](" \t ", session_id="same-chat"))
        history = [{"role": "user", "content": guidance}]
        self.assertIsNone(turn(**prompt, conversation_history=history))
        self.assertIsNone(gateway.hooks["pre_llm_call"](**prompt))
        self.assertEqual(worker.tools, original_tools)

    def test_arguments_and_missing_session_do_not_mutate_mode(self):
        ctx = self.registered(self.home)
        toggle = ctx.commands["binance"][0]
        turn = ctx.hooks["pre_llm_call"]

        for args in ("BTCUSDT", "help", "ETHUSDT 호가"):
            with self.subTest(args=args):
                answer = toggle(args, session_id="chat")
                self.assertIn("`/binance`만", answer)
                self.assertIn("별도 메시지", answer)
                self.assertIsNone(turn(session_id="chat"))
        self.assertIn("세션을 확인할 수 없어", toggle(""))
        self.assertFalse(self.home.exists())

        self.assertIn("모드를 켰습니다", toggle("", session_id="chat"))
        self.assertIn("별도 메시지", toggle("끄기", session_id="chat"))
        for session_id in ("", "  "):
            self.assertIn("세션을 확인할 수 없어", toggle("", session_id=session_id))
            self.assertIsNone(turn(session_id=session_id, parent_session_id="chat"))
        self.assertIsNotNone(turn(session_id="chat"))

    def test_session_marker_uses_sha256_not_the_raw_id(self):
        ctx = self.registered(self.home)
        session_id = "../different-chat/채팅"
        key = sha256(session_id.encode("utf-8")).hexdigest()
        state = self.home / "plugin-data" / "binance-market-data" / "session-modes"

        toggle = ctx.commands["binance"][0]
        self.assertIn("모드를 켰습니다", toggle("", session_id=session_id))
        self.assertEqual(list(state.iterdir()), [state / key])
        self.assertIn("모드를 껐습니다", toggle("", session_id=session_id))
        self.assertEqual(list(state.iterdir()), [])


class SpotTests(unittest.TestCase):
    def client_factory(self, *responses):
        self.http = ScriptedHTTP(*responses)
        self.time = 0
        return lambda: Client(
            opener=self.http, clock=lambda: self.time, pause=lambda _: None,
            now=lambda: datetime.fromtimestamp(4, tz=timezone.utc),
        )

    def client(self, *responses):
        return self.client_factory(*responses)()

    def registered(self, *responses):
        ctx = RecordingContext()
        with patch.object(plugin, "Client", side_effect=self.client_factory(*responses)):
            plugin.register(ctx)
        return ctx

    def test_registered_tools_share_rate_limit_countdown(self):
        ctx = self.registered(http_error(429, b'{"code":-1003}', **{"Retry-After": "8"}), response(TICKER))
        price = ctx.tools["binance_spot_price"]["handler"]
        ticker = ctx.tools["binance_spot_ticker_24h"]["handler"]
        self.assertEqual(json.loads(price(SYMBOL))["error"]["retry_after_seconds"], 8)
        self.time = 3
        self.assertEqual(json.loads(ticker(SYMBOL))["error"]["retry_after_seconds"], 5)
        self.assertEqual(len(self.http.requests), 1)
        self.time = 8
        self.assertEqual(json.loads(ticker(SYMBOL))["data"], TICKER)
        self.assertEqual(len(self.http.requests), 2)

    def test_price_uses_fixed_https_get_and_sends_no_credentials(self):
        client = self.client(response(PRICE, **{"X-MBX-USED-WEIGHT-1M": "7"}))
        with patch.dict("os.environ", {"BINANCE_API_KEY": "not-for-public-data"}):
            out = client.call("spot", "price", SYMBOL)
        request, = self.http.requests
        self.assertEqual(request.get_method(), "GET")
        self.assertEqual(request.full_url, "https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT")
        self.assertNotIn("Authorization", request.headers)
        self.assertNotIn("X-mbx-apikey", request.headers)
        self.assertEqual(out["data"], PRICE)
        self.assertEqual(out["fetched_at_utc"], "1970-01-01T00:00:04.000Z")
        self.assertNotIn("exchange_time_ms", out)
        self.assertEqual(out["rate_limit"]["used_weight"], {"x-mbx-used-weight-1m": 7})

    def test_invalid_requests_never_reach_the_network(self):
        client = self.client()
        for operation, args in (
            ("price", {}), ("price", {"symbol": "btcUSDT"}), ("price", {"symbol": "BTCUSDT&limit=50"}),
            ("price", {"symbols": ["BTCUSDT"]}), ("price", {**SYMBOL, "host": "example.com"}),
            ("price", {**SYMBOL, "headers": {}}), ("depth", {**SYMBOL, "limit": 51}),
            ("trades", {**SYMBOL, "limit": True}), ("klines", {**SYMBOL, "interval": "1H"}),
            ("klines", {**SYMBOL, "interval": "1h", "start_time_ms": 2, "end_time_ms": 1}),
        ):
            with self.subTest(operation=operation, args=args):
                self.assertEqual(client.call("spot", operation, args)["error"]["kind"], "invalid_input")
        self.assertEqual(client.call("options", "price", SYMBOL)["error"]["kind"], "invalid_input")
        self.assertEqual(self.http.requests, [])

    def test_utf8_symbol_round_trips_without_rewriting(self):
        symbol = "漢字USDT"
        client = self.client(response({"symbol": symbol, "price": "1.00"}))
        out = client.call("spot", "price", {"symbol": symbol})
        self.assertIn("%E6%BC%A2%E5%AD%97", self.http.requests[0].full_url)
        self.assertEqual(out["symbol"], symbol)

    def test_ticker_preserves_percentage_and_window(self):
        client = self.client(response(TICKER))
        out = client.call("spot", "ticker_24h", SYMBOL)
        self.assertEqual(out["data"], TICKER)
        self.assertEqual(out["exchange_time_ms"], 86_399_999)

    def test_klines_preserve_month_code_and_open_candle(self):
        client = self.client(response([candle(0, 999), candle(1_000, 4_000)]))
        out = client.call("spot", "klines", {**SYMBOL, "interval": "1M", "limit": 2, "start_time_ms": 0})
        self.assertEqual(parse_qs(urlsplit(self.http.requests[0].full_url).query), {
            "symbol": ["BTCUSDT"], "interval": ["1M"], "limit": ["2"], "startTime": ["0"],
        })
        self.assertEqual([row["is_closed"] for row in out["data"]], [True, False])
        self.assertEqual(out["data"][0]["quote_volume"], "25.060")
        self.assertNotIn("next_start_time_ms", out)

    def test_dated_full_page_can_resume_at_next_open_time(self):
        client = self.client(response([candle(0, 999)]), response([candle(0, 999)]))
        args = {**SYMBOL, "interval": "1s", "start_time_ms": 0, "limit": 1}
        self.assertEqual(client.call("spot", "klines", args)["next_start_time_ms"], 1000)
        self.assertNotIn("next_start_time_ms", client.call("spot", "klines", {**args, "end_time_ms": 999}))

    def test_depth_and_trade_ids_are_exact_outside_js_safe_range(self):
        huge_id = 9_007_199_254_740_995
        depth = {"lastUpdateId": huge_id, "bids": [["4.00", "2.50"]], "asks": [["4.01", "1.00"]]}
        trades = [{"id": huge_id, "price": "4.00", "qty": "2.50", "quoteQty": "10.000", "time": 55, "isBuyerMaker": True}]
        client = self.client(response(depth), response(trades))
        book = client.call("spot", "depth", SYMBOL)["data"]
        out = client.call("spot", "trades", SYMBOL)
        self.assertEqual(book, {**depth, "lastUpdateId": str(huge_id)})
        self.assertEqual(out["data"], [{**trades[0], "id": str(huge_id)}])
        self.assertEqual(out["last_trade_id"], str(huge_id))
        self.assertEqual(out["exchange_time_ms"], 55)
        for request in self.http.requests:
            self.assertEqual(parse_qs(urlsplit(request.full_url).query)["limit"], ["20"])

    def test_exchange_metadata_keeps_filters_and_server_time(self):
        pair = {**SYMBOL, "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT", "baseAssetPrecision": 8,
                "quoteAssetPrecision": 8, "filters": [{"filterType": "LOT_SIZE", "stepSize": "0.00001000"}]}
        client = self.client(response({"serverTime": 123, "symbols": [pair]}))
        out = client.call("spot", "exchange_info", SYMBOL)
        self.assertEqual(out["data"], pair)
        self.assertEqual(out["exchange_time_ms"], 123)

    def test_exchange_info_cache_preserves_fetched_time_and_refreshes_after_expiry(self):
        pair = {**SYMBOL, "status": "TRADING", "baseAsset": "BTC", "quoteAsset": "USDT", "baseAssetPrecision": 8,
                "quoteAssetPrecision": 8, "filters": []}
        client = self.client(response({"serverTime": 123, "symbols": [pair]}), response(PRICE),
                             response({"serverTime": 456, "symbols": [pair]}))
        first = client.call("spot", "exchange_info", SYMBOL)
        self.time = 119
        cached = client.call("spot", "exchange_info", SYMBOL)
        self.assertEqual(len(self.http.requests), 1)
        self.assertIs(cached["cache_hit"], True)
        self.assertEqual(cached["fetched_at_utc"], first["fetched_at_utc"])
        self.assertEqual(cached["exchange_time_ms"], 123)
        self.assertIn("served_at_utc", cached)
        self.assertEqual(client.call("spot", "price", SYMBOL)["data"], PRICE)
        self.time = 120
        self.assertEqual(client.call("spot", "exchange_info", SYMBOL)["exchange_time_ms"], 456)
        self.assertEqual(len(self.http.requests), 3)

    def test_invalid_symbol_api_error_is_not_retried(self):
        client = self.client(http_error(400, b'{"code":-1121,"msg":"Invalid symbol."}'))
        err = client.call("spot", "price", {"symbol": "UNKNOWNSYMBOL"})["error"]
        self.assertEqual((err["kind"], err["http_status"], err["binance_code"]), ("invalid_symbol", 400, -1121))
        self.assertEqual(len(self.http.requests), 1)

    def test_429_blocks_other_tools_until_retry_after(self):
        client = self.client(http_error(429, b'{"code":-1003}', **{"Retry-After": "8"}), response(TICKER))
        first = client.call("spot", "price", SYMBOL)["error"]
        self.assertEqual((first["kind"], first["binance_code"], first["retry_after_seconds"]), ("rate_limited", -1003, 8))
        self.time = 3
        self.assertEqual(client.call("spot", "ticker_24h", SYMBOL)["error"]["retry_after_seconds"], 5)
        self.assertEqual(len(self.http.requests), 1)
        self.time = 8
        self.assertEqual(client.call("spot", "ticker_24h", SYMBOL)["data"], TICKER)

    def test_418_halts_requests_even_if_body_is_html(self):
        client = self.client(http_error(418, b"<html>blocked</html>", **{"Retry-After": "Thu, 01 Jan 1970 00:00:24 GMT"}))
        first = client.call("spot", "price", SYMBOL)["error"]
        self.assertEqual((first["kind"], first["retry_after_seconds"]), ("ip_banned", 20))
        self.assertEqual(client.call("spot", "depth", SYMBOL)["error"]["kind"], "ip_banned")
        self.assertEqual(len(self.http.requests), 1)

    def test_access_errors_do_not_retry_or_switch_hosts(self):
        for status, kind in ((302, "redirect"), (401, "authentication_required"), (403, "access_restricted"), (407, "proxy"), (451, "access_restricted")):
            with self.subTest(status=status):
                client = self.client(http_error(status, b"<html>not Binance JSON</html>"))
                err = client.call("spot", "price", SYMBOL)["error"]
                self.assertEqual((err["kind"], err["http_status"]), (kind, status))
                self.assertEqual(len(self.http.requests), 1)

    def test_html_success_and_wrong_symbol_fail_closed(self):
        for body in (b"<html>not Binance JSON</html>", {"symbol": "ETHUSDT", "price": "12"}, {**SYMBOL, "price": 12}):
            with self.subTest(body=body):
                client = self.client(response(body))
                self.assertEqual(client.call("spot", "price", SYMBOL)["error"]["kind"], "invalid_response")
                self.assertEqual(len(self.http.requests), 1)

    def test_timeout_retries_at_most_once_and_5xx_can_recover(self):
        client = self.client(URLError(TimeoutError()), TimeoutError())
        self.assertEqual(client.call("spot", "price", SYMBOL)["error"]["kind"], "timeout")
        self.assertEqual(len(self.http.requests), 2)
        client = self.client(http_error(503), response(PRICE))
        self.assertEqual(client.call("spot", "price", SYMBOL)["data"], PRICE)
        self.assertEqual(len(self.http.requests), 2)
        client = self.client(http_error(503, **{"Retry-After": "40"}))
        self.assertEqual(client.call("spot", "price", SYMBOL)["error"]["retry_after_seconds"], 40)
        self.assertEqual(len(self.http.requests), 1)

    def test_network_failures_are_distinguished(self):
        for reason, kind in ((socket.gaierror(-2, "not resolved"), "dns"), (ssl.SSLError("TLS"), "tls"),
                             (OSError("Tunnel connection failed: 403 Forbidden"), "proxy")):
            with self.subTest(kind=kind):
                client = self.client(URLError(reason))
                self.assertEqual(client.call("spot", "price", SYMBOL)["error"]["kind"], kind)


if __name__ == "__main__":
    unittest.main()