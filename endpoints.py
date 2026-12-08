from dataclasses import dataclass
import re
from urllib.parse import urlencode


SPOT_HOST = "data-api.binance.vision"
INTERVALS = ("1s", "1m", "3m", "5m", "15m", "30m", "1h", "2h", "4h", "6h", "8h", "12h", "1d", "3d", "1w", "1M")
DECIMAL = re.compile(r"-?[0-9]+(?:\.[0-9]+)?", re.ASCII)
SAFE_INT = 2**53 - 1


class InvalidInput(ValueError):
    pass


class InvalidResponse(ValueError):
    pass


def _asset_name(value, minimum=1):
    return isinstance(value, str) and minimum <= len(value) <= 32 and value.isalnum() and not re.search(r"[a-z]", value)


@dataclass(frozen=True)
class Endpoint:
    market: str
    operation: str
    host: str
    path: str
    description: str
    row_limit: int | None = None
    row_default: int | None = None

    @property
    def name(self):
        return f"binance_{self.market}_{self.operation}"

    def schema(self):
        properties = {
            "symbol": {"type": "string", "minLength": 2, "maxLength": 32, "description": "One exact Binance Spot symbol using uppercase ASCII or non-ASCII letters and digits, for example BTCUSDT."},
        }
        required = ["symbol"]
        if self.row_limit is not None:
            properties["limit"] = {"type": "integer", "minimum": 1, "maximum": self.row_limit, "default": self.row_default}
        if self.operation == "klines":
            required.append("interval")
            properties["interval"] = {"type": "string", "enum": list(INTERVALS), "description": "Case-sensitive: 1m is a minute, 1M is a month."}
            for field in ("start_time_ms", "end_time_ms"):
                properties[field] = {"type": "integer", "minimum": 0, "maximum": SAFE_INT, "description": "Unix timestamp in UTC milliseconds."}
        return {
            "name": self.name,
            "description": self.description,
            "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False},
        }

    def query(self, args: dict) -> dict:
        if not isinstance(args, dict):
            raise InvalidInput("Arguments must be an object.")
        schema = self.schema()["parameters"]
        properties = schema["properties"]
        if args.keys() - properties.keys():
            raise InvalidInput("Unsupported input field.")
        if set(schema["required"]) - args.keys():
            raise InvalidInput("Required input is missing.")
        query = {}
        for field, rule in properties.items():
            if field not in args and "default" not in rule:
                continue
            value = args.get(field, rule.get("default"))
            if rule["type"] == "integer" and (type(value) is not int or not rule["minimum"] <= value <= rule["maximum"]):
                raise InvalidInput(f"{field} must be an integer from {rule['minimum']} to {rule['maximum']}.")
            if field == "symbol" and not _asset_name(value, minimum=2):
                raise InvalidInput("symbol must be one exact Binance Spot symbol using letters and digits.")
            if field == "interval" and value not in INTERVALS:
                raise InvalidInput("interval is not a supported case-sensitive Binance Spot interval.")
            query[{"start_time_ms": "startTime", "end_time_ms": "endTime"}.get(field, field)] = value
        if "startTime" in query and "endTime" in query and query["startTime"] > query["endTime"]:
            raise InvalidInput("start_time_ms must not be after end_time_ms.")
        return query

    def url(self, query: dict) -> str:
        return f"https://{self.host}{self.path}?{urlencode(query)}"


def _spot(operation, action, description, row_limit=None, row_default=None):
    return Endpoint("spot", operation, SPOT_HOST, f"/api/v3/{action}", f"Binance public Spot REST API. {description}", row_limit, row_default)


ENDPOINTS = {
    (ep.market, ep.operation): ep for ep in (
        _spot("price", "ticker/price", "Get the latest traded price for one exact symbol. Price is in the quote asset; this endpoint has no exchange timestamp."),
        _spot("ticker_24h", "ticker/24hr", "Get the latest price, percentage change, base and quote volume, and time bounds of the rolling 24-hour window."),
        _spot("klines", "klines", "Get ascending UTC OHLCV candles. Latest bars can include an open candle; check is_closed. A dated page can return next_start_time_ms.", 100, 100),
        _spot("depth", "depth", "Get an order-book snapshot with lastUpdateId and up to limit quotes per side. Rows are [quote price, base quantity].", 50, 20),
        _spot("trades", "trades", "Get recent trades with ID, epoch-ms execution time, quote price, and base quantity. No historical cursor parameter.", 50, 20),
        _spot("exchange_info", "exchangeInfo", "Get one symbol's trading status, asset precisions, and exchange filters."),
    )
}


def _expect(test):
    if not test:
        raise InvalidResponse("Unexpected Binance Spot response shape or field.")


def _amount(value):
    _expect(isinstance(value, str) and DECIMAL.fullmatch(value))
    return value


def _integer(value, maximum=SAFE_INT):
    _expect(type(value) is int and 0 <= value <= maximum)
    return value


def _id(value):
    _integer(value, 2**64 - 1)
    return str(value) if value > SAFE_INT else value


def _rows(value, limit):
    _expect(isinstance(value, list) and len(value) <= limit)
    return value


def _klines(payload, query, fetched_ms):
    data = []
    previous = -1
    for row in _rows(payload, query["limit"]):
        _expect(isinstance(row, list) and len(row) == 12)
        start, end = _integer(row[0]), _integer(row[6])
        _expect(previous < start <= end)
        _expect(query.get("startTime", 0) <= start <= query.get("endTime", SAFE_INT))
        previous = start
        data.append({
            "open_time_ms": start, "close_time_ms": end, "is_closed": end < fetched_ms,
            "open": _amount(row[1]), "high": _amount(row[2]), "low": _amount(row[3]), "close": _amount(row[4]),
            "base_volume": _amount(row[5]), "quote_volume": _amount(row[7]), "trade_count": _integer(row[8]),
            "taker_buy_base_volume": _amount(row[9]), "taker_buy_quote_volume": _amount(row[10]),
        })
    out = {"data": data, "interval": query["interval"]}
    if data and "startTime" in query and len(data) == query["limit"]:
        next_start = data[-1]["close_time_ms"] + 1
        if next_start <= min(fetched_ms, query.get("endTime", SAFE_INT)):
            out["next_start_time_ms"] = next_start
    return out


def normalize(operation, payload, query, fetched_ms):
    symbol = query["symbol"]
    if operation == "klines":
        return _klines(payload, query, fetched_ms)
    if operation == "trades":
        data = []
        for row in _rows(payload, query["limit"]):
            _expect(isinstance(row, dict) and type(row.get("isBuyerMaker")) is bool)
            data.append({
                "id": _id(row.get("id")), "time": _integer(row.get("time")),
                "price": _amount(row.get("price")), "qty": _amount(row.get("qty")),
                "quoteQty": _amount(row.get("quoteQty")), "isBuyerMaker": row["isBuyerMaker"],
            })
        data.sort(key=lambda trade: (trade["time"], int(trade["id"])))
        out = {"data": data}
        if data:
            out.update(exchange_time_ms=data[-1]["time"], first_trade_id=data[0]["id"], last_trade_id=data[-1]["id"])
        return out

    _expect(isinstance(payload, dict))
    if operation in ("price", "ticker_24h"):
        _expect(payload.get("symbol") == symbol)
    if operation == "price":
        return {"data": {"symbol": symbol, "price": _amount(payload.get("price"))}}
    if operation == "ticker_24h":
        data = {"symbol": symbol, **{
            field: _amount(payload.get(field)) for field in (
                "priceChange", "priceChangePercent", "weightedAvgPrice", "lastPrice", "openPrice", "highPrice", "lowPrice", "volume", "quoteVolume",
            )
        }}
        start, end = _integer(payload.get("openTime")), _integer(payload.get("closeTime"))
        _expect(start <= end)
        data.update(openTime=start, closeTime=end, count=_integer(payload.get("count")))
        return {"data": data, "exchange_time_ms": end}
    if operation == "depth":
        data = {"lastUpdateId": _id(payload.get("lastUpdateId"))}
        for side in ("bids", "asks"):
            data[side] = []
            for row in _rows(payload.get(side), query["limit"]):
                _expect(isinstance(row, list) and len(row) == 2)
                data[side].append([_amount(row[0]), _amount(row[1])])
        return {"data": data}
    if operation == "exchange_info":
        pairs = _rows(payload.get("symbols"), 1)
        _expect(len(pairs) == 1)
        pair = pairs[0]
        _expect(isinstance(pair, dict) and pair.get("symbol") == symbol)
        status = pair.get("status")
        _expect(isinstance(status, str) and re.fullmatch(r"[A-Z_]{1,32}", status))
        data = {"symbol": symbol, "status": status}
        for field in ("baseAsset", "quoteAsset"):
            value = pair.get(field)
            _expect(_asset_name(value))
            data[field] = value
        for field in ("baseAssetPrecision", "quoteAssetPrecision"):
            data[field] = _integer(pair.get(field))
        filters = _rows(pair.get("filters"), 50)
        for entry in filters:
            _expect(isinstance(entry, dict) and isinstance(entry.get("filterType"), str))
            for key, value in entry.items():
                _expect(re.fullmatch(r"[A-Za-z0-9_]{1,64}", key))
                if key == "filterType":
                    _expect(re.fullmatch(r"[A-Z0-9_]{1,64}", value))
                elif isinstance(value, str):
                    _amount(value)
                else:
                    _expect(type(value) is bool or type(value) is int)
        data["filters"] = filters
        return {"data": data, "exchange_time_ms": _integer(payload.get("serverTime"))}
    raise InvalidResponse("No decoder for this Binance market operation.")