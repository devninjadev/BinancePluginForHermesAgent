from datetime import datetime
from decimal import Decimal
import importlib
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
plugin = importlib.import_module("binance-market-data")


class Context:
    def __init__(self):
        self.tools = {}
        self.commands = {}
        self.hooks = {}

    def register_tool(self, **tool):
        self.tools[tool["name"]] = tool["handler"]

    def register_command(self, name, handler, *, description):
        self.commands[name] = handler

    def register_hook(self, name, callback):
        self.hooks[name] = callback


def check_mode():
    with TemporaryDirectory() as home:
        ctx = Context()
        plugin.register(ctx, hermes_home=Path(home))
        toggle = ctx.commands["binance"]
        turn = ctx.hooks["pre_llm_call"]
        session = {"session_id": "smoke-test"}
        assert turn(**session) is None
        assert "별도 메시지" in toggle("BTCUSDT", **session)
        assert turn(**session) is None
        assert "모드를 켰습니다" in toggle("", **session)
        assert turn(**session)["context"].startswith("[Binance mode: ON for the current turn only]\n")
        assert "모드를 껐습니다" in toggle("", **session)
        assert turn(**session) is None
        print("PASS /binance chat mode · OFF → ON → OFF (temporary profile)")


def main():
    import json

    ctx = Context()
    plugin.register(ctx)
    checks = {
        "binance_spot_price": ({}, lambda d: d["symbol"] == "BTCUSDT" and Decimal(d["price"]) > 0),
        "binance_spot_ticker_24h": ({}, lambda d: d["symbol"] == "BTCUSDT" and d["openTime"] < d["closeTime"] and all(isinstance(d[k], str) for k in ("lastPrice", "priceChangePercent", "volume", "quoteVolume"))),
        "binance_spot_klines": ({"interval": "1h", "limit": 2}, lambda d: len(d) == 2 and d[0]["open_time_ms"] < d[1]["open_time_ms"] and all(type(c["is_closed"]) is bool and Decimal(c["close"]) > 0 for c in d)),
        "binance_spot_depth": ({"limit": 2}, lambda d: len(d["bids"]) == len(d["asks"]) == 2 and int(d["lastUpdateId"]) > 0),
        "binance_spot_trades": ({"limit": 2}, lambda d: len(d) == 2 and all(t["time"] > 0 and Decimal(t["qty"]) > 0 for t in d)),
        "binance_spot_exchange_info": ({}, lambda d: (d["symbol"], d["baseAsset"], d["quoteAsset"]) == ("BTCUSDT", "BTC", "USDT") and bool(d["filters"])),
    }
    assert ctx.tools.keys() == checks.keys()
    for name, (args, check) in checks.items():
        out = json.loads(ctx.tools[name]({"symbol": "BTCUSDT", **args}))
        assert "error" not in out, (name, out)
        assert out["source"].startswith("https://data-api.binance.vision/api/v3/") and out["market"] == "spot"
        assert datetime.fromisoformat(out["fetched_at_utc"]).utcoffset().total_seconds() == 0
        assert check(out["data"]), (name, out)
        print(f"PASS {name} · {out['fetched_at_utc']} · {out['source']}")

    check_mode()


if __name__ == "__main__":
    main()