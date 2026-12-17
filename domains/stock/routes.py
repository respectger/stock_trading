"""주식 도메인 API: 관심종목과 가격 (1단계), 조건 신호 (2단계), 모의 주문 기록 (3단계)."""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from pathlib import Path

from fastapi import APIRouter, FastAPI, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel, Field

from core.config import ROOT
from core.store import Store
from domains.stock import market as mk
from domains.stock import conditions as cond
from core import backup
from domains.stock import export, mock
from domains.stock import risk
from domains.stock import backtest as bt
from domains.stock import brief as brief_mod
from domains.stock import journal as jr
from domains.stock import autoreport as ar
from domains.stock import finder
from domains.stock import walkforward as wf
from domains.stock import disclosures as disc_mod
from domains.stock import flows as flows_mod
from domains.stock import macro as macro_mod
from domains.stock import fundamentals as fund_mod
from domains.stock.sector import SOURCES as SECTOR_SOURCES, SectorService
from domains.stock import card as card_mod
from domains.stock import indicators as ind
from domains.stock import screener as scr
from concurrent.futures import ThreadPoolExecutor
from domains.stock.prices import INDEXES
from domains.stock.order_service import OrderBlocked, OrderService
from domains.stock.prices import FX_KEY, SOURCES, PriceService, PublicProvider
from domains.stock.toss_live import TossLive, short_error
from domains.stock.autotrade import AutoTrader
from domains.stock.signals import SignalService
from core.notify import PushService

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
    conds: list[dict] | None = Field(default=None, max_length=4)   # 묶음: 모두 맞아야 충족
    style: str = Field(default="swing", pattern="^(swing|short)$")


class SectorBody(BaseModel):
    sector: str = Field("", max_length=30)


class RulePatch(BaseModel):
    enabled: bool


class OrderBody(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(max_length=4)
    side: str = Field(max_length=4)
    qty: int
    price: float | None = None   # 비우면 마지막 가격
    memo: str = Field(default="", max_length=100)
    stop: float | None = None    # 손절가 (선택, 매수 시 리스크 점검용)
    target: float | None = None  # 목표가 (선택)


class PinBody(BaseModel):
    pin: str = Field(default="", max_length=32)


class KillBody(BaseModel):
    on: bool
    pin: str = Field(default="", max_length=32)


class OrderSettingsBody(BaseModel):
    whitelist: list[str] = Field(default_factory=list, max_length=300)   # 전략 묶음 100종목 + 여유
    max_orders_per_day: int = 3


class SizeBody(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(max_length=4)
    entry: float | None = None   # 비우면 마지막 가격
    stop: float
    target: float


class MockSettingsBody(BaseModel):
    mock_capital_krw: float = Field(gt=0, le=100_000_000_000)
    fee_pct_kr: float = Field(ge=0, le=5)
    tax_pct_kr_sell: float = Field(ge=0, le=5)
    fee_pct_us: float = Field(ge=0, le=5)


class BacktestBody(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(default="AUTO", max_length=4)
    type: str = Field(max_length=20)
    value: float | None = None
    n: int | None = None
    stop_pct: float = Field(5, gt=0, le=50)
    target_pct: float = Field(10, gt=0, le=200)
    max_days: int = Field(20, ge=1, le=250)
    years: int = Field(5, ge=1, le=10)
    slippage_pct: float = Field(0.1, ge=0, le=5)


class BatchItem(BaseModel):
    ticker: str = Field(max_length=12)
    market: str = Field(default="AUTO", max_length=4)


class BatchBacktestBody(BacktestBody):
    ticker: str = Field(default="", max_length=12)          # 묶음에서는 안 씀
    items: list[BatchItem] | None = Field(default=None, max_length=50)
    markets: list[str] | None = Field(default=None, max_length=2)


BATCH_MAX = 20
BT_DISCLAIMER = "과거 성과이며 미래를 보장하지 않아요. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있어요."


class TradeNoteBody(BaseModel):
    exit_reason: str = Field(default="", max_length=300)
    followed: str = Field(default="unknown", pattern="^(yes|no|unknown)$")
    lesson: str = Field(default="", max_length=500)


class WeekMemoBody(BaseModel):
    text: str = Field(default="", max_length=2000)


class AutoEnableBody(BaseModel):
    on: bool
    pin: str = Field(default="", max_length=32)


class AutoSettingsBody(BaseModel):
    max_auto_buys_per_day: int = 4
    entry_window_min: int = 60
    max_gap_pct: float = 10.0


class AutoStrategyBody(BacktestBody):
    pass


class AutoBasketBody(BaseModel):
    preset: str = Field(pattern="^[A-Z]$")
    pin: str = Field(default="", max_length=32)


class FinderBody(BaseModel):
    years: int = Field(5, ge=3, le=10)
    slippage_pct: float = Field(0.1, ge=0, le=5)


class ScreenBody(BaseModel):
    market: str = Field("KR", pattern="^(KR|US)$")
    scan_n: int = Field(scr.SCAN_DEFAULT, ge=10, le=scr.SCAN_MAX)
    min_amount: float | None = Field(None, gt=0)
    min_price: float | None = Field(None, gt=0)


class AutoTogglePatch(BaseModel):
    enabled: bool


class PushSubBody(BaseModel):
    subscription: dict
    label: str = Field("", max_length=40)


class PushEndpointBody(BaseModel):
    endpoint: str = Field(..., max_length=1000)


def register(app: FastAPI, provider=None, cache_dir=None, journal_dir=None, background=False,
             orders_dir=None, push_session=None, reports_dir=None, briefs_dir=None, clock=None,
             toss_factory=None) -> None:
    """background=True 면 앱이 켜져 있는 동안 새로고침 주기마다 조건을 확인한다 (run.py 에서 켬)."""
    store: Store = app.state.store
    cache = Store(cache_dir or ROOT / "data" / "cache" / "prices")

    def refresh_minutes() -> int:
        saved = store.read("app_settings", {}) or {}
        return int(saved.get("refresh_minutes", 3))

    prices = PriceService(provider or PublicProvider(cache), cache,
                          ttl_seconds=lambda: refresh_minutes() * 60)
    app.state.prices = prices
    sectors = SectorService(store, prices.provider)
    app.state.sectors = sectors
    # 토스 조회 연결: 실제 사용(provider 없음)일 때만 .env 키로 켠다. 키가 없으면 꺼진 채 공개 시세만.
    if toss_factory is None and provider is None:
        from domains.stock.toss_client import TossReadClient
        toss_factory = TossReadClient.from_env
    toss = TossLive(toss_factory)
    prices.live = toss
    app.state.toss = toss
    journal_root = Path(journal_dir).parent if journal_dir else ROOT / "journal"
    push = PushService(store, Path(app.state.settings.data_dir) / "vapid_private.pem", push_session)
    app.state.push = push

    def notify(events: list[dict]) -> None:
        if not push.subs():
            return
        for e in events[:5]:
            c = e.get("card") or {}
            extra = ""
            if c.get("ok"):
                cur = mk.MARKETS[e["market"]]["currency"]
                extra = (f" · 카드: {c['decision']} (손절 {cond.fmt_price(c['stop'], cur)}, 목표 {cond.fmt_price(c['target'], cur)},"
                         f" R:R {c['rr']:.2f})")
            push.send_async(f"{e['name']} 조건 충족", f"{e['rule']} · {e['detail']}{extra} (추천 아님)", "/#signals")
        if len(events) > 5:
            push.send_async("조건 충족 기록", f"그 밖에 {len(events) - 5}건이 더 있어요.", "/#signals")

    signals = SignalService(store, Store(journal_dir or ROOT / "journal" / "signals"), prices,
                            on_events=notify)
    app.state.signals = signals
    book = mock.MockBook(store, Store(orders_dir or ROOT / "journal" / "orders"), now=clock)
    app.state.book = book
    orders_svc = OrderService(store, Store(orders_dir or ROOT / "journal" / "orders"), book,
                              verify_pin=lambda pin: app.state.auth.check_pin(pin), now=clock,
                              quote=lambda t, m: prices.get(t, m),
                              risk_fn=lambda o: risk_check(o["ticker"], o["market"], o["price"], o["stop"], o["target"]))
    app.state.order_service = orders_svc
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
        closes = [b["close"] for b in bars]
        ma = {n: ind.sma_series(closes, n)[-120:] for n in (20, 60)}
        cards = {}
        if bars:
            for style in card_mod.STYLES:
                try:
                    cards[style] = make_card(it["ticker"], it["market"], bars, style, 1, res)
                except Exception as exc:
                    cards[style] = {"ok": False, "decision": "확인 불가", "reasons": [str(getattr(exc, "detail", exc))[:160]]}
        return {**view(it, res), "bars": bars[-120:], "session": mk.session_status(it["market"]),
                "rules": rules, "ma20": ma[20], "ma60": ma[60], "cards": cards,
                "sector": sectors.get(it["ticker"], it["market"]), "strength": strength(it["market"], bars),
                "flows": flows_for(it["ticker"], it["market"]),
                "disclosures": disclosures_for(it["ticker"], it["market"]),
                "fundamentals": fundamentals_for(it["ticker"], it["market"])}

    def cached_fetch(key: str, label: str, source: str | None, ttl: int, build, fetch: bool = True) -> dict:
        """외부 출처 공통: 성공 ttl초 캐시, 실패 10분 캐시(화면이 느려지지 않게), 실패하면 이전 값 또는 '확인 불가'.
        build()는 결과 dict를 돌려주거나, 키가 없으면 KeyError, 그 밖의 실패는 예외를 낸다."""
        now = time.time()
        cached = cache.read(key, None)
        if cached and now - cached["ts"] < ttl:
            return cached["out"]
        if not fetch:      # 스크리닝처럼 여러 종목을 한꺼번에 볼 땐 받아 둔 값만 쓴다
            return ({**cached["out"], "stale": True} if cached else
                    {"ok": False, "text": f"{label} 아직 안 받음 (종목 화면을 열면 받아요)", "source": source})
        failed = cache.read(f"{key}_fail", None)
        if failed and now - failed["ts"] < 600:
            return {**cached["out"], "stale": True} if cached else failed["out"]
        try:
            out = {"ok": True, **build(), "fetched_at": datetime.now(mk.KST).isoformat(timespec="seconds")}
        except KeyError as exc:
            return {"ok": False, "missing_key": True, "source": source,
                    "text": f"{label} 확인 불가 ({str(exc).strip(chr(39))})"}
        except Exception as exc:
            msg = short_error(exc)
            fail = {"ok": False, "text": f"{label} 확인 불가 ({msg})", "source": source}
            cache.write(f"{key}_fail", {"ts": now, "out": fail})
            return {**cached["out"], "stale": True, "error": msg} if cached else fail
        cache.write(key, {"ts": now, "out": out})
        return out

    def unsupported(label: str) -> dict:
        return {"ok": False, "text": f"{label} 확인 불가 (제공자 미지원)", "source": None}

    def flows_for(ticker: str, market: str) -> dict:
        """외국인·기관 순매수 (국내만). 1시간 캐시."""
        if market != "KR":
            return {"ok": False, "text": "해당 없음 (미국 종목은 공개 수급 출처가 없어요)", "source": None}
        fn = getattr(prices.provider, "flows", None)
        if fn is None:
            return unsupported("수급")

        def build():
            summ = flows_mod.summarize(flows_mod.parse(fn(ticker, market)))
            if not summ:
                raise ValueError("받은 수급 데이터에서 외국인·기관 값을 찾지 못했어요")
            return {"summary": summ, "text": flows_mod.describe(summ), "source": flows_mod.SOURCE}
        return cached_fetch(f"flows_{market}_{ticker}", "수급", flows_mod.SOURCE, 3600, build)

    def disclosures_for(ticker: str, market: str, style: str = "swing") -> dict:
        """최근 90일 공시 + 실적 일정 (DART / SEC EDGAR). 1시간 캐시. 판단(assess)은 스타일마다 새로."""
        fn = getattr(prices.provider, "disclosures", None)
        if fn is None:
            return unsupported("공시")
        efn = getattr(prices.provider, "earnings_date", None)

        def build():
            got = fn(ticker, market)
            try:
                ed = efn(ticker, market) if efn else None
            except Exception:
                ed = None
            return {"items": (got.get("items") or [])[:30], "source": got.get("source"), "note": got.get("note"),
                    "earnings_date": ed}
        out = cached_fetch(f"disc_{market}_{ticker}", "공시", disc_mod.SOURCE.get(market), 3600, build)
        if not out["ok"]:
            return out
        a = disc_mod.assess(out["items"], now_fn().astimezone(mk.KST).date(),
                            earnings_date=out.get("earnings_date"), style=style)
        return {**out, "assess": a, "text": disc_mod.describe(a)}

    def fundamentals_for(ticker: str, market: str, fetch: bool = True) -> dict:
        """재무·밸류. 하루 캐시."""
        fn = getattr(prices.provider, "fundamentals", None)
        if fn is None:
            return unsupported("재무")

        def build():
            got = fn(ticker, market)
            summ = got["summary"]
            a = fund_mod.assess(summ)
            return {"summary": summ, "assess": a, "text": fund_mod.describe(summ, a), "period": got.get("period"),
                    "source": got.get("source")}
        return cached_fetch(f"fund_{market}_{ticker}", "재무", fund_mod.SOURCE.get(market), 86400, build, fetch)

    macro_lock = threading.Lock()
    macro_busy = threading.Event()

    def _macro_fetch() -> dict:
        """지표를 동시에 받는다 (하나가 느려도 전체가 오래 걸리지 않게)."""
        from concurrent.futures import ThreadPoolExecutor
        fn = prices.provider.macro_series
        stats, errors, srcs = {}, [], set()

        def one(sid):
            try:
                obs, src = fn(sid)
                return sid, macro_mod.stat(obs), src, None
            except Exception as exc:
                return sid, None, None, type(exc).__name__

        with ThreadPoolExecutor(max_workers=len(macro_mod.SERIES)) as ex:
            for sid, st_, src, err in ex.map(one, list(macro_mod.SERIES)):
                if st_:
                    stats[sid] = {**st_, "source": src}
                    srcs.add(src)
                else:
                    errors.append(f"{sid} ({err or '빈 값'})")
        if not stats:
            return {"ok": False, "text": f"매크로 확인 불가 ({', '.join(errors[:3])})", "source": macro_mod.SOURCE}
        rg = macro_mod.regime(stats)
        rows = [{"id": k, "name": macro_mod.label(k, v["source"]), "date": v["date"], "value": v["value"],
                 "text": macro_mod.fmt(k, v["value"]), "chg20": v["chg20"], "chg20_pct": v["chg20_pct"],
                 "source": v["source"]} for k, v in stats.items()]
        return {"ok": True, "rows": rows, "regime": rg, "errors": errors, "source": " / ".join(sorted(srcs)),
                "text": f"시장 환경 {rg['label']}" + (f": {', '.join(rg['why'])}" if rg["why"] else ""),
                "fetched_at": datetime.now(mk.KST).isoformat(timespec="seconds")}

    def macro_snapshot(wait: bool = True) -> dict:
        """매크로 + 시장 환경. 성공 6시간, 실패 30분 캐시.
        wait=False(신호 카드)면 네트워크를 기다리지 않고 저장된 값만 쓰고, 오래됐으면 뒤에서 새로 받는다."""
        if getattr(prices.provider, "macro_series", None) is None:
            return {"ok": False, "text": "매크로 확인 불가 (제공자 미지원)", "source": None}
        cached = cache.read("macro_snapshot", None)
        ttl = 6 * 3600 if cached and cached["out"].get("ok") else 1800
        if cached and time.time() - cached["ts"] < ttl:
            return cached["out"]

        def refresh() -> dict:
            with macro_lock:
                c2 = cache.read("macro_snapshot", None)
                if c2 and time.time() - c2["ts"] < 60:     # 다른 요청이 방금 받았음
                    return c2["out"]
                out = _macro_fetch()
                if not out["ok"] and cached and cached["out"].get("ok"):
                    out = {**cached["out"], "stale": True, "error": out["text"]}
                cache.write("macro_snapshot", {"ts": time.time(), "out": out})
                return out

        if wait:
            return refresh()
        if not macro_busy.is_set():
            macro_busy.set()

            def bg():
                try:
                    refresh()
                finally:
                    macro_busy.clear()
            threading.Thread(target=bg, daemon=True).start()
        if cached:
            return {**cached["out"], "stale": True}
        return {"ok": False, "text": "시장 환경(매크로) 아직 안 받음 (브리핑을 만들면 받아요)", "source": macro_mod.SOURCE}

    def strength(market: str, bars: list[dict]) -> dict | None:
        """지수 대비 상대강도 (20·60일 수익률 차이, %p). 지수: 국내 코스피, 미국 S&P 500."""
        idx_key = scr.INDEX_FOR[market]
        try:
            ib, ires = prices.public_bars(idx_key, "IDX")
        except Exception:
            return None
        if not bars or not ib:
            return None
        ic = [b["close"] for b in ib if b["date"] <= bars[-1]["date"]]
        cl = [b["close"] for b in bars]
        out = {"index": INDEXES[idx_key][0], "index_source": ires.get("source"), "bar_date": bars[-1]["date"]}
        for n in (20, 60):
            if len(cl) > n and len(ic) > n:
                me, ix = (cl[-1] / cl[-1 - n] - 1) * 100, (ic[-1] / ic[-1 - n] - 1) * 100
                out[f"ret{n}"], out[f"idx{n}"], out[f"rs{n}"] = me, ix, me - ix
        return out

    @router.put("/sectors/{market}/{ticker}")
    def set_sector(market: str, ticker: str, body: SectorBody):
        """섹터 직접 지정 (빈 값이면 지정 해제 → 자동 분류로)."""
        t, m = ticker.upper(), market.upper()
        if find(load(), t, m) is None:
            raise HTTPException(404, "관심종목에 없어요.")
        return {"sector": sectors.set_override(t, m, body.sector)}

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
            rule = signals.add_rule(ticker, market, body.type, body.value, body.n, body.note,
                                    conds=body.conds, style=body.style)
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

    # ---- 모의 주문 (3단계) ----
    def fx_now() -> dict:
        res = prices.get(*FX_KEY)
        if not res["ok"]:
            return {"rate": None, "source": res.get("source"), "at": None, "error": res.get("error")}
        return {"rate": res["quote"]["price"], "source": res["source"], "at": res["fetched_at"],
                "bar_date": res["quote"]["bar_date"], "stale": res["stale"], "error": res["error"]}

    def marks_for(keys) -> dict:
        res = prices.get_many(sorted(keys)) if keys else {}
        return {k: (v["quote"]["price"] if v["ok"] else None) for k, v in res.items()}

    def make_order(body: OrderBody) -> tuple[dict, dict]:
        ticker, market = body.ticker.upper(), body.market.upper()
        items = load()
        idx = find(items, ticker, market)
        if idx is None:
            raise HTTPException(400, "관심종목에 있는 종목만 모의 주문할 수 있어요.")
        q = prices.get(ticker, market)
        price = body.price
        if price is None:
            if not q["ok"]:
                raise HTTPException(400, f"현재가를 못 가져왔어요. 가격을 직접 입력하세요. ({q['error']})")
            price = q["quote"]["price"]
        fx = {"rate": 1.0, "source": None, "at": None} if market == "KR" else fx_now()
        try:
            order = book.build(ticker, market, items[idx]["name"], body.side, body.qty, price, fx["rate"],
                               fx_source=fx.get("source"), fx_at=fx.get("at"),
                               price_source=q.get("source") if body.price is None else "직접 입력",
                               price_at=q.get("fetched_at") if body.price is None else None, memo=body.memo)
        except mock.OrderError as exc:
            raise HTTPException(400, str(exc))
        order["stop"], order["target"] = body.stop, body.target
        return order, fx

    def risk_check(ticker: str, market: str, entry: float, stop: float, target: float,
                   extra_orders: list | None = None) -> dict:
        """현재 모의 계좌 기준으로 수량을 계산하고 한도를 점검한다."""
        st = book.settings()
        led = mock.ledger(book.orders() + (extra_orders or []), st["mock_capital_krw"])
        keys = set(led["positions"])
        need_fx = market == "US" or any(m == "US" for _, m in keys)
        fx_rate = fx_now()["rate"] if need_fx else 1.0
        if need_fx and not fx_rate:
            raise HTTPException(400, "환율을 가져오지 못해 원화 기준 계산을 할 수 없어요.")
        snap = mock.snapshot(led, marks_for(keys), fx_rate)
        if snap["equity_krw"] is None:
            raise HTTPException(400, f"현재가를 못 가져온 보유 종목이 있어 계산할 수 없어요: {', '.join(snap['unpriced'])}")
        row = next((r for r in snap["rows"] if (r["ticker"], r["market"]) == (ticker, market)), None)
        today = now_fn().astimezone(mk.KST).date().isoformat()
        my_sector = sectors.name(ticker, market)
        sec_krw, unknown = 0.0, 0
        if my_sector:
            for r_ in snap["rows"]:
                s_ = sectors.name(r_["ticker"], r_["market"])
                if s_ is None:
                    unknown += 1
                elif s_ == my_sector:
                    sec_krw += r_["mv_krw"] or 0.0
        acc = risk.Account(
            equity_krw=snap["equity_krw"], cash_krw=snap["cash_krw"],
            position_krw=row["mv_krw"] if row else 0.0, holdings=len(snap["rows"]), holds_this=row is not None,
            realized_today_krw=sum(v for at, v in led["realized_events"] if at[:10] == today),
            realized_month_krw=sum(v for at, v in led["realized_events"] if at[:7] == today[:7]),
            sector=my_sector, sector_krw=sec_krw, sector_unknown=unknown,
            **start_equities(today, fx_rate))
        if market == "KR":
            buy_c, sell_c = st["fee_pct_kr"], st["fee_pct_kr"] + st["tax_pct_kr_sell"]
        else:
            buy_c = sell_c = st["fee_pct_us"]
        try:
            res = risk.size(acc, entry, stop, target, fx=fx_rate if market == "US" else 1.0,
                            buy_cost_pct=buy_c, sell_cost_pct=sell_c)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        return {**res, "entry": entry, "stop": stop, "target": target, "equity_krw": snap["equity_krw"],
                "currency": mk.MARKETS[market]["currency"], "fx": fx_rate if market == "US" else None,
                "limits": risk.LIMITS}

    def portfolio() -> dict:
        s = book.settings()
        try:
            led = mock.ledger(book.orders(), s["mock_capital_krw"])
        except mock.OrderError as exc:
            # 시작 자금을 줄여서 과거 기록과 안 맞는 경우 등
            return {"error": f"모의 계좌 계산 오류: {exc} 설정의 시작 자금을 확인하세요."}
        fx = fx_now() if any(m == "US" for _, m in led["positions"]) else None
        snap = mock.snapshot(led, marks_for(set(led["positions"])), fx["rate"] if fx else 1.0)
        return {**snap, "fx": fx, "settings": s}

    @router.get("/orders")
    def orders_view():
        return {"portfolio": portfolio(),
                "orders": list(reversed(book.orders()))[:200],
                "stocks": [{"ticker": it["ticker"], "market": it["market"], "name": it["name"]} for it in load()],
                "limits": {"position_pct": mock.LIMIT_POSITION_PCT, "holdings": mock.LIMIT_HOLDINGS,
                           "cash_min_pct": mock.LIMIT_CASH_MIN_PCT}}

    @router.post("/orders/preview")
    def preview(body: OrderBody):
        """기록 전에 금액·비용·리스크 경고를 보여준다. 아무것도 저장하지 않는다."""
        order, _ = make_order(body)
        try:
            after = mock.ledger(book.orders() + [order], book.settings()["mock_capital_krw"])
        except mock.OrderError as exc:
            raise HTTPException(400, str(exc))
        keys = set(after["positions"])
        marks = {**marks_for(keys), (order["ticker"], order["market"]): order["price"]}
        if order["market"] == "US":
            fx_rate = order["fx"]
        else:
            fx_rate = fx_now()["rate"] if any(m == "US" for _, m in keys) else 1.0
        sign = 1 if order["side"] == "buy" else -1
        warns = book.warnings(order, marks, fx_rate)
        risk_res = None
        if order["side"] == "buy" and body.stop and body.target:
            risk_res = risk_check(order["ticker"], order["market"], order["price"], body.stop, body.target)
            warns = risk.check_qty(risk_res, order["qty"]) + warns
        elif order["side"] == "buy":
            warns = ["손절가·목표가를 넣지 않아 1회 손실 한도와 R:R을 점검하지 못했어요."] + warns
        return {"order": order, "warnings": warns, "risk": risk_res,
                "total_krw": order["qty"] * order["price"] * order["fx"] + sign * order["cost_local"] * order["fx"]}

    def costs_for(market: str) -> tuple[float, float]:
        st = book.settings()
        if market == "KR":
            return st["fee_pct_kr"], st["fee_pct_kr"] + st["tax_pct_kr_sell"]
        return st["fee_pct_us"], st["fee_pct_us"]

    def make_card(ticker: str, market: str, bars: list[dict], style: str, conditions: int, q: dict | None,
                  deep: bool = True) -> dict:
        """신호 카드 (5절). 수량은 모의 계좌 기준 risk_check."""
        buy_c, sell_c = costs_for(market)
        sess = mk.session_status(market, now_fn())
        today = now_fn().astimezone(mk.MARKETS[market]["tz"]).date().isoformat()
        intraday = sess["state"] == "open" and bool(bars) and bars[-1]["date"] == today
        return card_mod.build(bars, mk.MARKETS[market]["currency"], style, conditions=conditions,
                              buy_cost_pct=buy_c, sell_cost_pct=sell_c, source=(q or {}).get("source"),
                              stale=bool((q or {}).get("stale")), intraday=intraday,
                              disclosure=disclosures_for(ticker, market, style), macro=macro_snapshot(wait=False),
                              fundamentals=fundamentals_for(ticker, market, fetch=deep),
                              size_fn=lambda e, st_, tg: risk_check(ticker, market, e, st_, tg))

    signals.card_fn = lambda r, bars, q: make_card(r["ticker"], r["market"], bars, r.get("style") or "swing",
                                                   len(r.get("conds") or []) or 1, q)

    @router.post("/risk/size")
    def risk_size(body: SizeBody):
        ticker, market = body.ticker.upper(), body.market.upper()
        if find(load(), ticker, market) is None:
            raise HTTPException(400, "관심종목에 있는 종목만 계산할 수 있어요.")
        entry = body.entry
        q = prices.get(ticker, market)
        if entry is None:
            if not q["ok"]:
                raise HTTPException(400, f"현재가를 못 가져왔어요. 진입가를 직접 입력하세요. ({q['error']})")
            entry = q["quote"]["price"]
        res = risk_check(ticker, market, entry, body.stop, body.target)
        res["price_source"] = q.get("source") if body.entry is None else "직접 입력"
        res["price_at"] = q.get("fetched_at") if body.entry is None else None
        return res

    # ---- 승인 주문 (모의 모드) ----
    @router.get("/order-requests")
    def list_requests():
        return {"requests": orders_svc.requests(), "settings": orders_svc.settings()}

    @router.post("/order-requests")
    def create_request(body: OrderBody):
        order, _ = make_order(body)
        risk_res = None
        if order["side"] == "buy" and body.stop and body.target:
            risk_res = risk_check(order["ticker"], order["market"], order["price"], body.stop, body.target)
        try:
            mock.ledger(book.orders() + [order], book.settings()["mock_capital_krw"])
            return orders_svc.create(order, risk_res)
        except (OrderBlocked, mock.OrderError) as exc:
            raise HTTPException(400, str(exc))

    @router.post("/order-requests/{req_id}/approve")
    def approve_request(req_id: str, body: PinBody):
        if app.state.auth.locked_seconds():
            raise HTTPException(429, "PIN을 너무 많이 틀렸어요. 잠시 후 다시 시도하세요.")
        try:
            return orders_svc.approve(req_id, body.pin, recheck=lambda o: risk_check(
                o["ticker"], o["market"], o["price"], o["stop"], o["target"]))
        except KeyError:
            raise HTTPException(404, "요청을 찾을 수 없어요.")
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))

    @router.post("/order-requests/{req_id}/reject")
    def reject_request(req_id: str):
        try:
            return orders_svc.reject(req_id)
        except KeyError:
            raise HTTPException(404, "요청을 찾을 수 없어요.")

    @router.post("/kill-switch")
    def kill_switch(body: KillBody):
        try:
            return orders_svc.set_kill_switch(body.on, body.pin)
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))

    @router.put("/order-settings")
    def order_settings(body: OrderSettingsBody):
        try:
            return orders_svc.update_settings(body.whitelist, body.max_orders_per_day)
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))

    # ---- 내보내기·백업 ----
    def download(data: bytes, filename: str, media: str) -> Response:
        return Response(data, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"})

    @router.get("/export/{kind}.csv")
    def export_csv(kind: str):
        stamp = datetime.now(mk.KST).strftime("%Y%m%d_%H%M")
        if kind == "signals":
            data = export.to_csv(list(reversed(store.read("signal_events", []) or [])), export.SIGNAL_COLS)
        elif kind == "orders":
            data = export.to_csv(list(reversed(book.orders())), export.ORDER_COLS)
        elif kind == "requests":
            data = export.to_csv(export.flatten_requests(orders_svc.requests(limit=10_000)), export.REQUEST_COLS)
        elif kind == "trades":
            notes = trade_notes()
            follow = {"yes": "지킴", "no": "안 지킴", "unknown": "모름"}
            rows = [{**t, "signal_rule": (t["signal"] or {}).get("rule"),
                     **{k: v for k, v in notes.get(t["id"], {}).items() if k in ("exit_reason", "lesson")},
                     "followed": follow.get(notes.get(t["id"], {}).get("followed"), "")}
                    for t in reversed(trips())]
            data = export.to_csv(rows, export.TRADE_COLS)
        else:
            raise HTTPException(404, "내보낼 수 없는 종류예요.")
        return download(data, f"{kind}_{stamp}.csv", "text/csv; charset=utf-8")

    @router.get("/backup.zip")
    def backup_zip():
        data, _ = backup.make_zip(app.state.settings.data_dir, journal_root, ROOT)
        stamp = datetime.now(mk.KST).strftime("%Y%m%d_%H%M")
        return download(data, f"stock_backup_{stamp}.zip", "application/zip")

    @router.post("/orders")
    def record(body: OrderBody):
        order, _ = make_order(body)
        try:
            return book.add(order)
        except mock.OrderError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/orders/{order_id}/void")
    def void(order_id: str):
        try:
            return book.void(order_id)
        except KeyError:
            raise HTTPException(404, "기록을 찾을 수 없어요.")
        except mock.OrderError as exc:
            raise HTTPException(400, f"이 기록을 취소하면 계산이 맞지 않아요: {exc}")

    @router.put("/settings/mock")
    def set_mock(body: MockSettingsBody):
        saved = store.read("app_settings", {}) or {}
        prev = dict(saved)
        saved.update(body.model_dump())
        store.write("app_settings", saved)
        try:
            mock.ledger(book.orders(), body.mock_capital_krw)
        except mock.OrderError as exc:
            store.write("app_settings", prev)
            raise HTTPException(400, f"이 시작 자금으로는 기존 기록이 맞지 않아요: {exc}")
        return book.settings()

    # ---- 조건 백테스트 ----
    reports = Store(reports_dir or ROOT / "reports" / "backtests")

    def report_list() -> list[dict]:
        return store.read("backtest_index", []) or []

    def compute_backtest(ticker: str, market: str, body, value, n, *, single: bool = True) -> dict:
        """한 종목 백테스트 리포트를 만든다 (저장은 하지 않음). 실패하면 ValueError."""
        hist = prices.history(ticker, market, body.years)
        bars = hist["bars"]
        cur = mk.MARKETS[market]["currency"]
        rule = {"type": body.type, "value": value, "n": n}
        s_ = book.settings()
        fee = s_["fee_pct_kr"] if market == "KR" else s_["fee_pct_us"]
        tax = s_["tax_pct_kr_sell"] if market == "KR" else 0.0
        res = bt.run(rule, bars, cur, stop_pct=body.stop_pct, target_pct=body.target_pct,
                     max_days=body.max_days, fee_pct=fee, sell_tax_pct=tax, slip_pct=body.slippage_pct,
                     warmup=min((n or 14) + 1, len(bars) // 3))
        name = next((it["name"] for it in load() if it["ticker"] == ticker and it["market"] == market), None)
        if not name:
            try:
                name = prices.provider.name(ticker, market) or ticker
            except Exception:
                name = ticker
        limits = [
            "일봉 데이터라 하루 안에서 손절과 목표 중 무엇이 먼저였는지 알 수 없어, 둘 다 닿은 날은 손절로 계산했어요.",
            "배당은 넣지 않았어요 (주식 분할은 출처에서 조정된 가격).",
            "신호 다음 날 시가에 산다고 가정했어요. 실제 체결가는 다를 수 있어요.",
        ]
        if single:
            limits.insert(2, "지금 고른 한 종목만 본 결과라, 상장폐지 종목이 빠지는 생존 편향을 점검하지 못했어요.")
        if fee == 0 and tax == 0:
            limits.insert(0, "수수료·세금이 0으로 설정돼 있어요. 설정 탭 모의 계좌에서 증권사 값을 넣으면 더 정확해져요.")
        if body.type.startswith("price_"):
            limits.append("고정 가격 조건은 몇 년 전 가격대에서는 의미가 다를 수 있어요.")
        if hist.get("stale"):
            limits.append("오늘 과거 데이터를 새로 받지 못해 이전에 받은 값을 썼어요.")
        now = datetime.now(mk.KST)
        return {
            "id": f"{now:%Y%m%d_%H%M%S}_{market}_{ticker}", "created_at": now.isoformat(timespec="seconds"),
            "ticker": ticker, "market": market, "name": name, "currency": cur,
            "rule": rule, "rule_text": cond.describe(rule, cur),
            "params": {"stop_pct": body.stop_pct, "target_pct": body.target_pct, "max_days": body.max_days,
                       "years": body.years, "fee_pct": fee, "sell_tax_pct": tax, "slippage_pct": body.slippage_pct},
            "data": {"source": hist["source"], "fetched_at": hist["fetched_at"], "bars": len(bars),
                     "first": bars[0]["date"], "last": bars[-1]["date"], "stale": bool(hist.get("stale"))},
            **res, "limits": limits,
            "disclaimer": BT_DISCLAIMER,
        }

    @router.post("/backtest")
    def run_backtest(body: BacktestBody):
        try:
            ticker, market = mk.normalize(body.ticker, body.market)
            value, n = cond.validate(body.type, body.value, body.n)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        try:
            report = compute_backtest(ticker, market, body, value, n)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        reports.write(report["id"], report)
        f = report["metrics"]["full"]
        idx = [{"id": report["id"], "created_at": report["created_at"], "name": report["name"], "ticker": ticker,
                "market": market, "rule_text": report["rule_text"], "verdict": report["verdict"]["level"],
                "total_return_pct": f.get("total_return_pct"), "trades": f.get("trades")}] + report_list()
        store.write("backtest_index", idx[:30])
        return report

    # ---- 여러 종목 한 번에 ----
    def batch_list() -> list[dict]:
        return store.read("backtest_batch_index", []) or []

    def batch_member_ids() -> set[str]:
        out = set()
        for b in batch_list():
            out.update(b.get("members", []))
        return out

    @router.post("/backtest/batch")
    def run_batch(body: BatchBacktestBody):
        try:
            value, n = cond.validate(body.type, body.value, body.n)
            if body.items:
                targets = [mk.normalize(x.ticker, x.market) for x in body.items]
            else:
                targets = [(it["ticker"], it["market"]) for it in load()]
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if body.type.startswith("price_"):
            raise HTTPException(400, "고정 가격 조건은 종목마다 가격대가 달라 여러 종목에 한꺼번에 쓸 수 없어요. 한 종목 백테스트를 쓰세요.")
        if body.markets and not set(body.markets) <= {"KR", "US"}:
            raise HTTPException(400, "시장은 KR 또는 US만 고를 수 있어요.")
        targets = list(dict.fromkeys(targets))       # 중복 제거, 순서 유지
        if body.markets:
            targets = [t for t in targets if t[1] in body.markets]
        if not targets:
            raise HTTPException(400, "백테스트할 종목이 없어요. 관심 종목을 먼저 추가하세요.")
        if len(targets) > BATCH_MAX:
            raise HTTPException(400, f"한 번에 {BATCH_MAX}개 종목까지 할 수 있어요 (지금 {len(targets)}개).")
        rows, members = [], []
        for ticker, market in targets:
            try:
                rep = compute_backtest(ticker, market, body, value, n, single=False)
            except ValueError as exc:
                nm = names().get((ticker, market), ticker)
                rows.append({"ticker": ticker, "market": market, "name": nm, "report": None, "error": str(exc)})
                continue
            except Exception:
                nm = names().get((ticker, market), ticker)
                rows.append({"ticker": ticker, "market": market, "name": nm, "report": None,
                             "error": "데이터를 가져오는 중 문제가 생겼어요."})
                continue
            reports.write(rep["id"], rep)
            members.append(rep["id"])
            rows.append({"ticker": ticker, "market": market, "name": rep["name"], "report": rep, "error": None})
        comb = bt.combine(rows)
        now = datetime.now(mk.KST)
        first = next((r["report"] for r in rows if r["report"]), None)
        cur_note = sorted({r["report"]["currency"] for r in rows if r["report"]})

        def row_view(r):
            if not r["report"]:
                return {"ticker": r["ticker"], "market": r["market"], "name": r["name"], "error": r["error"]}
            rep = r["report"]
            m = rep["metrics"]
            return {"ticker": r["ticker"], "market": r["market"], "name": r["name"], "id": rep["id"],
                    "currency": rep["currency"],
                    "trades": m["full"].get("trades"), "win_rate_pct": m["full"].get("win_rate_pct"),
                    "total_return_pct": m["full"].get("total_return_pct"), "mdd_pct": m["full"].get("mdd_pct"),
                    "out_sample_pct": m["out_sample"].get("total_return_pct"),
                    "out_sample_trades": m["out_sample"].get("trades"),
                    "buy_hold_pct": m["buy_hold"].get("total_return_pct"),
                    "grid_positive": sum(1 for g in rep["grid"] if (g["total_return_pct"] or 0) > 0),
                    "verdict": rep["verdict"]["level"],
                    "period": f"{rep['data']['first']}~{rep['data']['last']}",
                    "source": rep["data"]["source"], "fetched_at": rep["data"]["fetched_at"],
                    "stale": rep["data"].get("stale", False)}

        views = [row_view(r) for r in rows]
        views.sort(key=lambda v: (v.get("error") is not None, -(v.get("total_return_pct") or -1e9)))
        limits = [
            "관심 종목은 직접 고른 종목이라, 상장폐지 종목이나 고르지 않은 종목이 빠진 선택 편향이 있어요.",
            "종목마다 따로 계산한 결과를 모은 것이에요. 여러 종목에 돈을 나눠 담는 상황(자금 배분·동시 보유 한도)은 계산하지 않았어요.",
            "일봉 데이터라 같은 날 손절과 목표에 모두 닿으면 손절로 계산했어요. 배당은 넣지 않았어요.",
        ]
        if len(cur_note) > 1:
            limits.append("국내(원)와 미국(달러) 종목이 섞여 있어요. 수익률(%)만 비교하고 환율 변동은 넣지 않았어요.")
        if comb["summary"]["failed"]:
            limits.append(f"{comb['summary']['failed']}개 종목은 데이터를 못 받아 빠졌어요.")
        if any(v.get("stale") for v in views):
            limits.append("일부 종목은 오늘 새 데이터를 못 받아 이전에 받은 값을 썼어요.")
        if first and first["params"]["fee_pct"] == 0:
            limits.insert(0, "수수료가 0으로 설정돼 있어요. 설정 탭 모의 계좌에서 증권사 값을 넣으면 더 정확해져요.")
        batch = {
            "id": f"batch_{now:%Y%m%d_%H%M%S}", "created_at": now.isoformat(timespec="seconds"),
            "rule": {"type": body.type, "value": value, "n": n},
            "rule_text": cond.describe({"type": body.type, "value": value, "n": n}, cur_note[0] if cur_note else "KRW"),
            "params": {"stop_pct": body.stop_pct, "target_pct": body.target_pct, "max_days": body.max_days,
                       "years": body.years, "slippage_pct": body.slippage_pct},
            "rows": views, **comb, "limits": limits, "disclaimer": BT_DISCLAIMER,
        }
        reports.write(batch["id"], batch)
        s = comb["summary"]
        idx = [{"id": batch["id"], "created_at": batch["created_at"], "rule_text": batch["rule_text"],
                "stocks": s["stocks"], "tested": s["tested"], "positive_stocks": s["positive_stocks"],
                "trades": s["trades"], "avg_trade_pct": s["avg_trade_pct"],
                "verdict": comb["verdict"]["level"], "members": members}] + batch_list()
        store.write("backtest_batch_index", idx[:15])
        return batch

    @router.get("/backtest/batches")
    def list_batches():
        return {"batches": [{k: v for k, v in b.items() if k != "members"} for b in batch_list()]}

    @router.get("/backtest/batches/{batch_id}")
    def get_batch(batch_id: str):
        if batch_id not in {b["id"] for b in batch_list()}:
            raise HTTPException(404, "리포트를 찾을 수 없어요.")
        data = reports.read(batch_id, None)
        if not data:
            raise HTTPException(404, "리포트 파일이 없어요.")
        return data

    @router.get("/backtests")
    def list_backtests():
        return {"reports": report_list()}

    @router.get("/backtests/{report_id}")
    def get_backtest(report_id: str):
        if report_id not in {r["id"] for r in report_list()} | batch_member_ids():
            raise HTTPException(404, "리포트를 찾을 수 없어요.")
        data = reports.read(report_id, None)
        if not data:
            raise HTTPException(404, "리포트 파일이 없어요.")
        return data

    # ---- 매매 일지·주간 복기 ----
    journal_trades = Store(journal_root / "trades")
    reviews = Store(journal_root / "reviews")

    def trade_notes() -> dict:
        return store.read("trade_notes", {}) or {}

    def week_notes() -> dict:
        return store.read("week_notes", {}) or {}

    def trips() -> list[dict]:
        return jr.round_trips(book.orders(), store.read("signal_events", []) or [])

    def bt_reports() -> list[dict]:
        out = []
        ids = [x["id"] for x in report_list()] + [i for b in batch_list() for i in b.get("members", [])]
        for rid in sorted(set(ids), reverse=True):      # id가 시각으로 시작 → 최신 먼저
            r = reports.read(rid, None)
            if r:
                out.append(r)
        return out

    @router.get("/journal")
    def journal_view():
        trades = trips()
        notes = trade_notes()
        open_keys = {(t["ticker"], t["market"]) for t in trades if t["status"] == "open"}
        marks = marks_for(open_keys) if open_keys else {}
        fx = fx_now()["rate"] if any(m == "US" for _, m in open_keys) else 1.0
        for t in trades:
            t["note"] = notes.get(t["id"])
            if t["status"] == "open":
                px = marks.get((t["ticker"], t["market"]))
                rate = 1.0 if t["market"] == "KR" else fx
                t["mark"] = px
                t["unrealized_krw"] = (px * t["qty_open"] * rate - t["basis_krw"]) if (px and rate) else None
        return {
            "progress": jr.progress(book.orders(), now_fn().astimezone(mk.KST).date()),
            "overall": jr.stats(trades, notes),
            "weeks": jr.weekly(trades, notes, week_notes()),
            "trades": list(reversed(trades))[:200],
            "compare": jr.compare_backtests(trades, bt_reports()),
            "min_sample": jr.MIN_SAMPLE,
        }

    @router.put("/journal/trades/{trade_id}/note")
    def save_note(trade_id: str, body: TradeNoteBody):
        if trade_id not in {t["id"] for t in trips()}:
            raise HTTPException(404, "거래를 찾을 수 없어요.")
        notes = trade_notes()
        rec = {**body.model_dump(), "updated_at": now_fn().astimezone(mk.KST).isoformat(timespec="seconds")}
        notes[trade_id] = rec
        store.write("trade_notes", notes)
        journal_trades.append_jsonl(rec["updated_at"][:10], {"event": "trade_note", "trade_id": trade_id, **rec})
        return rec

    @router.put("/journal/weeks/{week}/memo")
    def save_week_memo(week: str, body: WeekMemoBody):
        import re as _re
        if not _re.fullmatch(r"\d{4}-W\d{2}", week):
            raise HTTPException(400, "주 형식은 2026-W48 처럼 적어요.")
        wn = week_notes()
        wn[week] = {"text": body.text.strip(), "updated_at": now_fn().astimezone(mk.KST).isoformat(timespec="seconds")}
        store.write("week_notes", wn)
        trades = trips()
        notes = trade_notes()
        w = next(x for x in jr.weekly(trades, notes, wn) if x["week"] == week)
        path = reviews.base_dir / f"{week}.md"
        path.write_text(jr.review_markdown(w, trades, notes), encoding="utf-8")
        return {"week": week, "saved": True, "file": f"journal/reviews/{week}.md"}

    # ---- 장 전 브리핑 ----
    briefs = Store(briefs_dir or ROOT / "reports" / "briefs")
    now_fn = clock or (lambda: datetime.now(mk.KST))
    brief_lock = threading.Lock()

    def brief_index() -> list[dict]:
        return store.read("brief_index", []) or []

    def make_brief(market: str) -> dict:
        with brief_lock:
            watch = load()
            keys = [(it["ticker"], it["market"]) for it in watch if it["market"] in brief_mod.STOCK_MARKETS[market]]
            quotes = prices.get_many(keys) if keys else {}
            bars_ = {k: prices.bars(*k) for k, q in quotes.items() if q["ok"]}
            idx = {}
            for code in brief_mod.INDEX_SETS[market]:
                r = prices.get(code, "IDX")
                idx[code] = {**r, "bars": prices.bars(code, "IDX") if r["ok"] else []}
            fx_res = prices.get(*FX_KEY)
            fx = {**fx_res, "bars": prices.bars(*FX_KEY) if fx_res["ok"] else []}
            st = book.settings()
            try:
                led = mock.ledger(book.orders(), st["mock_capital_krw"])
                keys_h = set(led["positions"])
                need_fx = any(m == "US" for _, m in keys_h)
                snap = mock.snapshot(led, marks_for(keys_h), fx_now()["rate"] if need_fx else 1.0)
                pf = {**snap, "realized_events": led["realized_events"]}
            except mock.OrderError:
                pf = {"rows": [], "cash_pct": None, "equity_krw": None, "realized_events": []}
            b = brief_mod.build(market, now_fn(), watch=watch, quotes=quotes, bars=bars_, indexes=idx, fx=fx,
                                rules=signals.evaluate_all(names()), events=signals.events(200), portfolio=pf,
                                orders=book.orders(), order_settings=orders_svc.settings(),
                                orders_today=orders_svc._orders_today(),
                                macro=macro_snapshot(),
                                disclosures={(w["ticker"], w["market"]): disclosures_for(w["ticker"], w["market"])
                                             for w in watch if w["market"] in brief_mod.STOCK_MARKETS[market]})
            briefs.write(b["id"], b)
            md = briefs.base_dir / f"{b['id']}.md"
            md.write_text(brief_mod.to_markdown(b), encoding="utf-8")
            idx_list = [x for x in brief_index() if x["id"] != b["id"]]
            idx_list.insert(0, {"id": b["id"], "market": market, "title": b["title"], "date": b["date"],
                                "created_at": b["created_at"], "summary": b["summary"][0]})
            store.write("brief_index", idx_list[:60])
            return b

    def brief_push_on() -> bool:
        return bool((store.read("app_settings", {}) or {}).get("brief_push", True))

    def scheduled_briefs() -> None:
        """백그라운드에서 1분마다 부른다. 시간이 됐고 오늘 아직 없으면 만들고 알림을 보낸다."""
        for market in ("KR", "US"):
            day = brief_mod.due(market, now_fn())
            if not day or any(x["id"] == f"{day}_{market.lower()}" for x in brief_index()):
                continue
            b = make_brief(market)
            if brief_push_on() and push.subs():
                push.send_async(b["title"], b["summary"][0], "/#brief")
        # 토요일 09:00~10:00 주간 복기 알림 (한 주에 한 번)
        now = now_fn().astimezone(mk.KST)
        if now.weekday() == 5 and 9 <= now.hour < 10:
            wk = jr.week_key(now.isoformat())
            if store.read("review_reminded", "") != wk:
                store.write("review_reminded", wk)
                w = next((x for x in jr.weekly(trips(), trade_notes(), {}) if x["week"] == wk), None)
                body = (f"이번 주 완료 거래 {w['trades']}건 · 손익 {w['total_pnl_krw']:+,.0f}원" if w
                        else "이번 주 완료 거래가 없어요. 보유 중인 거래 메모를 확인해 보세요.")
                if brief_push_on() and push.subs():
                    push.send_async("주간 복기", body, "/#journal")
                try:  # 자동매매 주간 성과(모의 vs 백테스트) 저장, 큰 괴리면 알림
                    rep = app.state.auto_weekly_report(wk)
                    if rep["rows"]:
                        app.state.save_auto_weekly(rep)
                        if rep["gaps"] and push.subs():
                            push.send_async("자동매매 성과 경고", "백테스트보다 크게 나쁜 전략: " + ", ".join(rep["gaps"]),
                                            "/#auto")
                except Exception:
                    pass

    app.state.scheduled_briefs = scheduled_briefs

    @router.get("/macro")
    def macro_now():
        return macro_snapshot()

    @router.get("/briefs")
    def list_briefs():
        return {"briefs": brief_index(), "push": brief_push_on(),
                "times": {"KR": "평일 08:30 (한국시간)", "US": "평일 뉴욕 08:30 (개장 1시간 전, 한국시간 22:30 또는 서머타임 21:30)"}}

    @router.get("/briefs/{brief_id}")
    def get_brief(brief_id: str):
        if brief_id not in {x["id"] for x in brief_index()}:
            raise HTTPException(404, "브리핑을 찾을 수 없어요.")
        data = briefs.read(brief_id, None)
        if not data:
            raise HTTPException(404, "브리핑 파일이 없어요.")
        return data

    @router.post("/briefs/{market}")
    def new_brief(market: str):
        market = market.upper()
        if market not in ("KR", "US"):
            raise HTTPException(400, "시장은 KR 또는 US예요.")
        return make_brief(market)

    @router.put("/settings/brief")
    def set_brief(push_on: bool):
        saved = store.read("app_settings", {}) or {}
        saved["brief_push"] = push_on
        store.write("app_settings", saved)
        return {"push": push_on}

    # ---- 휴대폰 알림 (웹 푸시) ----
    @router.get("/push/key")
    def push_key():
        return {"public_key": push.public_key, "count": len(push.subs())}

    @router.post("/push/subscribe")
    def push_subscribe(body: PushSubBody):
        try:
            return {"count": push.subscribe(body.subscription, body.label)}
        except ValueError as exc:
            raise HTTPException(400, str(exc))

    @router.post("/push/unsubscribe")
    def push_unsubscribe(body: PushEndpointBody):
        push.unsubscribe(body.endpoint)
        return {"count": len(push.subs())}

    @router.post("/push/test")
    def push_test():
        if not push.subs():
            raise HTTPException(400, "알림을 켠 기기가 없어요. 먼저 '알림 켜기'를 눌러 주세요.")
        return push.send_all("테스트 알림", "알림이 잘 와요. 조건이 충족되면 이렇게 알려 드려요.", "/#signals")

    # ---- 토스 조회 연결 (GET 전용, 주문 없음) ----
    @router.get("/toss/status")
    def toss_status():
        return toss.status()

    @router.post("/toss/retry")
    def toss_retry():
        toss.retry_now()
        res = toss.holdings(force=True) if toss.client() is not None else None
        return {**toss.status(), "checked": res is not None}

    @router.get("/toss/holdings")
    def toss_holdings(force: bool = False):
        res = toss.holdings(force=force)
        if not res.get("ok"):
            return {**res, "status": toss.status()}
        rows = res["items"]
        tot = {}
        for r in rows:
            cur = r.get("currency") or ("KRW" if r.get("market") == "KR" else "USD")
            t = tot.setdefault(cur, {"value": 0.0, "cost": 0.0, "pnl": 0.0, "missing": 0})
            if r.get("value") is None or r.get("cost") is None:
                t["missing"] += 1
                continue
            t["value"] += r["value"]
            t["cost"] += r["cost"]
            t["pnl"] += r["value"] - r["cost"]
        return {**res, "totals": tot, "status": toss.status(),
                "note": "읽기 전용이에요. 모의 계좌·모의 주문과는 따로이며, 이 화면에서 주문은 나가지 않아요."}

    # ---- 모의 자동매매 (CLAUDE.md v0.4 12절 1단계) ----
    def close_before(ticker: str, market: str, cutoff: str) -> float | None:
        done = [b for b in prices.bars(ticker, market) if b["date"] < cutoff and b.get("close")]
        return done[-1]["close"] if done else None

    def start_equities(today: str, fx_rate: float | None) -> dict:
        """오늘·이번 달 시작 평가 총액 (손실 한도에 평가손실을 넣기 위함). 모르면 None."""
        st, orders = book.settings(), book.orders()
        out = {}
        for key, cutoff in (("day_start_equity_krw", today), ("month_start_equity_krw", today[:8] + "01")):
            try:
                out[key] = mock.start_equity(orders, st["mock_capital_krw"], cutoff, close_before, fx_rate)
            except Exception:
                out[key] = None
        return out

    def account_state() -> dict:
        st = book.settings()
        led = mock.ledger(book.orders(), st["mock_capital_krw"])
        keys = set(led["positions"])
        need_fx = any(m == "US" for _, m in keys)
        fx_rate = fx_now()["rate"] if need_fx else 1.0
        snap = mock.snapshot(led, marks_for(keys), fx_rate)
        today = now_fn().astimezone(mk.KST).date().isoformat()
        acc = risk.Account(equity_krw=snap["equity_krw"], cash_krw=snap["cash_krw"], position_krw=0.0, holdings=0,
                           holds_this=False,
                           realized_today_krw=sum(v for at, v in led["realized_events"] if at[:10] == today),
                           realized_month_krw=sum(v for at, v in led["realized_events"] if at[:7] == today[:7]),
                           **start_equities(today, fx_rate))
        ls = risk.losses(acc)
        return {"equity_krw": snap["equity_krw"], "day_loss_krw": ls["day"]["loss_krw"],
                "month_loss_krw": ls["month"]["loss_krw"], "loss_basis": ls["month"]["basis"]}

    def auto_build(ticker: str, market: str, side: str, qty: int, price: float, q: dict) -> dict:
        fx = {"rate": 1.0} if market == "KR" else fx_now()
        name = names().get((ticker, market), ticker)
        return book.build(ticker, market, name, side, qty, price, fx["rate"], fx_source=fx.get("source"),
                          fx_at=fx.get("at"), price_source=q.get("source"), price_at=q.get("fetched_at"),
                          memo="자동매매(모의)")

    def auto_push(title: str, body: str) -> None:
        if push.subs():
            push.send_async(title, body, "/#auto")

    auto = AutoTrader(store, Store(journal_root / "auto"), prices, orders_svc, build_order=auto_build,
                      risk_check=risk_check, account=account_state, session=mk.session_status,
                      verify_pin=lambda pin: app.state.auth.check_pin(pin), notify=auto_push, now=now_fn)
    app.state.auto = auto

    @router.get("/auto")
    def auto_status():
        return auto.status()

    @router.put("/auto/enabled")
    def auto_enabled(body: AutoEnableBody):
        if body.on and app.state.auth.locked_seconds():
            raise HTTPException(429, "PIN을 너무 많이 틀렸어요. 잠시 후 다시 시도하세요.")
        try:
            return auto.set_enabled(body.on, body.pin)
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))

    @router.put("/auto/settings")
    def auto_settings(body: AutoSettingsBody):
        try:
            return auto.update_settings(body.max_auto_buys_per_day, body.entry_window_min, body.max_gap_pct)
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))

    @router.post("/auto/strategies")
    def auto_add(body: AutoStrategyBody):
        """전략 등록. 백테스트를 돌려 검증·확인 구간이 모두 플러스여야 받는다 (12절 0단계 게이트)."""
        try:
            ticker, market = mk.normalize(body.ticker, body.market)
            value, n = cond.validate(body.type, body.value, body.n)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        if find(load(), ticker, market) is None:
            raise HTTPException(400, "관심종목에 있는 종목만 자동매매 전략으로 등록할 수 있어요.")
        try:
            report = compute_backtest(ticker, market, body, value, n)
        except ValueError as exc:
            raise HTTPException(400, str(exc))
        reports.write(report["id"], report)
        try:
            return auto.add_strategy(ticker, market, report["name"], body.type, value, n, body.stop_pct,
                                     body.target_pct, body.max_days,
                                     {**report["metrics"], "id": report["id"], "data": report["data"]})
        except (OrderBlocked, ValueError) as exc:
            raise HTTPException(400, str(exc))

    strategy_dir = (Path(reports_dir).parent if reports_dir else ROOT / "reports") / "strategy"

    def latest_validation() -> tuple[dict | None, str | None]:
        files = sorted(strategy_dir.glob("swing_*.json")) if strategy_dir.exists() else []
        if not files:
            return None, None
        return json.loads(files[-1].read_text(encoding="utf-8")), files[-1].name

    @router.get("/auto/baskets/latest")
    def basket_latest():
        """최신 스윙 전략 검증 리포트 요약 (scripts/validate_swing.py 결과)."""
        rep, name = latest_validation()
        if rep is None:
            return {"report": None}
        return {"report": name, "created_at": rep["meta"]["created_at"], "decision": rep["decision"],
                "results": [{"key": r["key"], "label": r["label"], "passed": r["passed"], "rule_text": r["rule_text"],
                             "wf_total_pct": r["wf_total_pct"], "wf_trades": r["wf_trades"],
                             "oos_pct": r["oos"]["result"]["avg_return_pct"], "oos_trades": r["oos"]["result"]["trades"],
                             "stocks": len(r["oos"]["result"].get("per_stock") or [])} for r in rep["results"]]}

    @router.post("/auto/baskets")
    def basket_add(body: AutoBasketBody):
        """검증된 전략 묶음 등록. PIN 확인 후 대상 종목을 화이트리스트에 넣는다 (사용자가 직접 승인)."""
        if app.state.auth.locked_seconds():
            raise HTTPException(429, "PIN을 너무 많이 틀렸어요. 잠시 후 다시 시도하세요.")
        if not app.state.auth.check_pin(body.pin):
            raise HTTPException(400, "등록하려면 PIN이 필요해요 (대상 종목을 화이트리스트에 넣어요).")
        rep, name = latest_validation()
        if rep is None:
            raise HTTPException(400, "검증 리포트가 없어요. 먼저 scripts/validate_swing.py 를 실행하세요.")
        check = next((r for r in rep["results"] if r["key"] == body.preset), None)
        preset = next((p for p in wf.STRATEGIES if p["key"] == body.preset), None)
        if check is None or preset is None:
            raise HTTPException(400, f"리포트에 후보 {body.preset}가 없어요.")
        d = rep["decision"]
        params = d["params"] if d.get("selected") == body.preset else {
            "stop_pct": check["oos"]["chosen"]["stop_pct"], "target_pct": check["oos"]["chosen"]["target_pct"],
            "max_days": check["base"]["max_days"]}
        tickers = check["oos"]["result"].get("per_stock") or []
        try:
            strat = auto.add_basket(preset, check, tickers, params, name)
            cur = orders_svc.settings()
            orders_svc.update_settings(cur["whitelist"] + [f"KR:{t['ticker']}" for t in strat["tickers"]],
                                       cur["max_orders_per_day"])
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))
        return strat

    # ---- 주간 성과: 모의 vs 백테스트 ----
    auto_reports = (Path(reports_dir).parent if reports_dir else ROOT / "reports") / "auto"

    def auto_expectations(strategies: list[dict]) -> dict:
        out, cache = {}, {}
        for st in strategies:
            bt = st.get("backtest") or {}
            try:
                if st.get("kind") == "basket":
                    name = bt.get("report")
                    if name not in cache:
                        f = strategy_dir / (name or "")
                        cache[name] = json.loads(f.read_text(encoding="utf-8")) if name and f.exists() else None
                    rep = cache[name]
                    check = next((r for r in (rep or {}).get("results", []) if r["key"] == st.get("preset")), None)
                    out[st["id"]] = ar.expect_basket(check, name)
                else:
                    out[st["id"]] = ar.expect_single(reports.read(bt["report_id"], None) if bt.get("report_id") else None)
            except Exception:
                out[st["id"]] = None
        return out

    def auto_weekly_report(week: str | None = None) -> dict:
        now = now_fn().astimezone(mk.KST)
        week = week or jr.week_key(now.isoformat())
        if not re.fullmatch(r"\d{4}-W\d{2}", week):
            raise HTTPException(400, "주는 2026-W48 처럼 적어요.")
        strategies = auto.settings()["strategies"]
        return ar.weekly(auto.positions(), strategies, auto_expectations(strategies), week, now.date())

    def save_auto_weekly(rep: dict) -> str:
        auto_reports.mkdir(parents=True, exist_ok=True)
        path = auto_reports / f"weekly_{rep['week']}.md"
        path.write_text(ar.markdown(rep, now_fn().astimezone(mk.KST).isoformat(timespec="minutes")), encoding="utf-8")
        return f"reports/auto/{path.name}"

    @router.get("/auto/weekly")
    def auto_weekly(week: str | None = None):
        return auto_weekly_report(week)

    @router.post("/auto/weekly/save")
    def auto_weekly_save(week: str | None = None):
        rep = auto_weekly_report(week)
        return {"week": rep["week"], "file": save_auto_weekly(rep), "gaps": rep["gaps"]}

    app.state.auto_weekly_report, app.state.save_auto_weekly = auto_weekly_report, save_auto_weekly

    @router.patch("/auto/strategies/{sid}")
    def auto_toggle(sid: str, body: AutoTogglePatch):
        try:
            return auto.set_strategy(sid, body.enabled)
        except KeyError:
            raise HTTPException(404, "전략을 찾을 수 없어요.")

    @router.delete("/auto/strategies/{sid}")
    def auto_delete(sid: str):
        try:
            auto.delete_strategy(sid)
            return {"ok": True}
        except KeyError:
            raise HTTPException(404, "전략을 찾을 수 없어요.")
        except OrderBlocked as exc:
            raise HTTPException(400, str(exc))

    @router.get("/auto/finder")
    def finder_last():
        return store.read("auto_finder", None) or {"tested": 0, "candidates": [], "by_preset": [], "notes": []}

    @router.post("/auto/finder")
    def finder_run(body: FinderBody):
        """관심종목 × 기본 전략 묶음을 백테스트해 게이트 통과 후보를 찾는다 (저장만, 등록은 사용자가)."""
        items = load()[:BATCH_MAX]
        if not items:
            raise HTTPException(400, "관심종목을 먼저 추가하세요.")
        rows = []
        for it in items:
            for p in finder.PRESETS:
                b = BacktestBody(ticker=it["ticker"], market=it["market"], type=p["type"], value=p["value"],
                                 n=p["n"], stop_pct=p["stop_pct"], target_pct=p["target_pct"],
                                 max_days=p["max_days"], years=body.years, slippage_pct=body.slippage_pct)
                row = {"ticker": it["ticker"], "market": it["market"], "name": it["name"], "preset": p["key"],
                       "label": p["label"], "style": p["style"],
                       "params": {k: p[k] for k in ("type", "value", "n", "stop_pct", "target_pct", "max_days")}}
                try:
                    rep_ = compute_backtest(it["ticker"], it["market"], b, p["value"], p["n"], single=False)
                    row["result"] = finder.classify(rep_["metrics"], rep_["verdict"], rep_["grid"])
                    row["rule_text"] = rep_["rule_text"]
                    row["data"] = rep_["data"]
                except Exception as exc:   # 한 종목 실패가 전체를 막지 않게
                    row["result"], row["error"] = None, str(getattr(exc, "detail", exc))[:160]
                rows.append(row)
        now = now_fn().astimezone(mk.KST)
        out = {**finder.summarize(rows), "created_at": now.isoformat(timespec="seconds"),
               "params": {"years": body.years, "slippage_pct": body.slippage_pct},
               "disclaimer": BT_DISCLAIMER}
        store.write("auto_finder", out)
        Store(journal_root / "auto").append_jsonl(now.date().isoformat(), {
            "event": "auto_finder_run", "at": out["created_at"], "tested": out["tested"], "passed": out["passed"],
            "strong": out["strong"], "params": out["params"]})
        return out

    # ---- 시장 스크리닝 (screening 스킬): 관심종목 밖 후보 ----
    @router.get("/screen/{market}")
    def screen_last(market: str):
        m = market.upper()
        if m not in mk.MARKETS:
            raise HTTPException(400, "시장은 KR 또는 US만 돼요.")
        return store.read(f"screen_{m}", None) or {"market": m, "candidates": [], "scanned": 0}

    @router.post("/screen")
    def screen_run(body: ScreenBody):
        """종목 목록 → 공통 필터 → 거래대금 상위 N개 일봉 → 스윙·단기 필터 → 신호 카드 초안 + 리스크 점검."""
        m = body.market
        uni_fn = getattr(prices.provider, "universe", None)
        if uni_fn is None:
            raise HTTPException(400, "이 데이터 제공자는 종목 목록을 지원하지 않아요.")
        try:
            uni = uni_fn(m)
        except Exception as exc:
            msg = short_error(exc)
            raise HTTPException(502, f"종목 목록을 가져오지 못했어요: {msg}")
        d = scr.DEFAULTS[m]
        min_amount = body.min_amount or d["min_amount"]
        min_price = body.min_price or d["min_price"]
        rows = [{**r, "market": m} for r in uni["rows"]]
        sess = mk.session_status(m, now_fn())
        # 장중에 받은 목록의 거래대금은 오늘 지금까지 값이라 작다 → 1차 필터는 느슨하게, 20일 평균으로 다시 확인
        kept, excluded = scr.filter_universe(rows, m, scr.prefilter_amount(min_amount, sess["state"] == "open"),
                                             min_price)
        watched = {(it["ticker"], it["market"]) for it in load()}
        scan = kept[:body.scan_n]
        today = now_fn().astimezone(mk.MARKETS[m]["tz"]).date().isoformat() if sess["state"] == "open" else None
        idx_bars, idx_res = prices.public_bars(scr.INDEX_FOR[m], "IDX")
        idx_bars = scr.completed(idx_bars, today)

        def one(r):
            try:
                bars, res = prices.public_bars(r["ticker"], m)
                cb = scr.completed(bars, today)
                return r, scr.features(cb, idx_bars), cb, res
            except Exception:            # 한 종목 실패가 전체를 막지 않게
                return r, None, [], {}

        with ThreadPoolExecutor(max_workers=4) as pool:   # 출처 부담을 줄이려고 동시에 4개만
            got = list(pool.map(one, scan))
        picks = {"swing": [], "short": []}
        no_feat, thin = 0, 0
        sec_known = sectors.known(m)
        sec_of = lambda t: sec_known.get(t)  # noqa: E731
        groups: dict[str, list[float]] = {}
        for r, f, cb, res in got:
            if f is None:
                no_feat += 1
                continue
            if f["amount20"] < min_amount or f["close"] < min_price:   # 20일 평균 거래대금·일봉 종가로 다시 확인
                thin += 1
                continue
            if f["rs_pct"] is not None and sec_of(r["ticker"]):
                groups.setdefault(sec_of(r["ticker"]), []).append(f["rs_pct"])
            for style in picks:
                ok, score, why = scr.match(f, style)
                if ok:
                    picks[style].append((score, r, f, why, cb, res))
        cands = []
        for style, lst in picks.items():
            lst.sort(key=lambda x: -x[0])
            for score, r, f, why, cb, res in lst[:scr.MAX_PER_STYLE]:
                cd = make_card(r["ticker"], m, cb, style, 1, res, deep=False)
                c = scr.card(r, f, style, why, cd)
                c["in_watchlist"] = (r["ticker"], m) in watched
                c["sector"] = sec_of(r["ticker"]) or sectors.name(r["ticker"], m)   # 후보만 한 종목씩 조회
                if m == "KR":
                    fl = flows_for(r["ticker"], m)
                    c["flows"] = {"ok": fl["ok"], "text": fl["text"],
                                  "both_buying": (fl.get("summary") or {}).get("both_buying")}
                c["score"] = score
                cands.append(c)
        now = now_fn().astimezone(mk.KST)
        out = {"market": m, "created_at": now.isoformat(timespec="seconds"), "session": sess["label"],
               "universe": {"source": uni.get("source"), "date": uni.get("date"), "stale": bool(uni.get("stale")),
                            "total": len(rows), "after_filter": len(kept), "excluded": excluded},
               "params": {"scan_n": body.scan_n, "min_amount": min_amount, "min_price": min_price},
               "scanned": len(scan), "no_data": no_feat, "thin": thin,
               "index": {"ticker": scr.INDEX_FOR[m], "source": idx_res.get("source"), "ok": bool(idx_bars)},
               "bars_source": SOURCES[m], "candidates": cands,
               "counts": {s: len(v) for s, v in picks.items()},
               "sectors": sorted(({"sector": k, "count": len(v), "avg_rs_pct": sum(v) / len(v)}
                                  for k, v in groups.items() if len(v) >= 2),
                                 key=lambda x: -x["avg_rs_pct"])[:8],
               "sector_source": SECTOR_SOURCES[m] if sec_known else "확인 불가 (섹터 목록을 못 받았어요)",
               "notes": [
                   "필터는 가설이에요. 후보는 추천이 아니며, 확신도는 백테스트 전이라 '낮음'이에요.",
                   "관심종목에 추가한 뒤 자동매매 화면의 '게이트 통과 전략 찾기'로 먼저 검증하세요.",
                   "완성된 일봉만 써요 (장중이면 오늘 봉 제외). 과거 데이터이며 미래를 보장하지 않아요.",
               ]}
        store.write(f"screen_{m}", out)
        Store(journal_root / "screening").append_jsonl(now.date().isoformat(), {
            "event": "screen_run", "at": out["created_at"], "market": m, "params": out["params"],
            "universe": out["universe"], "scanned": out["scanned"],
            "candidates": [{k: c.get(k) for k in ("ticker", "name", "style", "bar_date", "entry", "stop", "target",
                                                  "why", "falsify", "decision")} | {"risk_ok": c["risk"]["ok"]} for c in cands]})
        return out

    @router.post("/auto/run")
    def auto_run():
        """지금 한 번 확인 (자동 모드가 켜져 있을 때만 동작, 모의 체결뿐)."""
        return auto.run_once()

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

        def brief_loop():
            # 장 전 브리핑: 1분마다 시간 확인 (국내 08:30, 미국 뉴욕 08:30)
            while True:
                try:
                    scheduled_briefs()
                except Exception as exc:
                    print(f"[브리핑 실패] {type(exc).__name__}: {str(exc)[:120]}")
                time.sleep(60)

        threading.Thread(target=loop, name="signal-checker", daemon=True).start()
        def auto_loop():
            # 모의 자동매매: 1분마다 확인 (가격은 새로고침 주기 캐시를 쓰므로 호출 한도를 넘지 않음)
            while True:
                time.sleep(60)
                try:
                    auto.run_once()
                except Exception as exc:
                    print(f"[자동매매 확인 실패] {type(exc).__name__}: {str(exc)[:120]}")

        threading.Thread(target=brief_loop, name="brief-scheduler", daemon=True).start()
        threading.Thread(target=auto_loop, name="auto-trader", daemon=True).start()
