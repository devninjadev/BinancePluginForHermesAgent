# Binance Market Data for Hermes

`binance-market-data`는 바이낸스 현물 공개 REST API를 읽는 Hermes 네이티브 Python 플러그인입니다. `data-api.binance.vision`의 고정 경로에 HTTPS GET만 보냅니다. 바이낸스 로그인, API 키, OAuth, 별도 Python 패키지가 필요하지 않습니다.

| 도구 | 입력 | 반환값 |
| --- | --- | --- |
| `binance_spot_price` | `symbol` | 최근 체결가 |
| `binance_spot_ticker_24h` | `symbol` | 최근가, 롤링 24시간 변동률, 집계 시각, 기준·상대 자산 거래량 |
| `binance_spot_klines` | `symbol`, `interval`, `limit=100`, 선택 `start_time_ms`, `end_time_ms` | UTC OHLCV와 `is_closed`, 다음 페이지가 있을 수 있으면 `next_start_time_ms` |
| `binance_spot_depth` | `symbol`, `limit=20` | 호가 업데이트 ID와 양쪽 호가. 각 행은 `[가격, 기준 자산 수량]` |
| `binance_spot_trades` | `symbol`, `limit=20` | 체결 ID, 체결 시각, 가격, 기준·상대 자산 수량 |
| `binance_spot_exchange_info` | `symbol` | 거래 상태, 기준·상대 자산, 거래소 필터 |

정확한 심볼 하나를 입력합니다. 캔들은 최대 100개, 호가는 각 방향 최대 50개, 최근 체결은 최대 50개를 반환합니다. `1m`은 1분, `1M`은 1개월입니다. 가격과 수량은 API가 준 문자열을 보존합니다. `BTCUSDT`에서 가격 단위는 USDT, 기준 자산 수량의 단위는 BTC입니다.

`fetched_at_utc`는 플러그인이 응답을 받은 시각입니다. 거래소가 제공한 기준 시각은 `exchange_time_ms`로 구분합니다. 거래소 정보만 프로세스 안에서 2분간 캐시하며, 캐시 응답에는 `cache_hit`과 `served_at_utc`를 표시합니다. 시세 호출에서는 플러그인 캐시를 쓰지 않습니다. 429와 418 응답은 `Retry-After`에 따라 같은 도구 세트의 새 요청을 중단합니다. 실패했을 때 다른 호스트나 시장의 데이터로 대체하지 않습니다.

첫 버전은 현물 조회만 지원합니다. 선물, 옵션, 시장 개요, 인기 코인, 카테고리, 토큰 AI 요약은 포함하지 않습니다.

## 메시지에서 Binance 선택

1. **Capabilities → Plugins**에서 Binance Market Data의 **Agent**를 켜세요. Desktop 입력창에서 `@` 자동완성으로 고르려면 **Desktop**도 켜세요.
2. 입력창에서 `@binance`를 직접 쓰거나, `@bin`을 입력해 목록에서 `@binance`를 고르세요. 문장 어디에나 넣을 수 있습니다. 태그는 공백으로 구분하세요.
3. 질문을 완성해서 한 번에 보내세요. 태그를 지우면 전송 전에 선택을 취소할 수 있습니다.

선택은 태그가 있는 메시지에만 적용됩니다. 다음 메시지에 태그가 없으면 바이낸스를 출처로 지정하지 않습니다. `/binance`는 사용법을 표시합니다.

예시 질문:

- `BTCUSDT 현물 최근가와 24시간 등락률을 @binance 에서 확인해 줘.`
- `@binance ETHUSDT의 최근 1시간 봉 2개를 보여 줘.`

## 플러그인 테스트

소스 디렉터리에서 모의 HTTP 테스트와 실제 공개 REST 호출을 각각 실행할 수 있습니다.

```sh
python3 -m unittest discover -s tests -v
node --experimental-vm-modules --test tests/desktop.test.mjs
python3 tests/live_smoke.py
hermes plugins doctor . --ci
```

공식 명세: [시장 데이터 전용 호스트](https://github.com/binance/binance-spot-api-docs/blob/master/faqs/market_data_only.md), [Spot REST API](https://github.com/binance/binance-spot-api-docs/blob/master/rest-api.md).
