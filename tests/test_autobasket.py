"""검증된 전략 묶음 (후보 B × 검증 종목) 모의 자동매매 테스트.

하루 한 번 훑기, 종목당 한 포지션, 같은 신호 한 번만, 게이트 미통과 거부, 화이트리스트·리스크 점검 그대로 적용.
"""
import json
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.store import Store
from core.web import create_app
from domains.stock import mock, risk
from domains.stock.autotrade import AutoTrader
from domains.stock.market import KST
from domains.stock.order_service import OrderBlocked, OrderService
from domains.stock.routes import register
from tests.test_backtest import Fake as BtFake

PIN = "2468"
PRESET = {"key": "T", "label": "테스트", "rule": {"type": "price_above", "value": 100.0, "n": None}}
CHECK = {"passed": True, "wf_total_pct": 1.4, "wf_trades": 205, "oos": {"result": {"avg_return_pct": 0.1, "trades": 66}}}
PARAMS = {"stop_pct": 5.0, "target_pct": 9.0, "max_days": 15}
TICKERS = [{"ticker": "000001", "name": "가"}, {"ticker": "000002", "name": "나"}, {"ticker": "000003", "name": "다"}]


class Prices:
    """종목별 종가. 000001·000002 는 어제 100 돌파(신호), 000003 은 신호 없음."""

    def __init__(self):
        self.today = "2026-11-30"
        self.closes = {"000001": [98, 99, 101], "000002": [97, 99, 102], "000003": [90, 91, 92]}
        self.price = {"000001": 101.0, "000002": 102.0, "000003": 92.0}
        self.public_calls = 0

    def _bars(self, t):
        days = [f"2026-11-{d:02d}" for d in range(25, 25 + len(self.closes[t]))]
        out = [{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1.0} for d, c in zip(days, self.closes[t])]
        p = self.price[t]
        return out + [{"date": self.today, "open": p, "high": p, "low": p, "close": p, "volume": 1.0}]

    def public_bars(self, t, m):
        self.public_calls += 1
        return self._bars(t), {"ok": True}

    def bars(self, t, m):
        return self._bars(t)

    def get(self, t, m):
        return {"ok": True, "quote": {"price": self.price[t]}, "stale": False, "source": "fake",
                "fetched_at": "2026-11-30T09:10:00+09:00"}


@pytest.fixture
def env(tmp_path):
    store = Store(tmp_path / "app")
    book = mock.MockBook(store, Store(tmp_path / "orders"))
    clock = {"t": datetime(2026, 11, 30, 9, 10, tzinfo=KST)}
    orders = OrderService(store, Store(tmp_path / "orders"), book, verify_pin=lambda p: p == PIN, now=lambda: clock["t"])
    orders.update_settings([f"KR:{t['ticker']}" for t in TICKERS], 3)
    prices = Prices()
    orders.quote = prices.get
    orders.risk_fn = lambda o: risk_check(o["ticker"], o["market"], o["price"], o["stop"], o["target"])

    def risk_check(t, m, entry, stop, target):
        held = sum(1 for p in auto.positions() if p["status"] == "open")
        a = risk.Account(equity_krw=10_000_000.0, cash_krw=10_000_000.0, position_krw=0.0, holdings=held,
                         holds_this=False, realized_today_krw=0.0, realized_month_krw=0.0)
        return risk.size(a, entry, stop, target)

    def build(t, m, side, qty, price, q):
        return book.build(t, m, t, side, qty, price, 1.0, price_source="fake", price_at=q.get("fetched_at"))

    auto = AutoTrader(store, Store(tmp_path / "auto"), prices, orders, build_order=build, risk_check=risk_check,
                      account=lambda: {"equity_krw": 10_000_000.0, "day_loss_krw": 0.0, "month_loss_krw": 0.0},
                      session=lambda m, now: {"state": "open", "label": "장중"},
                      verify_pin=lambda p: p == PIN, now=lambda: clock["t"])
    return auto, book, prices, clock


def buys(book):
    return sorted(o["ticker"] for o in book.orders() if o.get("via") == "auto_mock" and o["side"] == "buy")


def test_basket_requires_gate_and_rr(env):
    auto, *_ = env
    with pytest.raises(OrderBlocked, match="게이트"):
        auto.add_basket(PRESET, {**CHECK, "passed": False}, TICKERS, PARAMS, "r.json")
    with pytest.raises(OrderBlocked, match="R:R"):
        auto.add_basket(PRESET, CHECK, TICKERS, {**PARAMS, "target_pct": 6.0}, "r.json")
    st = auto.add_basket(PRESET, CHECK, TICKERS, PARAMS, "r.json")
    assert st["kind"] == "basket" and len(st["tickers"]) == 3 and st["backtest"]["wf_trades"] == 205
    with pytest.raises(OrderBlocked, match="이미"):
        auto.add_basket(PRESET, CHECK, TICKERS, PARAMS, "r.json")


def test_basket_scans_once_a_day_and_buys_signal_stocks_once(env):
    auto, book, prices, clock = env
    auto.add_basket(PRESET, CHECK, TICKERS, PARAMS, "r.json")
    auto.set_enabled(True, PIN)
    r = auto.run_once()["results"][0]
    assert r["action"] == "basket" and "신호 2종목" in r["detail"], r
    assert buys(book) == ["000001", "000002"] and prices.public_calls == 3
    # 같은 날 다시: 다시 훑지 않고, 보유 종목은 청산 조건만 본다 (중복 매수 없음)
    r = auto.run_once()["results"][0]
    assert prices.public_calls == 3 and buys(book) == ["000001", "000002"]
    assert {x["action"] for x in r["items"]} == {"hold"}
    # 한 종목 손절 → 그 종목만 매도, 같은 신호로 다시 사지 않음
    prices.price["000001"] = 95.0
    auto.run_once()
    pos = {p["ticker"]: p for p in auto.positions()}
    assert pos["000001"]["status"] == "closed" and pos["000001"]["exit_reason"] == "손절"
    assert pos["000002"]["status"] == "open"
    auto.run_once()
    assert buys(book) == ["000001", "000002"]
    # 다음 날은 다시 훑는다
    clock["t"] = datetime(2026, 12, 1, 9, 10, tzinfo=KST)
    prices.today = "2026-12-01"
    auto.run_once()
    assert prices.public_calls == 6


def test_basket_whitelist_still_applies(env):
    auto, book, *_ = env
    auto.orders.update_settings(["KR:000001"], 3)
    auto.add_basket(PRESET, CHECK, TICKERS, PARAMS, "r.json")
    auto.set_enabled(True, PIN)
    items = auto.run_once()["results"][0]["items"]
    assert buys(book) == ["000001"]
    assert any(x["action"] == "blocked" and "화이트리스트" in x["detail"] for x in items)


def test_basket_api_registers_from_latest_report(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text(f"APP_PIN={PIN}\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=BtFake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports" / "backtests")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": PIN})
    assert c.get("/api/auto/baskets/latest").json() == {"report": None}
    assert "리포트" in c.post("/api/auto/baskets", json={"preset": "B", "pin": PIN}).json()["detail"]
    res = {"key": "B", "label": "추세 속 눌림 반등", "passed": True, "rule_text": "x", "wf_total_pct": 1.38, "wf_trades": 205,
           "base": {"max_days": 15},
           "oos": {"chosen": {"stop_pct": 5.0, "target_pct": 9.0}, "result": {"avg_return_pct": 0.02, "trades": 66,
                                                                             "per_stock": TICKERS}}}
    rep = {"meta": {"created_at": "2026-11-30T14:15+09:00"}, "results": [res],
           "decision": {"selected": "B", "params": PARAMS}}
    d = tmp_path / "reports" / "strategy"
    d.mkdir(parents=True)
    (d / "swing_20261130.json").write_text(json.dumps(rep, ensure_ascii=False), encoding="utf-8")
    latest = c.get("/api/auto/baskets/latest").json()
    assert latest["report"] == "swing_20261130.json" and latest["results"][0]["stocks"] == 3
    assert c.post("/api/auto/baskets", json={"preset": "B", "pin": "0000"}).status_code == 400
    r = c.post("/api/auto/baskets", json={"preset": "B", "pin": PIN})
    assert r.status_code == 200, r.text
    assert r.json()["stop_pct"] == 5.0 and r.json()["rule_text"].startswith("종가 > 120일")
    wl = c.get("/api/auto").json()["whitelist"]
    assert {"KR:000001", "KR:000002", "KR:000003"} <= set(wl)
    assert c.post("/api/auto/baskets", json={"preset": "B", "pin": PIN}).status_code == 400   # 중복
