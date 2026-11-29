"""주식 도메인 API: 관심종목과 가격 (1단계), 조건 신호 (2단계)."""
from __future__ import annotations

import threading
import time
from datetime import datetime

from fastapi import APIRouter, FastAPI, HTTPException
from pydantic import BaseModel, Field

from core.config import ROOT
from core.store import Store
from domains.stock import market as mk
from domains.stock import conditions as cond
from domains.stock.prices import PriceService, PublicProvider
from domains.stock.signals import SignalService

MAX_WATCHLIST = 30
REFRESH_CHOICES = (1, 2, 3, 5, 10)


class AddBody(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(default="AUTO", max_length=4)
    name: str = Field(default="", max_length=40)


class RuleBody(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(max_length=4)
    type: str = Field(max_length=20)
    value: float | None = None
    n: int | None = None
    note: str = Field(default="", max_length=60)


class RulePatch(BaseModel):
    enabled: bool


def register(app: FastAPI, provider=None, cache_dir=None, journal_dir=None, background=False) -> None:
    """background=True 면 앱이 켜져 있는 동안 새로고침 주기마다 조건을 확인한다 (run.py 에서 켬)."""
    store: Store = app.state.store
    cache = Store(cache_dir or ROOT / "data" / "cache" / "prices")

    def refresh_minutes() -> int:
        saved = store.read("app_settings", {}) or {}
        return int(saved.get("refresh_minutes", 3))

    prices = PriceService(provider or PublicProvider(cache), cache,
                          ttl_seconds=lambda: refresh_minutes() * 60)
    app.state.prices = prices
    signals = SignalService(store, Store(journal_dir or ROOT / "journal" / "signals"), prices)
    app.state.signals = signals
    router = APIRouter(prefix="/api")

    def load() -> list[dict]:
        return store.read("watchlist", []) or []

    def names() -> dict[tuple[str, str], str]:
        return {(it["ticker"], it["market"]): it["name"] for it in load()}

    def find(items, ticker, market):
        return next((i for i, it in enumerate(items)
                     if it["ticker"] == ticker and it["market"] == market), None)

    def view(it: dict, res: dict) -> dict:
        return {**it, "currency": mk.MARKETS[it["market"]]["currency"], **res}

    @router.get("/watchlist")
    def watchlist(force: bool = False):
        items = load()
        results = prices.get_many([(it["ticker"], it["market"]) for it in items], force=force)
        met: dict[tuple[str, str], int] = {}
        for r in signals.evaluate_all(names()):
            if r["status"] == "met":
                met[(r["ticker"], r["market"])] = met.get((r["ticker"], r["market"]), 0) + 1
        return {
            "items": [{**view(it, results[(it["ticker"], it["market"])]),
                       "signals_met": met.get((it["ticker"], it["market"]), 0)} for it in items],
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
        removed = items.pop(idx)
        store.write("watchlist", items)
        # 관심종목에서 빼면 그 종목의 조건도 함께 지운다 (이미 남은 신호 기록은 유지)
        n = signals.delete_for_stock(removed["ticker"], removed["market"])
        return {"ok": True, "rules_removed": n}

    @router.get("/stocks/{market}/{ticker}")
    def detail(market: str, ticker: str):
        items = load()
        idx = find(items, ticker.upper(), market.upper())
        if idx is None:
            raise HTTPException(404, "관심종목에 없어요.")
        it = items[idx]
        res = prices.get(it["ticker"], it["market"])
        bars = prices.bars(it["ticker"], it["market"]) if res["ok"] else []
        rules = [r for r in signals.evaluate_all(names())
                 if r["ticker"] == it["ticker"] and r["market"] == it["market"]]
        return {**view(it, res), "bars": bars[-120:], "session": mk.session_status(it["market"]),
                "rules": rules}

    # ---- 조건 신호 (2단계) ----
    @router.get("/signals")
    def signal_overview():
        return {
            "rules": signals.evaluate_all(names()),
            "events": signals.events(),
            "types": {k: {"label": v["label"], "value": v["value"], "n": v["n"]} for k, v in cond.TYPES.items()},
            "stocks": [{"ticker": it["ticker"], "market": it["market"], "name": it["name"]} for it in load()],
        }

    @router.post("/signals/rules")
    def add_rule(body: RuleBody):
        ticker, market = body.ticker.upper(), body.market.upper()
        if find(load(), ticker, market) is None:
            raise HTTPException(400, "관심종목에 있는 종목에만 조건을 걸 수 있어요.")
        try:
            rule = signals.add_rule(ticker, market, body.type, body.value, body.n, body.note)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return rule

    @router.patch("/signals/rules/{rule_id}")
    def patch_rule(rule_id: str, body: RulePatch):
        try:
            return signals.update_rule(rule_id, body.enabled)
        except KeyError:
            raise HTTPException(404, "조건을 찾을 수 없어요.")

    @router.delete("/signals/rules/{rule_id}")
    def delete_rule(rule_id: str):
        try:
            signals.delete_rule(rule_id)
        except KeyError:
            raise HTTPException(404, "조건을 찾을 수 없어요.")
        return {"ok": True}

    @router.put("/settings/refresh")
    def set_refresh(minutes: int):
        if minutes not in REFRESH_CHOICES:
            raise HTTPException(400, f"새로고침 주기는 {REFRESH_CHOICES} 분 중에서 고르세요.")
        saved = store.read("app_settings", {}) or {}
        saved["refresh_minutes"] = minutes
        store.write("app_settings", saved)
        return {"refresh_minutes": minutes}

    app.include_router(router)

    if background:
        def loop():
            # 화면을 안 보고 있어도 앱(검은 창)이 켜져 있으면 조건을 확인해 기록한다.
            while True:
                time.sleep(refresh_minutes() * 60)
                try:
                    signals.evaluate_all(names())
                except Exception as exc:  # 한 번 실패해도 다음 주기에 다시 시도
                    print(f"[신호 확인 실패] {type(exc).__name__}: {str(exc)[:120]}")

        threading.Thread(target=loop, name="signal-checker", daemon=True).start()
