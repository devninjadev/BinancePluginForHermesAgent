from datetime import datetime, timezone
from email.message import Message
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


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT.parent))
plugin = importlib.import_module(ROOT.name)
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
        with patch.dict("os.environ", {"HERMES_HOME": str(home)}):
            plugin.register(ctx)
        return ctx

    def test_inline_binance_applies_only_to_the_tagged_message(self):
        turn = self.registered(self.home).hooks["pre_llm_call"]
        tagged = "BTCUSDT 현물은 @binance 에서 현재가랑 24시간 등락률을 확인해 줘."
        enabled = turn(session_id="chat", user_message=tagged)
        self.assertIsNotNone(enabled, "inline @binance did not activate this message")
        self.assertIn("binance_spot_*", enabled["context"])
        self.assertIsNone(turn(session_id="chat", user_message="다음 질문", conversation_history=[
            {"role": "user", "content": tagged},
        ]))
        self.assertIsNone(turn(session_id="other-chat", user_message="다른 채팅"))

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
        self.assertIn("@binance", description)
        self.assertEqual(args_hint, "")
        self.assertEqual(set(ctx.hooks), {"pre_llm_call"})

    def test_slash_help_explains_inline_use_and_does_not_arm_the_chat(self):
        ctx = self.registered(self.home)
        command = ctx.commands["binance"][0]
        for args in ("", "BTCUSDT 시세", "help"):
            with self.subTest(args=args):
                self.assertIn("@binance", command(args, session_id="chat"))
                self.assertIsNone(ctx.hooks["pre_llm_call"](session_id="chat", user_message="다음 질문"))
        self.assertFalse(self.home.exists())

    def test_only_an_explicit_tag_in_the_current_prompt_activates(self):
        turn = self.registered(self.home).hooks["pre_llm_call"]
        for message in (None, "바이낸스", "me@binance.com", "https://example.com/@binance",
                        "@binance.com", "@binance-lab", "`copy @binance now`",
                        "```\nuse @binance\n```", "\\@binance 시세", "@binance:other",
                        [{"type": "image_url", "image_url": {"url": "https://example.org/ @binance"}}]):
            with self.subTest(message=message):
                self.assertIsNone(turn(user_message=message))
        for message in ("@binance BTCUSDT 시세", "시세는 @BINANCE, 한 줄로", "시세 출처: @binance.",
                        [{"type": "text", "text": "첨부와 함께 @binance 로 확인"},
                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}}]):
            with self.subTest(message=message):
                result = turn(user_message=message)
                self.assertIsNotNone(result)
                self.assertIn("binance_spot_*", result["context"])
        self.assertFalse(self.home.exists())


    def test_markdown_code_does_not_select_binance(self):
        turn = self.registered(self.home).hooks["pre_llm_call"]
        for message in (
            "~~~python\nshow @binance as text\n~~~",
            "```\nshow @binance as text\n```",
            "```\nshow @binance as text\n`` ~~~\n@binance still inside the fence",
            "``nested ` example @binance text``",
            "`multiline\n @binance example`",
        ):
            with self.subTest(message=message):
                self.assertIsNone(turn(user_message=message))

    def test_plain_text_tag_survives_unmatched_ticks_and_closed_fences(self):
        turn = self.registered(self.home).hooks["pre_llm_call"]
        for message in (
            "A literal backtick ` here. @binance BTCUSDT 시세",
            "`text in one paragraph\n\n@binance BTCUSDT 시세 `",
            "```text\nexample\n````\n@binance BTCUSDT 시세",
            "  ~~~text\nexample\n  ~~~~\n@binance BTCUSDT 시세",
            "`example` then @binance BTCUSDT 시세",
        ):
            with self.subTest(message=message):
                self.assertIsNotNone(turn(user_message=message))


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