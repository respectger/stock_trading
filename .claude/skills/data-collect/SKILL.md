---
name: data-collect
description: 시세, 공시, 매크로 데이터를 수집·캐시하고 정합성을 검사한다. 다른 스킬이 데이터를 필요로 하거나 사용자가 "데이터 갱신/수집"을 요청할 때 사용한다. 조회(GET) 전용이며 주문 API는 호출하지 않는다.
---

# data-collect

CLAUDE.md의 절대 규칙(조회 전용, 수치는 데이터 파일 값만 사용)을 따른다.

## 소스와 저장 위치

| 용도 | 소스 | 저장 위치 |
|---|---|---|
| 보유/계좌, 현재가 | 토스 Open API (GET) | `data/cache/toss/` (TTL 짧게) |
| 과거 시세 국내 | pykrx, FinanceDataReader | `data/raw/kr/` |
| 과거 시세 미국 | yfinance | `data/raw/us/` |
| 공시/재무 국내 | DART OpenAPI | `data/raw/dart/` |
| 공시/재무 미국 | SEC EDGAR | `data/raw/sec/` |
| 매크로 | FRED, 한국은행 ECOS | `data/raw/macro/` |

## 절차

1. 요청 범위(종목, 기간, 시장)를 확인한다.
2. `data/cache`에 유효한 캐시가 있으면 재사용한다. 토스 API는 초당 1~10회 한도가 있으므로 반복 호출하지 않는다.
3. 키는 `.env`에서 환경변수로만 읽는다. 값을 출력하거나 로그에 남기지 않는다.
4. 수집 후 정합성 검사를 수행한다.
5. 결과를 표준 스키마로 저장하고, 수집 요약(기준 시점, 건수, 이상 항목)을 보고한다.

## 정합성 검사

| 검사 | 기준 |
|---|---|
| 결측 | 거래일 대비 누락 일자 |
| 이상치 | 전일 대비 급변(액면분할/배당 조정 여부 확인) |
| 시점 | 모든 레코드에 기준 시각과 시간대(KST/ET) 표기 |
| 통화 | KRW/USD 구분 |
| 중복 | 키(종목, 일시) 중복 제거 |

## 표준 스키마 (일봉)

`date, ticker, market, open, high, low, close, volume, currency, source, fetched_at`

## 구현 상태

- `scripts/toss_client.py`: GET 전용 클라이언트 (주문 메서드는 구현하지 않는다) — **미구현, 구현 전 사용자 확인**
- `scripts/collect_*.py`: 시장별 수집 스크립트 — **미구현**

## 주의

- 토스 시세는 본인 매매 목적으로만 사용하고 외부에 공유하지 않는다.
- 데이터를 얻지 못하면 추정하지 말고 "확인 불가"로 보고한다.
