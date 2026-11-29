"""종목 섹터 분류 (CLAUDE.md 3절 섹터 30% 한도, 보강 6번).

출처 (우선순위)
1. 사용자가 종목 화면에서 직접 지정한 섹터
2. 국내: KRX 상장사 업종 (FinanceDataReader StockListing('KRX-DESC')), 비어 있으면 네이버 금융 종목 업종
   미국: S&P 500 구성 종목 GICS 섹터 (FinanceDataReader StockListing('S&P500')), 없으면 yfinance 종목 정보
   한 종목씩 찾은 결과는 30일 저장해 다시 묻지 않는다.
모르면 None → 섹터 한도는 '확인 불가'로 표시한다 (추정하지 않음).
KRX 업종은 세분류라 같은 산업이 둘로 나뉠 수 있다(예: 반도체 제조업 / 통신 및 방송 장비 제조업).
더 묶어서 보고 싶으면 직접 지정을 쓴다.
"""
from __future__ import annotations

import threading
import time

from core.store import Store

SOURCES = {"KR": "KRX 상장사 업종 (FinanceDataReader KRX-DESC) / 네이버 금융 업종",
           "US": "S&P 500 GICS 섹터 (FinanceDataReader) / yfinance",
           "user": "직접 지정"}
MAX_LEN = 30
CACHE_DAYS = 30


class SectorService:
    def __init__(self, store: Store, provider):
        self.store, self.provider = store, provider
        self._lock = threading.Lock()
        self._miss: set[tuple[str, str]] = set()     # 이번 실행에서 못 찾은 종목 (반복 조회 방지)

    def overrides(self) -> dict:
        return self.store.read("sector_overrides", {}) or {}

    def set_override(self, ticker: str, market: str, sector: str) -> dict | None:
        sector = (sector or "").strip()[:MAX_LEN]
        with self._lock:
            ov = self.overrides()
            key = f"{market}:{ticker}"
            if sector:
                ov[key] = sector
            else:
                ov.pop(key, None)
            self.store.write("sector_overrides", ov)
        return self.get(ticker, market)

    def table(self, market: str) -> dict:
        """{ticker: {"sector", "industry"}}. 제공자가 지원하지 않거나 실패하면 빈 dict."""
        fn = getattr(self.provider, "sectors", None)
        if fn is None:
            return {}
        try:
            return fn(market) or {}
        except Exception:
            return {}

    def get(self, ticker: str, market: str) -> dict | None:
        ov = self.overrides().get(f"{market}:{ticker}")
        if ov:
            return {"sector": ov, "industry": None, "source": SOURCES["user"], "user": True}
        hit = self.table(market).get(ticker)
        if hit and hit.get("sector"):
            return {**hit, "source": SOURCES[market], "user": False}
        key = f"{market}:{ticker}"
        saved = (self.store.read("sector_cache", {}) or {}).get(key)
        if saved and time.time() - saved.get("ts", 0) < CACHE_DAYS * 86400:
            return {k: saved[k] for k in ("sector", "industry", "source")} | {"user": False}
        if (ticker, market) in self._miss:
            return None
        one = getattr(self.provider, "sector_one", None)
        got = None
        if one is not None:
            try:
                got = one(ticker, market)
            except Exception:
                got = None
        if got and got.get("sector"):
            src = got.get("source") or ("네이버 금융 업종" if market == "KR" else "yfinance 종목 정보")
            with self._lock:
                cache = self.store.read("sector_cache", {}) or {}
                cache[key] = {"sector": got["sector"], "industry": got.get("industry"), "source": src, "ts": time.time()}
                self.store.write("sector_cache", cache)
            return {"sector": got["sector"], "industry": got.get("industry"), "source": src, "user": False}
        self._miss.add((ticker, market))
        return None

    def known(self, market: str) -> dict[str, str]:
        """지금 아는 섹터 전부 (표 + 저장된 개별 조회 + 직접 지정). 스크리닝 묶음용, 새로 묻지 않음."""
        out = {t: v["sector"] for t, v in self.table(market).items() if v.get("sector")}
        for k, v in (self.store.read("sector_cache", {}) or {}).items():
            m, t = k.split(":", 1)
            if m == market and v.get("sector"):
                out.setdefault(t, v["sector"])
        for k, v in self.overrides().items():
            m, t = k.split(":", 1)
            if m == market:
                out[t] = v
        return out

    def name(self, ticker: str, market: str) -> str | None:
        hit = self.get(ticker, market)
        return hit["sector"] if hit else None
