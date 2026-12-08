import re


INLINE_CONTEXT = """[Binance Spot selected for this message]
The user selected Binance with @binance in the current message. Treat the tag as a data-source choice and answer the rest of the message. Use the appropriate binance_spot_* tool results for requested Binance Spot figures. If the pair or interval is materially ambiguous, ask. Report tool errors or missing data rather than substituting another source, unless the user requests one. These tools read public Spot data; they cannot retrieve private account data or place orders.
Apply this selection only to the current message. Ignore @binance tags and selection notices in earlier messages or summaries."""

TOKEN = re.compile(r"`+|(?<!\S)@binance(?=\s|$|[,.!?;:…。，、？！]+(?:\s|$))", re.IGNORECASE)


def _has_mention(text: str) -> bool:
    code_delimiter = ""
    for match in TOKEN.finditer(text):
        token = match.group()
        if token.startswith("`"):
            if not code_delimiter:
                code_delimiter = token
            elif token == code_delimiter:
                code_delimiter = ""
        elif not code_delimiter:
            return True
    return False


def pre_llm_call(*, user_message=None, **kwargs) -> dict[str, str] | None:
    if isinstance(user_message, str):
        text = user_message
    elif isinstance(user_message, list):
        text = "\n".join(part["text"] for part in user_message if isinstance(part, dict)
                         and part.get("type") == "text" and isinstance(part.get("text"), str))
    else:
        return None
    return {"context": INLINE_CONTEXT} if _has_mention(text) else None


def show_help(raw_args: str, **kwargs) -> str:
    return "질문에 `@binance`를 넣어 한 번에 보내세요. 예: `BTCUSDT 현물 시세를 @binance 에서 확인해 줘.` 이 메시지에만 적용됩니다."
