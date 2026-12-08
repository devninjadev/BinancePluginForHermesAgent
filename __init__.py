import json

from .client import Client
from .endpoints import ENDPOINTS
from .mode import SessionMode


def _handler(client, market, operation):
    def handle(args, **kwargs):
        return json.dumps(client.call(market, operation, args), ensure_ascii=False, separators=(",", ":"))
    return handle


def register(ctx, *, hermes_home=None):
    client = Client()
    for (market, operation), endpoint in ENDPOINTS.items():
        ctx.register_tool(
            name=endpoint.name, toolset="binance_market_data", schema=endpoint.schema(),
            handler=_handler(client, market, operation), description=endpoint.description,
        )
    mode = SessionMode(hermes_home)
    ctx.register_command("binance", mode.command, description="Toggle Binance Spot mode for this chat")
    ctx.register_hook("pre_llm_call", mode.pre_llm_call)