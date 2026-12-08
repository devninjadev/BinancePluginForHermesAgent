import re


INLINE_CONTEXT = """[Binance Spot selected for this message]
The user selected Binance with @binance in the current message. Treat the tag as a data-source choice and answer the rest of the message. Use the appropriate binance_spot_* tool results for requested Binance Spot figures. If the pair or interval is materially ambiguous, ask. Report tool errors or missing data rather than substituting another source, unless the user requests one. These tools read public Spot data; they cannot retrieve private account data or place orders.
Apply this selection only to the current message. Ignore @binance tags and selection notices in earlier messages or summaries."""

TOKEN = re.compile(r"`+|(?<!\S)@binance(?=\s|$|[,.!?;:…。，、？！]+(?:\s|$))", re.IGNORECASE)

FENCE = re.compile(r" {0,3}(`{3,}|~{3,})(.*)")


def _prose_has_mention(text: str) -> bool:
    tokens = [match.group() for match in TOKEN.finditer(text)]
    next_delimiter = {}
    closing_index = {}
    for index in range(len(tokens) - 1, -1, -1):
        token = tokens[index]
        if token[0] == "`":
            length = len(token)
            if length in next_delimiter:
                closing_index[index] = next_delimiter[length]
            next_delimiter[length] = index

    index = 0
    while index < len(tokens):
        if tokens[index][0] != "`":
            return True
        index = closing_index.get(index, index) + 1
    return False


def _has_mention(text: str) -> bool:
    fence = ""
    prose = []
    for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        match = FENCE.fullmatch(line)
        marker, suffix = match.groups() if match else ("", "")
        if fence:
            if marker.startswith(fence) and not suffix.strip(" \t"):
                fence = ""
            continue

        opens_fence = marker and (marker[0] == "~" or "`" not in suffix)
        if opens_fence or not line.strip(" \t"):
            if _prose_has_mention("\n".join(prose)):
                return True
            prose.clear()
            if opens_fence:
                fence = marker
        else:
            prose.append(line)
    return _prose_has_mention("\n".join(prose))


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
