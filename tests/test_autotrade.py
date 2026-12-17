"""모의 자동매매 엔진 테스트 (CLAUDE.md v0.4 12절 1단계).

진입·청산·중복 방지와 안전장치(자동 모드 PIN, kill switch, 화이트리스트, 하루 횟수, 데이터 지연,
가격 이상치, 진입 시간, 월간 손실 강등, 연속 오류 강등), 그리고 실제 주문 경로가 없는지 확인한다.
"""
import inspect
import json
from datetime import datetime

import pytest

from core.store import Store
from domains.stock import autotrade, mock, risk
from domains.stock.autotrade import AutoTrader
from domains.stock.market import KST
from domains.stock.order_service import OrderBlocked, OrderService

PIN = "2468"
GOOD_BT = {"in_sample": {"trades": 12, "total_return_pct": 8.0}, "out_sample": {"trades": 5, "total_return_pct": 3.0},
           "full": {"trades": 17}, "id": "bt1", "data": {"source": "fake"}}


class Prices:
    """오늘 봉이 마지막에 있는 일봉 + 현재가."""

    def __init__(self):
        self.price = 101.0
        self.closes = [95, 96, 97, 98, 99, 101]   # 마지막 완성 봉에서 100 돌파 → 신호
        self.today = "2026-11-30"
        self.stale = False
        self.fail = False

    def get(self, t, m):
        return {"ok": True, "quote": {"price": self.price}, "stale": self.stale, "source": "fake",
                "fetched_at": "2026-11-30T09:10:00+09:00"}

    def bars(self, t, m):
        if self.fail:
            raise RuntimeError("데이터 오류")
        days = [f"2026-11-{d:02d}" for d in range(20, 20 + len(self.closes))]
        out = [{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1.0} for d, c in zip(days, self.closes)]
        return out + [{"date": self.today, "open": self.price, "high": self.price, "low": self.price,
                       "close": self.price, "volume": 1.0}]


@pytest.fixture
def env(tmp_path):
    store, audit = Store(tmp_path / "app"), Store(tmp_path / "auto")
    book = mock.MockBook(store, Store(tmp_path / "orders"))
    clock = {"t": datetime(2026, 11, 30, 9, 10, tzinfo=KST)}
    orders = OrderService(store, Store(tmp_path / "orders"), book, verify_pin=lambda p: p == PIN,
                          now=lambda: clock["t"])
    orders.update_settings(["KR:005930"], 3)
    prices = Prices()
    orders.quote = prices.get
    orders.risk_fn = lambda o: risk_check(o["ticker"], o["market"], o["price"], o["stop"], o["target"])
    acct = {"equity_krw": 10_000_000.0, "day_loss_krw": 0.0, "month_loss_krw": 0.0}
    pushes = []

    def risk_check(t, m, entry, stop, target):
        a = risk.Account(equity_krw=acct["equity_krw"], cash_krw=acct["equity_krw"], position_krw=0.0, holdings=0,
                         holds_this=False, realized_today_krw=-acct["day_loss_krw"],
                         realized_month_krw=-acct["month_loss_krw"])
        return risk.size(a, entry, stop, target)

    def build(t, m, side, qty, price, q):
        return book.build(t, m, t, side, qty, price, 1.0, price_source=q.get("source"), price_at=q.get("fetched_at"))

    auto = AutoTrader(store, audit, prices, orders, build_order=build, risk_check=risk_check,
                      account=lambda: dict(acct), session=lambda m, now: {"state": "open", "label": "장중"},
                      verify_pin=lambda p: p == PIN, notify=lambda title, body: pushes.append(title),
                      now=lambda: clock["t"])
    auto.add_strategy("005930", "KR", "삼성전자", "price_above", 100, None, 5, 10, 5, GOOD_BT)
    return auto, orders, book, prices, clock, acct, pushes, tmp_path


def fills(book):
    return [o for o in book.orders() if o.get("via") == "auto_mock"]


def audit_events(tmp):
    return [json.loads(l)["event"] for f in (tmp / "auto").glob("*.jsonl") for l in f.read_text("utf-8").splitlines()]


def test_off_by_default_and_pin_to_enable(env):
    auto, orders, book, *_ = env
    assert auto.run_once() == {"ran": False, "reason": "자동 모드 꺼짐"}
    with pytest.raises(OrderBlocked):
        auto.set_enabled(True, "0000")
    auto.set_enabled(True, PIN)
    assert auto.settings()["enabled"] is True
    auto.set_enabled(False)  # 끌 때는 PIN 없이 바로
    assert auto.settings()["enabled"] is False
    assert fills(book) == []


def test_entry_then_no_duplicate_then_stop_exit(env):
    auto, orders, book, prices, clock, _, pushes, tmp = env
    auto.set_enabled(True, PIN)
    r = auto.run_once()
    assert r["results"][0]["action"] == "buy", r
    f = fills(book)
    assert len(f) == 1 and f[0]["side"] == "buy" and f[0]["strategy_id"] == auto.settings()["strategies"][0]["id"]
    # 수량은 리스크 점검 결과(1회 손실 1%, 종목 10% 중 작은 값)
    assert f[0]["qty"] == risk.size(risk.Account(10_000_000, 10_000_000, 0, 0, False, 0, 0),
                                    101.0, 101 * 0.95, 101 * 1.1)["qty"]
    # 같은 날 다시 돌려도 중복 매수 없음 (보유 중 → 청산 조건만 확인)
    assert auto.run_once()["results"][0]["action"] == "hold"
    assert len(fills(book)) == 1
    # 가격이 손절가 아래로 → 모의 매도
    prices.price = 95.0
    r = auto.run_once()
    assert r["results"][0]["action"] == "sell"
    pos = auto.positions()[0]
    assert pos["status"] == "closed" and pos["exit_reason"] == "손절" and pos["pnl_krw"] < 0
    assert [o["side"] for o in fills(book)] == ["buy", "sell"]
    assert "auto_filled_mock" in [json.loads(l)["event"] for f in (tmp / "orders").glob("*.jsonl")
                                  for l in f.read_text("utf-8").splitlines()]
    assert {"auto_buy", "auto_sell"} <= set(audit_events(tmp))
    assert any("자동 모의 매수" in p for p in pushes)
    st = auto.status()
    assert st["gate"]["trades"] == 1 and st["gate"]["checks"][0]["ok"] is False


def test_same_signal_bar_used_once(env):
    auto, orders, book, prices, *_ = env
    auto.set_enabled(True, PIN)
    auto.run_once()
    prices.price = 112.0   # 목표가 도달 → 청산
    assert auto.run_once()["results"][0]["action"] == "sell"
    prices.price = 101.0   # 같은 날, 같은 신호 봉 → 다시 사지 않음
    assert auto.run_once()["results"][0]["action"] == "none"
    assert [o["side"] for o in fills(book)] == ["buy", "sell"]


def test_whitelist_and_kill_switch_block(env):
    auto, orders, book, prices, *_ = env
    auto.set_enabled(True, PIN)
    orders.update_settings([], 3)
    r = auto.run_once()
    assert r["results"][0]["action"] == "blocked" and "화이트리스트" in r["results"][0]["detail"]
    assert fills(book) == []
    orders.set_kill_switch(True)
    assert auto.run_once()["reason"] == "kill switch 켜짐"
    with pytest.raises(OrderBlocked):  # 주문 모듈도 직접 막는다
        orders.auto_fill(book.build("005930", "KR", "x", "buy", 1, 100.0, 1.0), None, "s", "test")


def test_order_module_refuses_when_auto_off(env):
    auto, orders, book, *_ = env
    with pytest.raises(OrderBlocked, match="자동 모드가 꺼져"):
        orders.auto_fill(book.build("005930", "KR", "x", "sell", 1, 100.0, 1.0), None, "s", "test")


def test_daily_auto_buy_limit(env):
    auto, orders, book, prices, *_ = env
    auto.set_enabled(True, PIN)
    auto.update_settings(1, 60, 10)
    o = book.build("005930", "KR", "x", "buy", 1, 100.0, 1.0)
    o["stop"], o["target"] = 95.0, 110.0
    res = risk.size(risk.Account(10_000_000, 10_000_000, 0, 0, False, 0, 0), 100.0, 95.0, 110.0)
    orders.auto_fill(o, res, "s", "test")
    with pytest.raises(OrderBlocked, match="자동 매수 횟수"):
        orders.auto_fill({**o}, res, "s", "test")
    # 청산(매도)은 횟수 제한에 걸리지 않는다
    orders.auto_fill(book.build("005930", "KR", "x", "sell", 1, 100.0, 1.0), None, "s", "test")


def test_stale_price_skips_and_logs_once(env):
    auto, orders, book, prices, clock, _, _, tmp = env
    auto.set_enabled(True, PIN)
    prices.stale = True
    for _ in range(3):
        assert auto.run_once()["results"][0]["action"] == "skip"
    assert fills(book) == []
    assert audit_events(tmp).count("auto_skip") == 1


def test_missing_today_bar_and_gap_skip(env):
    auto, orders, book, prices, *_ = env
    auto.set_enabled(True, PIN)
    prices.today = "2026-11-27"   # 오늘 봉 없음 = 데이터 지연
    assert "오늘 일봉" in auto.run_once()["results"][0]["detail"]
    prices.today = "2026-11-30"
    prices.price = 120.0          # 전일 101 대비 +18.8% > 10%
    assert "이상치" in auto.run_once()["results"][0]["detail"]
    assert fills(book) == []


def test_entry_window(env):
    auto, orders, book, prices, clock, *_ = env
    auto.set_enabled(True, PIN)
    clock["t"] = datetime(2026, 11, 30, 11, 0, tzinfo=KST)   # 장 시작 후 120분 > 60분
    r = auto.run_once()
    assert r["results"][0]["action"] == "skip_entry"
    assert fills(book) == []


def test_daily_loss_blocks_new_buys(env):
    auto, orders, book, prices, clock, acct, *_ = env
    auto.set_enabled(True, PIN)
    acct["day_loss_krw"] = 250_000   # 2.5% > 일일 2%
    r = auto.run_once()
    assert r["results"][0]["action"] == "blocked" and "일일" in r["results"][0]["detail"]
    assert fills(book) == []


def test_monthly_loss_downgrades(env):
    auto, orders, book, prices, clock, acct, pushes, tmp = env
    auto.set_enabled(True, PIN)
    acct["month_loss_krw"] = 600_000   # 6%
    r = auto.run_once()
    assert r["ran"] is False and auto.settings()["enabled"] is False
    assert "월간" in auto.settings()["downgraded"]["reason"]
    assert "auto_downgraded" in audit_events(tmp) and "자동매매를 멈췄어요" in pushes


def test_three_errors_downgrade(env):
    auto, orders, book, prices, *_ = env
    auto.set_enabled(True, PIN)
    prices.fail = True
    for _ in range(2):
        auto.run_once()
        assert auto.settings()["enabled"] is True
    auto.run_once()
    assert auto.settings()["enabled"] is False and "연속 오류" in auto.settings()["downgraded"]["reason"]


def test_closed_market_waits(env):
    auto, orders, book, prices, *_ = env
    auto.session = lambda m, now: {"state": "closed", "label": "장 마감"}
    auto.set_enabled(True, PIN)
    assert auto.run_once()["results"][0]["action"] == "wait"
    assert fills(book) == []


def test_strategy_gate_requires_positive_backtest(env):
    auto, *_ = env
    bad = {**GOOD_BT, "out_sample": {"trades": 4, "total_return_pct": -1.0}}
    with pytest.raises(OrderBlocked, match="게이트"):
        auto.add_strategy("005930", "KR", "x", "rsi_below", 30, None, 5, 10, 5, bad)
    with pytest.raises(OrderBlocked):
        auto.add_strategy("005930", "KR", "x", "rsi_below", 30, None, 5, 10, 5,
                          {**GOOD_BT, "in_sample": {"trades": 0, "total_return_pct": 0}})


def test_cannot_delete_strategy_with_open_position(env):
    auto, *_ = env
    auto.set_enabled(True, PIN)
    auto.run_once()
    sid = auto.settings()["strategies"][0]["id"]
    with pytest.raises(OrderBlocked):
        auto.delete_strategy(sid)


def test_no_real_order_path():
    """자동매매 엔진에는 실제 주문 API·거래용 키·네트워크 호출이 없어야 한다 (2절 1번)."""
    src = inspect.getsource(autotrade)
    for bad in ("/api/v1/orders", "conditional-orders", "requests.", "httpx", "toss_client", "TRADE_KEY", "os.environ"):
        assert bad not in src
    assert 'MODE = "mock"' in inspect.getsource(__import__("domains.stock.order_service", fromlist=["x"]))


# ---------- API ----------
from fastapi.testclient import TestClient  # noqa: E402

from core.config import load_settings  # noqa: E402
from core.web import create_app  # noqa: E402
from domains.stock.routes import register  # noqa: E402
from tests.test_backtest import Fake as BtFake  # noqa: E402


def test_auto_api(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=BtFake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports")])
    c = TestClient(app)
    assert c.get("/api/auto").status_code == 401
    c.post("/api/login", json={"pin": "2468"})
    st = c.get("/api/auto").json()
    assert st["settings"]["enabled"] is False and st["mode"] == "mock" and st["gate"]["days_needed"] == 90
    body = {"ticker": "005930", "market": "KR", "type": "rsi_below", "value": 35, "stop_pct": 5,
            "target_pct": 10, "max_days": 15, "years": 3}
    r = c.post("/api/auto/strategies", json=body)
    assert r.status_code == 400 and "관심종목" in r.json()["detail"]
    c.post("/api/watchlist", json={"ticker": "005930"})
    r = c.post("/api/auto/strategies", json=body)
    if r.status_code == 200:
        assert r.json()["backtest"]["out_sample_return_pct"] > 0
        assert c.put("/api/auto/enabled", json={"on": True, "pin": "0000"}).status_code == 400
        assert c.put("/api/auto/enabled", json={"on": True, "pin": "2468"}).json()["settings"]["enabled"] is True
    else:
        assert r.status_code == 400 and ("게이트" in r.json()["detail"] or "거래" in r.json()["detail"])
        assert "전략" in c.put("/api/auto/enabled", json={"on": True, "pin": "2468"}).json()["detail"]
    assert c.put("/api/auto/enabled", json={"on": False}).json()["settings"]["enabled"] is False
    assert c.put("/api/auto/settings", json={"max_auto_buys_per_day": 0}).status_code == 400
    assert c.post("/api/auto/run").json() == {"ran": False, "reason": "자동 모드 꺼짐"}
    assert c.delete("/api/auto/strategies/nope").status_code == 404
    w = c.get("/api/auto/weekly").json()
    assert w["week"].startswith("20") and "criteria" in w
    assert c.get("/api/auto/weekly?week=bad").status_code == 400
    saved = c.post("/api/auto/weekly/save").json()
    assert saved["file"].startswith("reports/auto/weekly_") and (tmp_path / "auto" / saved["file"].split("/")[-1]).exists()
