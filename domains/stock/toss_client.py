"""토스증권 Open API 조회(GET) 전용 클라이언트 (v2 계좌 연결 준비).

안전 규칙 (CLAUDE.md 2절)
- 주문·정정·취소·조건주문 메서드는 없다. 만들지 않는다.
- 요청은 GET 하나뿐이고, 아래 허용 목록(ALLOWED)에 있는 경로만 보낼 수 있다.
  'order' 가 들어간 경로는 허용 목록과 상관없이 막는다.
- POST 는 토큰 발급(/oauth2/token) 한 곳뿐이며 경로가 코드에 고정돼 있다.
- 키는 .env 의 TOSS_CLIENT_ID / TOSS_CLIENT_SECRET (조회 전용 키)만 읽고, 출력·기록하지 않는다.
- 토스 시세는 본인 매매 목적으로만 쓰고 외부에 공유하지 않는다. 허용 IP 가 등록된 PC에서만 동작한다.

근거: 토스 Open API 명세 v1.2.31 (https://openapi.tossinvest.com/openapi-docs/latest/openapi.json,
2026-11-29 확인). 호출 한도 숫자는 같은 날 확인한 공식 문서 값이며, 9시대에는 더 낮을 수 있어
여유를 두고(80%) 보낸다.
"""
from __future__ import annotations

import re
import threading
import time
from collections import deque
from typing import Any, Callable

BASE_URL = "https://openapi.tossinvest.com"
TOKEN_PATH = "/oauth2/token"

# 허용 경로(정규식) → 호출 한도 그룹
ALLOWED: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^/api/v1/prices$"), "MARKET_DATA"),
    (re.compile(r"^/api/v1/candles$"), "MARKET_DATA_CHART"),
    (re.compile(r"^/api/v1/stocks$"), "STOCK"),
    (re.compile(r"^/api/v1/stocks/all$"), "STOCK_ALL"),
    (re.compile(r"^/api/v1/stocks/[A-Za-z0-9.\-]{1,12}/warnings$"), "STOCK"),
    (re.compile(r"^/api/v1/exchange-rate$"), "MARKET_INFO"),
    (re.compile(r"^/api/v1/market-calendar/(KR|US)$"), "MARKET_INFO"),
    (re.compile(r"^/api/v1/accounts$"), "ACCOUNT"),
    (re.compile(r"^/api/v1/holdings$"), "ASSET"),
]

# 그룹별 초당 한도 (공식 문서 값)
RATE_LIMITS = {"MARKET_DATA": 15, "MARKET_DATA_CHART": 20, "STOCK": 5, "STOCK_ALL": 1,
               "ACCOUNT": 1, "ASSET": 5, "MARKET_INFO": 3}
SAFETY = 0.8
MAX_RETRIES = 3
SYMBOLS = re.compile(r"^[A-Za-z0-9.\-]+$")


class TossError(RuntimeError):
    def __init__(self, status: int, code: str, message: str):
        super().__init__(f"[{status}] {code}: {message}")
        self.status, self.code = status, code


class BlockedRequest(PermissionError):
    """조회 전용 규칙에 어긋나는 요청 (코드 버그나 잘못된 사용)."""


class _RateLimiter:
    """그룹별로 최근 1초 안의 요청 수를 세서 한도를 넘지 않게 기다린다."""

    def __init__(self, clock: Callable[[], float], sleep: Callable[[float], None]):
        self.clock, self.sleep = clock, sleep
        self.windows: dict[str, deque] = {}
        self.lock = threading.Lock()

    def wait(self, group: str) -> None:
        limit = max(1, int(RATE_LIMITS.get(group, 1) * SAFETY))
        with self.lock:
            q = self.windows.setdefault(group, deque())
            while True:
                now = self.clock()
                while q and now - q[0] >= 1.0:
                    q.popleft()
                if len(q) < limit:
                    q.append(now)
                    return
                self.sleep(1.0 - (now - q[0]) + 0.01)


def check_path(path: str) -> str:
    """보낼 수 있는 경로인지 확인하고 호출 한도 그룹을 돌려준다."""
    if "order" in path.lower():
        raise BlockedRequest("주문 관련 경로는 이 클라이언트로 보낼 수 없어요.")
    for pattern, group in ALLOWED:
        if pattern.match(path):
            return group
    raise BlockedRequest(f"허용 목록에 없는 경로예요: {path}")


class TossReadClient:
    def __init__(self, client_id: str, client_secret: str, session=None,
                 clock: Callable[[], float] = time.monotonic, sleep: Callable[[float], None] = time.sleep,
                 timeout: float = 10.0):
        if not client_id or not client_secret:
            raise ValueError(".env 에 TOSS_CLIENT_ID 와 TOSS_CLIENT_SECRET (조회 전용 키)을 넣어 주세요.")
        self.__id = client_id
        self.__secret = client_secret
        if session is None:
            import requests
            session = requests.Session()
        self.session = session
        self.clock, self.sleep, self.timeout = clock, sleep, timeout
        self.limiter = _RateLimiter(clock, sleep)
        self._token: str | None = None
        self._token_expires = 0.0
        self._token_lock = threading.Lock()

    def __repr__(self) -> str:  # 키가 로그에 찍히지 않도록
        return "TossReadClient(client_id=***, client_secret=***)"

    @classmethod
    def from_env(cls, **kw) -> "TossReadClient":
        from core.config import get_secret
        return cls(get_secret("TOSS_CLIENT_ID"), get_secret("TOSS_CLIENT_SECRET"), **kw)

    # ---- 토큰 ----
    def _ensure_token(self, force: bool = False) -> str:
        with self._token_lock:
            # 클라이언트당 유효 토큰은 1개라서, 만료 1분 전까지는 재사용한다.
            if not force and self._token and self.clock() < self._token_expires - 60:
                return self._token
            self.limiter.wait("AUTH")
            r = self.session.request(
                "POST", BASE_URL + TOKEN_PATH,
                data={"grant_type": "client_credentials", "client_id": self.__id, "client_secret": self.__secret},
                headers={"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"},
                timeout=self.timeout)
            body = _json(r)
            if r.status_code != 200 or "access_token" not in body:
                code = body.get("error", "token-error") if isinstance(body, dict) else "token-error"
                hint = " (토스 WTS의 Open API 설정에서 이 PC의 IP를 허용했는지 확인)" if r.status_code == 403 else ""
                raise TossError(r.status_code, str(code), str(body.get("error_description", "")) + hint)
            self._token = body["access_token"]
            self._token_expires = self.clock() + float(body.get("expires_in") or 3600)
            return self._token

    # ---- 공통 GET ----
    def _get(self, path: str, params: dict | None = None, headers: dict | None = None) -> Any:
        group = check_path(path)
        params = {k: v for k, v in (params or {}).items() if v is not None}
        reauthed = False
        for attempt in range(MAX_RETRIES + 1):
            self.limiter.wait(group)
            h = {"Authorization": f"Bearer {self._ensure_token()}", "Accept": "application/json", **(headers or {})}
            r = self.session.request("GET", BASE_URL + path, params=params, headers=h, timeout=self.timeout)
            if r.status_code == 401 and not reauthed:
                reauthed = True
                self._ensure_token(force=True)  # 만료·폐기된 토큰이면 한 번만 새로 받는다
                continue
            if r.status_code == 429 and attempt < MAX_RETRIES:
                self.sleep(_retry_after(r, attempt))
                continue
            body = _json(r)
            if r.status_code != 200:
                err = body.get("error", {}) if isinstance(body, dict) else {}
                if isinstance(err, dict):
                    raise TossError(r.status_code, err.get("code", "error"), err.get("message", ""))
                raise TossError(r.status_code, str(err), str(body.get("error_description", "")))
            return body.get("result") if isinstance(body, dict) else body
        raise TossError(429, "rate-limited", "호출 한도 초과가 계속돼요. 잠시 후 다시 시도하세요.")

    # ---- 조회 메서드 (전부 GET) ----
    def prices(self, symbols: list[str]) -> list[dict]:
        """현재가. 한 번에 최대 200종목. [{symbol, timestamp, lastPrice, currency}]"""
        return self._get("/api/v1/prices", {"symbols": _symbols(symbols)})

    def candles(self, symbol: str, interval: str = "1d", count: int = 100,
                before: str | None = None, adjusted: bool = True) -> dict:
        """봉 데이터 (최신순). {candles: [...], nextBefore}. 다음 페이지는 nextBefore 를 before 로."""
        if interval not in ("1m", "1d"):
            raise ValueError("interval 은 1m 또는 1d 예요.")
        if not 1 <= count <= 200:
            raise ValueError("count 는 1~200 이에요.")
        return self._get("/api/v1/candles", {"symbol": _symbols([symbol]), "interval": interval,
                                             "count": count, "before": before,
                                             "adjusted": str(adjusted).lower()})

    def stocks(self, symbols: list[str]) -> list[dict]:
        """종목 정보 (이름, 시장, 상태 등). 최대 200종목."""
        return self._get("/api/v1/stocks", {"symbols": _symbols(symbols)})

    def stocks_all(self, market: str) -> list[dict]:
        """시장 전체 종목 목록 (하루 한 번 갱신되는 데이터라 캐시해서 쓸 것)."""
        if market not in ("KOSPI", "KOSDAQ", "NYSE", "NASDAQ", "AMEX", "KR_ETC", "US_ETC"):
            raise ValueError("market 값이 올바르지 않아요.")
        return self._get("/api/v1/stocks/all", {"market": market})

    def warnings(self, symbol: str) -> list[dict]:
        """투자경고·VI 등 종목 경고."""
        return self._get(f"/api/v1/stocks/{_symbols([symbol])}/warnings")

    def exchange_rate(self, base: str = "USD", quote: str = "KRW") -> dict:
        """참고 환율 (실제 환전 환율과 다를 수 있음)."""
        return self._get("/api/v1/exchange-rate", {"baseCurrency": base, "quoteCurrency": quote})

    def market_calendar(self, country: str = "KR") -> Any:
        if country not in ("KR", "US"):
            raise ValueError("KR 또는 US 예요.")
        return self._get(f"/api/v1/market-calendar/{country}")

    def accounts(self) -> Any:
        """계좌 목록. 보유 조회에 쓸 accountSeq 를 얻는다."""
        return self._get("/api/v1/accounts")

    def holdings(self, account_seq: str) -> Any:
        """보유 종목. [확인 필요] 응답 필드는 실제 PC 연결 때 확인."""
        return self._get("/api/v1/holdings", headers={"X-Tossinvest-Account": str(account_seq)})


def _symbols(symbols: list[str]) -> str:
    items = [s.strip().upper() for s in symbols if s and s.strip()]
    if not 1 <= len(items) <= 200:
        raise ValueError("종목은 1~200개까지예요.")
    joined = ",".join(items)
    if not SYMBOLS.match(joined.replace(",", "")):
        raise ValueError("종목코드에 쓸 수 없는 글자가 있어요.")
    return joined


def _json(r) -> Any:
    try:
        return r.json()
    except Exception:
        return {}


def _retry_after(r, attempt: int) -> float:
    try:
        return min(10.0, max(0.1, float(r.headers.get("Retry-After"))))
    except (TypeError, ValueError):
        return min(10.0, 0.5 * 2 ** attempt)
