"""주식 도메인 API: 관심종목과 가격 (1단계)."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from core.config import ROOT
from core.store import Store
from domains.stock import market as mk
from domains.stock.prices import PriceService, PublicProvider

MAX_WATCHLIST = 30
REFRESH_CHOICES = (1, 2, 3, 5, 10)


class AddBody(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(default="AUTO", max_length=4)
    name: str = Field(default="", max_length=40)


def register(app: FastAPI, provider=None, cache_dir=None) -> None:
    store: Store = app.state.store
    cache = Store(cache_dir or ROOT / "data" / "cache" / "prices")

    def refresh_minutes() -> int:
        saved = store.read("app_settings", {}) or {}
        return int(saved.get("refresh_minutes", 3))

    prices = PriceService(provider or PublicProvider(cache), cache,
                          ttl_seconds=lambda: refresh_minutes() * 60)
    app.state.prices = prices
    router = APIRouter(prefix="/api")

    def load() -> list[dict]:
        return store.read("watchlist", []) or []

    def find(items, ticker, market):
        return next((i for i, it in enumerate(items)
                     if it["ticker"] == ticker and it["market"] == market), None)

    def view(it: dict, res: dict) -> dict:
        return {**it, "currency": mk.MARKETS[it["market"]]["currency"], **res}

    @router.get("/watchlist")
    def watchlist(force: bool = False):
        items = load()
        results = prices.get_many([(it["ticker"], it["market"]) for it in items], force=force)
        return {
            "items": [view(it, results[(it["ticker"], it["market"])]) for it in items],
            "sessions": {m: mk.session_status(m) for m in mk.MARKETS},
            "refresh_minutes": refresh_minutes(),
        }

    @router.post("/watchlist")
    def add(body: AddBody):
        try:
            ticker, market = mk.normalize(body.ticker, body.market)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        items = load()
        if find(items, ticker, market) is not None:
            raise HTTPException(409, "이미 관심종목에 있어요.")
        if len(items) >= MAX_WATCHLIST:
            raise HTTPException(400, f"관심종목은 최대 {MAX_WATCHLIST}개까지예요.")
        res = prices.get(ticker, market)
        if not res["ok"]:
            raise HTTPException(400, f"가격을 가져오지 못했어요: {res['error']}")
        name = body.name.strip()
        if not name:
            try:
                name = prices.provider.name(ticker, market) or ticker
            except Exception:
                name = ticker  # 이름을 못 찾아도 추가는 된다
        item = {"ticker": ticker, "market": market, "name": name,
                "added_at": datetime.now(mk.KST).isoformat(timespec="seconds")}
        items.append(item)
        store.write("watchlist", items)
        return view(item, res)

    @router.delete("/watchlist/{market}/{ticker}")
    def remove(market: str, ticker: str):
        items = load()
        idx = find(items, ticker.upper(), market.upper())
        if idx is None:
            raise HTTPException(404, "관심종목에 없어요.")
        items.pop(idx)
        store.write("watchlist", items)
        return {"ok": True}

    @router.get("/stocks/{market}/{ticker}")
    def detail(market: str, ticker: str):
        items = load()
        idx = find(items, ticker.upper(), market.upper())
        if idx is None:
            raise HTTPException(404, "관심종목에 없어요.")
        it = items[idx]
        res = prices.get(it["ticker"], it["market"])
        bars = prices.bars(it["ticker"], it["market"]) if res["ok"] else []
        return {**view(it, res), "bars": bars[-120:], "session": mk.session_status(it["market"])}

    @router.put("/settings/refresh")
    def set_refresh(minutes: int):
        if minutes not in REFRESH_CHOICES:
            raise HTTPException(400, f"새로고침 주기는 {REFRESH_CHOICES} 분 중에서 고르세요.")
        saved = store.read("app_settings", {}) or {}
        saved["refresh_minutes"] = minutes
        store.write("app_settings", saved)
        return {"refresh_minutes": minutes}

    app.include_router(router)
