"""토스증권 Open API 조회 연결 (현재가 + 내 실제 보유). 조회(GET) 전용.

- 키(.env 의 TOSS_CLIENT_ID / TOSS_CLIENT_SECRET, 조회 전용)가 없으면 꺼진 상태로 있고, 앱은 지금처럼
  공개 시세(네이버·야후)만 쓴다.
- 현재가는 여러 종목을 한 번에 묻고 PRICE_TTL 초 동안 캐시한다 (과도한 폴링 금지, CLAUDE.md 6절).
- 실패(허용 IP 아님 403, 키 오류 등)하면 COOLDOWN 초 동안 다시 묻지 않고 공개 시세로 돌아간다.
- 실제 보유는 화면에 보여 주기만 한다. 모의 계좌·주문과 섞지 않고, 주문은 보내지 않는다.
- 계좌번호는 화면·기록에 끝 4자리만 남긴다. 토스 시세는 본인 매매 목적으로만 쓴다 (외부 공유 금지).
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from typing import Any, Callable

from domains.stock import market as mk

SOURCE = "토스증권 Open API"
PRICE_TTL = 10          # 초
HOLDINGS_TTL = 60       # 초
MIN_FORCE = 20          # 수동 새로고침도 이 간격보다 자주 묻지 않음
COOLDOWN = 300          # 실패 뒤 다시 시도하기까지 (초)


def toss_symbol(ticker: str, market: str) -> str:
    """앱 코드 → 토스 종목코드. 미국은 BRK-B(야후 형식) → BRK.B."""
    return ticker.replace("-", ".") if market == "US" else ticker


def short_error(exc: Exception) -> str:
    """오류 첫 줄만 짧게 (화면·기록용)."""
    return str(exc).strip().splitlines()[0][:160] if str(exc).strip() else type(exc).__name__


def _num(v, cur: str | None = None) -> float | None:
    """숫자로. 금액 객체면 안을 따라간다: {"amount": {"krw": .., "usd": ..}} → 원하는 통화(없으면 원화)."""
    try:
        if v is None or v == "":
            return None
        if isinstance(v, dict):
            if "amount" in v:
                return _num(v["amount"], cur)
            want = (cur or "KRW").lower()
            for k in (want, want.upper(), "krw", "KRW", "value", "price"):
                if k in v:
                    return _num(v[k], cur)
            return None
        return float(v)
    except (TypeError, ValueError):
        return None


def _sub(d: Any, *path) -> Any:
    for k in path:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def summary_of(resp: Any) -> dict | None:
    """보유 응답 맨 위의 계좌 합계 (토스 계산). 원화 값만 쓴다.

    2026-11-29 사용자 PC에서 확인한 필드: totalPurchaseAmount{krw,usd}, marketValue{amount,amountAfterCost},
    profitLoss{amount,amountAfterCost,rate,rateAfterCost}, dailyProfitLoss{amount,rate}, items.
    rate 값의 단위(%, 비율)는 문서로 확인하지 못해 쓰지 않고, 금액으로 직접 나눈다.
    """
    if not isinstance(resp, dict):
        return None
    cost = _num(_sub(resp, "totalPurchaseAmount"))
    value = _num(_sub(resp, "marketValue", "amount"))
    out = {"cost": cost, "value": value,
           "value_after_cost": _num(_sub(resp, "marketValue", "amountAfterCost")),
           "pnl": _num(_sub(resp, "profitLoss", "amount")),
           "pnl_after_cost": _num(_sub(resp, "profitLoss", "amountAfterCost")),
           "daily_pnl": _num(_sub(resp, "dailyProfitLoss", "amount")), "currency": "KRW"}
    if all(out[k] is None for k in ("cost", "value", "pnl")):
        return None
    if out["pnl"] is not None and cost:
        out["pnl_pct"] = out["pnl"] / cost * 100
    if out["pnl_after_cost"] is not None and cost:
        out["pnl_after_cost_pct"] = out["pnl_after_cost"] / cost * 100
    return out


def _pick(d: dict, *keys) -> Any:
    for k in keys:
        if k in d and d[k] not in (None, ""):
            return d[k]
    return None


def _list(v) -> list:
    if isinstance(v, list):
        return v
    if isinstance(v, dict):
        for k in ("items", "holdings", "accounts", "list", "data", "stocks", "positions"):
            if isinstance(v.get(k), list):
                return v[k]
        for val in v.values():                 # 이름을 모르는 목록: 첫 번째 '객체 목록'
            if isinstance(val, list) and val and isinstance(val[0], dict):
                return val
    return []


def field_names(v, depth: int = 0) -> list[str]:
    """응답의 필드 이름만 (값은 빼고). PC에서 실제 응답 모양을 확인할 때 쓴다."""
    out: list[str] = []
    if isinstance(v, list):
        return field_names(v[0], depth) if v else []
    if isinstance(v, dict) and depth < 3:
        for k, val in v.items():
            out.append(k)
            out += [f"{k}.{x}" for x in field_names(val, depth + 1)]
    return out


def mask(acc: Any) -> str:
    s = str(acc or "")
    return ("•" * 4 + s[-4:]) if len(s) > 4 else "•" * 4


class TossLive:
    def __init__(self, client_factory: Callable[[], Any] | None, clock: Callable[[], float] = time.time):
        """client_factory: TossReadClient 를 만드는 함수. 키가 없으면 ValueError 를 낸다 (= 꺼짐)."""
        self.factory = client_factory
        self.clock = clock
        self._client = None
        self._lock = threading.Lock()
        self._prices: dict[str, dict] = {}       # symbol → {"price","at","currency","ts"}
        self._holdings: dict | None = None
        self._holdings_ts = 0.0
        self.last_error: str | None = None
        self.error_ts = 0.0
        self.last_ok_at: str | None = None
        self.configured: bool | None = None

    # ---- 상태 ----
    def client(self):
        if self._client is None and self.factory is not None:
            try:
                self._client = self.factory()
                self.configured = True
            except ValueError:
                self.configured = False
        if self._client is None and self.configured is None:
            self.configured = False
        return self._client

    def cooling(self) -> bool:
        return bool(self.last_error) and self.clock() - self.error_ts < COOLDOWN

    def _fail(self, exc: Exception) -> None:
        self.last_error = short_error(exc)
        self.error_ts = self.clock()

    def _ok(self) -> None:
        self.last_error = None
        self.last_ok_at = datetime.fromtimestamp(self.clock(), mk.KST).isoformat(timespec="seconds")

    def status(self) -> dict:
        self.client()
        return {"configured": bool(self.configured), "ok": bool(self.configured) and not self.last_error,
                "last_ok_at": self.last_ok_at, "error": self.last_error,
                "retry_in_sec": max(0, int(COOLDOWN - (self.clock() - self.error_ts))) if self.cooling() else 0,
                "source": SOURCE}

    def retry_now(self) -> None:
        self.last_error = None
        self.error_ts = 0.0

    # ---- 현재가 ----
    def prefetch(self, items: list[tuple[str, str]], force: bool = False) -> None:
        """관심종목 여러 개를 한 번의 요청으로 받아 캐시에 넣는다."""
        c = self.client()
        if c is None or self.cooling():
            return
        now = self.clock()
        ttl = MIN_FORCE if force else PRICE_TTL
        syms = sorted({toss_symbol(t, m) for t, m in items if m in ("KR", "US")})
        need = [s for s in syms if now - self._prices.get(s, {}).get("ts", 0) >= ttl]
        if not need:
            return
        with self._lock:
            try:
                rows = c.prices(need[:200])
            except Exception as exc:
                self._fail(exc)
                return
            fetched = datetime.fromtimestamp(now, mk.KST).isoformat(timespec="seconds")
            for row in _list(rows) if not isinstance(rows, list) else rows:
                if not isinstance(row, dict):
                    continue
                sym = str(_pick(row, "symbol", "code", "stockCode") or "").upper()
                price = _num(_pick(row, "lastPrice", "price", "currentPrice", "close"))
                if not sym or price is None or price <= 0:
                    continue
                self._prices[sym] = {"price": price, "at": _pick(row, "timestamp", "time", "tradeTime"),
                                     "currency": _pick(row, "currency"), "fetched_at": fetched, "ts": now}
            self._ok()

    def price(self, ticker: str, market: str) -> dict | None:
        """캐시된 토스 현재가 (없거나 오래되면 한 종목만 새로 묻는다). 실패하면 None."""
        if market not in ("KR", "US"):
            return None
        sym = toss_symbol(ticker, market)
        hit = self._prices.get(sym)
        if not hit or self.clock() - hit["ts"] >= PRICE_TTL:
            self.prefetch([(ticker, market)])
            hit = self._prices.get(sym)
        if not hit or self.clock() - hit["ts"] >= PRICE_TTL * 6:     # 1분 넘은 값은 쓰지 않음
            return None
        want = mk.MARKETS[market]["currency"]
        if hit.get("currency") and str(hit["currency"]).upper() != want:
            return None
        return hit

    # ---- 내 실제 보유 ----
    def holdings(self, force: bool = False) -> dict:
        c = self.client()
        if c is None:
            return {"ok": False, "configured": False,
                    "error": ".env 에 토스 조회 전용 키(TOSS_CLIENT_ID, TOSS_CLIENT_SECRET)가 없어요."}
        now = self.clock()
        if self._holdings and now - self._holdings_ts < (MIN_FORCE if force else HOLDINGS_TTL):
            return self._holdings
        if self.cooling() and not force:
            return {"ok": False, "configured": True, "error": self.last_error, **(
                {"previous": self._holdings} if self._holdings else {})}
        with self._lock:
            try:
                accounts = _list(c.accounts()) or []
                out_accounts, items, summaries = [], [], []
                for acc in accounts[:5]:
                    if not isinstance(acc, dict):
                        continue
                    seq = _pick(acc, "accountSeq", "seq", "accountId", "id")
                    if seq is None:
                        continue
                    label = mask(_pick(acc, "accountNo", "accountNumber", "displayAccountNo") or seq)
                    out_accounts.append({"label": label, "type": _pick(acc, "accountType", "type", "productType")})
                    resp = c.holdings(str(seq))
                    sm = summary_of(resp)
                    if sm:
                        summaries.append({**sm, "account": label})
                    for h in _list(resp):
                        if isinstance(h, dict):
                            items.append({**normalize_holding(h), "account": label})
            except Exception as exc:
                self._fail(exc)
                return {"ok": False, "configured": True, "error": self.last_error,
                        **({"previous": self._holdings} if self._holdings else {})}
            self._ok()
            self._holdings = {"ok": True, "configured": True, "accounts": out_accounts, "items": items,
                              "summaries": summaries,
                              "fetched_at": self.last_ok_at, "source": SOURCE}
            self._holdings_ts = now
            return self._holdings


def normalize_holding(h: dict) -> dict:
    """보유 한 줄을 앱 형식으로. 없는 값은 None (화면에 '확인 불가'). 금액 객체는 종목 통화로 읽는다."""
    sym = str(_pick(h, "symbol", "stockCode", "code", "ticker") or "")
    market = _pick(h, "market", "marketCode", "exchange")
    if not market:
        market = "KR" if mk.KR_CODE.match(sym.upper()) else ("US" if sym else None)
    cur = _pick(h, "currency")
    if isinstance(cur, str):
        cur = cur.upper()
    else:
        cur = "KRW" if market == "KR" else ("USD" if market == "US" else None)
    qty = _num(_pick(h, "quantity", "qty", "holdingQuantity", "balanceQuantity"))
    avg = _num(_pick(h, "averagePrice", "avgPrice", "averagePurchasePrice", "purchasePrice"), cur)
    price = _num(_pick(h, "currentPrice", "lastPrice", "price", "marketPrice"), cur)
    value = _num(_pick(h, "marketValue", "evaluationAmount", "evaluatedAmount", "valuationAmount"), cur)
    cost = _num(_pick(h, "totalPurchaseAmount", "purchaseAmount", "costAmount", "investedAmount"), cur)
    pnl = _num(_pick(h, "profitLoss", "unrealizedProfitLoss", "evaluationProfitLoss", "pnl"), cur)
    if value is None and qty is not None and price is not None:
        value = qty * price
    if cost is None and qty is not None and avg is not None:
        cost = qty * avg
    if pnl is None and value is not None and cost is not None:
        pnl = value - cost
    pnl_pct = pnl / cost * 100 if (pnl is not None and cost) else None   # rate 필드는 단위 미확인이라 안 씀
    return {"symbol": sym, "name": _pick(h, "name", "stockName", "symbolName", "companyName"),
            "market": market, "currency": cur, "quantity": qty, "avg_price": avg, "price": price,
            "value": value, "cost": cost, "pnl": pnl, "pnl_pct": pnl_pct}
