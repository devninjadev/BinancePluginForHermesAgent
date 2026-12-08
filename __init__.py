import json

from .client import Client
from .endpoints import ENDPOINTS
from .mode import pre_llm_call, show_help


def _handler(client, market, operation):
    def handle(args, **kwargs):
        return json.dumps(client.call(market, operation, args), ensure_ascii=False, separators=(",", ":"))
    return handle


def register(ctx):
    client = Client()
    for (market, operation), endpoint in ENDPOINTS.items():
        ctx.register_tool(
            name=endpoint.name, toolset="binance_market_data", schema=endpoint.schema(),
            handler=_handler(client, market, operation), description=endpoint.description,
        )
    ctx.register_command("binance", show_help, description="Show how to use @binance in a message")
    ctx.register_hook("pre_llm_call", pre_llm_call)