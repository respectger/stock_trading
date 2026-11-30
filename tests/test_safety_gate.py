"""안전장치 차단 검증 (CLAUDE.md v0.4 12절 1단계 게이트: "한도 초과·kill switch 차단이 테스트로 검증됨").

12절 필수 안전장치가 승인 주문(order_service.create/approve)과 자동매매(autotrade → order_service.auto_fill)
양쪽에서 실제로 주문을 막는지, 막은 사유가 감사 로그에 남는지 한 파일에서 확인한다.

| # | 안전장치 | 승인 주문 | 자동매매 |
| 1 | kill switch | test_kill_switch_* | test_kill_switch_* |
| 2 | 일일 손실 2% | test_daily_loss_* | test_daily_loss_* |
| 3 | 월간 손실 6% | test_monthly_loss_* | test_monthly_loss_* |
| 4 | 한도 재계산 | test_risk_recheck_* | test_risk_recheck_* |
| 5 | 화이트리스트 | test_whitelist_* | test_whitelist_* |
| 6 | 주문 수 한도 | test_order_count_* | test_order_count_* |
| 7 | 현재가 이탈 (±2%) | test_price_deviation_* | test_price_deviation_* |
| 8 | 중복 주문 | test_duplicate_* | test_duplicate_* |
| 9 | 데이터 지연·연결 끊김 | test_data_delay_* | test_data_delay_* |
"""
import json
from datetime import datetime, timedelta

import pytest

from core.store import Store
from domains.stock import mock, risk
from domains.stock.autotrade import AutoTrader
from domains.stock.market import KST
from domains.stock.order_service import MAX_PRICE_DEVIATION_PCT, OrderBlocked, OrderService

PIN = "2468"
T, M = "005930", "KR"
GOOD_BT = {"in_sample": {"trades": 12, "total_return_pct": 8.0}, "out_sample": {"trades": 5, "total_return_pct": 3.0},
           "full": {"trades": 17}, "id": "bt1", "data": {"source": "fake"}}


class Prices:
    """현재가 101, 어제 종가에 100 돌파 신호가 난 일봉. 지연·실패를 켤 수 있다."""

    def __init__(self):
        self.price, self.stale, self.down = 101.0, False, False
        self.closes = [95, 96, 97, 98, 99, 101]
        self.today = "2026-11-30"

    def get(self, t, m):
        if self.down:
            return {"ok": False, "error": "연결 끊김", "stale": False}
        return {"ok": True, "quote": {"price": self.price}, "stale": self.stale, "source": "fake",
                "fetched_at": "2026-11-30T09:10:00+09:00"}

    def bars(self, t, m):
        days = [f"2026-11-{d:02d}" for d in range(20, 20 + len(self.closes))]
        out = [{"date": d, "open": c, "high": c, "low": c, "close": c, "volume": 1.0} for d, c in zip(days, self.closes)]
        return out + [{"date": self.today, "open": self.price, "high": self.price, "low": self.price,
                       "close": self.price, "volume": 1.0}]


class Env:
    def __init__(self, tmp):
        self.tmp = tmp
        store = Store(tmp / "app")
        self.book = mock.MockBook(store, Store(tmp / "orders"))
        self.clock = {"t": datetime(2026, 11, 30, 9, 10, tzinfo=KST)}
        self.prices = Prices()
        self.acct = {"equity_krw": 10_000_000.0, "day_loss_krw": 0.0, "month_loss_krw": 0.0}
        self.pushes = []
        self.orders = OrderService(store, Store(tmp / "orders"), self.book, verify_pin=lambda p: p == PIN,
                                   now=lambda: self.clock["t"], quote=self.prices.get,
                                   risk_fn=lambda o: self.risk_check(o["ticker"], o["market"], o["price"],
                                                                     o["stop"], o["target"]))
        self.orders.update_settings([f"{M}:{T}"], 3)
        self.auto = AutoTrader(store, Store(tmp / "auto"), self.prices, self.orders, build_order=self.build,
                               risk_check=self.risk_check, account=lambda: dict(self.acct),
                               session=lambda m, now: {"state": "open", "label": "장중"},
                               verify_pin=lambda p: p == PIN, notify=lambda t, b: self.pushes.append(t),
                               now=lambda: self.clock["t"])
        self.auto.add_strategy(T, M, "삼성전자", "price_above", 100, None, 5, 10, 5, GOOD_BT)

    def risk_check(self, t, m, entry, stop, target):
        a = risk.Account(equity_krw=self.acct["equity_krw"], cash_krw=self.acct["equity_krw"], position_krw=0.0,
                         holdings=0, holds_this=False, realized_today_krw=-self.acct["day_loss_krw"],
                         realized_month_krw=-self.acct["month_loss_krw"])
        return risk.size(a, entry, stop, target)

    def build(self, t, m, side, qty, price, q):
        return self.book.build(t, m, t, side, qty, price, 1.0, price_source=q.get("source"),
                               price_at=q.get("fetched_at"))

    # 승인 주문 경로
    def buy_order(self, qty=10, price=101.0, stop=96.0, target=110.0):
        o = self.book.build(T, M, "삼성전자", "buy", qty, price, 1.0)
        o["stop"], o["target"] = stop, target
        return o

    def request(self, **kw):
        o = self.buy_order(**kw)
        return self.orders.create(o, self.risk_check(T, M, o["price"], o["stop"], o["target"]))

    def approve(self, rid):
        return self.orders.approve(rid, PIN, recheck=lambda o: self.risk_check(o["ticker"], o["market"], o["price"],
                                                                               o["stop"], o["target"]))

    def auto_fills(self, side=None):
        return [o for o in self.book.orders() if o.get("via") == "auto_mock" and (side is None or o["side"] == side)]

    def audit(self, folder="orders"):
        return [json.loads(line) for f in (self.tmp / folder).glob("*.jsonl")
                for line in f.read_text("utf-8").splitlines()]

    def blocked_reasons(self):
        return [e["reason"] for e in self.audit("orders")
                if e["event"] in ("order_request_blocked", "order_approval_blocked", "auto_order_blocked")]


@pytest.fixture
def env(tmp_path):
    return Env(tmp_path)


def _blocked(env, match):
    """가장 최근 차단 사유가 감사 로그에 남았는지."""
    reasons = env.blocked_reasons()
    assert reasons and match in reasons[-1], reasons


# ---------- 1. kill switch ----------
def test_kill_switch_approved_path(env):
    req = env.request()
    env.orders.set_kill_switch(True)
    assert env.orders.requests()[0]["status"] == "cancelled"          # 대기 요청 즉시 취소
    with pytest.raises(OrderBlocked, match="kill switch"):
        env.request()
    _blocked(env, "kill switch")
    with pytest.raises(OrderBlocked):
        env.approve(req["id"])
    with pytest.raises(OrderBlocked, match="PIN"):
        env.orders.set_kill_switch(False)                              # 끌 때 PIN 필요
    assert env.book.orders() == []


def test_kill_switch_auto_path(env):
    env.auto.set_enabled(True, PIN)
    env.orders.set_kill_switch(True)
    assert env.auto.run_once() == {"ran": False, "reason": "kill switch 켜짐"}
    with pytest.raises(OrderBlocked, match="kill switch"):          # 엔진을 거치지 않아도 주문 모듈이 막음
        env.orders.auto_fill(env.buy_order(), None, "s", "test")
    _blocked(env, "kill switch")
    env.auto.set_enabled(False)
    with pytest.raises(OrderBlocked, match="kill switch"):          # 켜진 상태로 자동 모드 재가동 불가
        env.auto.set_enabled(True, PIN)
    assert env.auto_fills() == []


# ---------- 2. 일일 손실 2% ----------
def test_daily_loss_approved_path(env):
    env.acct["day_loss_krw"] = 200_000                               # 정확히 2%
    with pytest.raises(OrderBlocked, match="일일"):
        env.request()
    _blocked(env, "일일")


def test_daily_loss_auto_path_blocks_buys_but_not_exits(env):
    env.auto.set_enabled(True, PIN)
    assert env.auto.run_once()["results"][0]["action"] == "buy"
    env.acct["day_loss_krw"] = 250_000
    env.prices.price = 95.0                                          # 손절가 아래 → 청산은 계속 돼야 함
    assert env.auto.run_once()["results"][0]["action"] == "sell"
    # 다음 날 새 신호가 와도 손실 한도면 매수 차단
    env.clock["t"] += timedelta(days=1)
    env.prices.today, env.prices.closes, env.prices.price = "2026-12-01", [95, 96, 97, 98, 99, 99, 101], 101.0
    r = env.auto.run_once()["results"][0]
    assert r["action"] == "blocked" and "일일" in r["detail"]
    assert len(env.auto_fills("buy")) == 1


# ---------- 3. 월간 손실 6% ----------
def test_monthly_loss_approved_path(env):
    env.acct["month_loss_krw"] = 600_000
    with pytest.raises(OrderBlocked, match="월간"):
        env.request()


def test_monthly_loss_auto_path_downgrades_and_locks_until_next_month(env):
    env.auto.set_enabled(True, PIN)
    env.acct["month_loss_krw"] = 600_000
    assert env.auto.run_once()["ran"] is False
    assert env.auto.settings()["enabled"] is False and "월간" in env.auto.settings()["downgraded"]["reason"]
    assert "자동매매를 멈췄어요" in env.pushes
    with pytest.raises(OrderBlocked, match="다음 달"):              # 같은 달에는 PIN으로도 다시 못 켬
        env.auto.set_enabled(True, PIN)
    assert env.auto_fills() == []
    env.acct["month_loss_krw"] = 0.0                                # 다음 달(실현 손실 초기화) → 다시 켤 수 있음
    env.auto.set_enabled(True, PIN)
    assert env.auto.settings()["enabled"] is True


def test_monthly_loss_unknown_account_blocks_enable(env):
    env.auto.account = lambda: (_ for _ in ()).throw(RuntimeError("시세 없음"))
    with pytest.raises(OrderBlocked, match="확인하지 못해"):
        env.auto.set_enabled(True, PIN)


# ---------- 4. 한도 재계산 ----------
def test_risk_recheck_approved_path(env):
    req = env.request(qty=5_000)
    env.acct["equity_krw"] = 1_000_000.0                             # 승인 사이에 계좌가 줄면 승인 시 재계산으로 차단
    with pytest.raises(OrderBlocked, match="한도"):
        env.approve(req["id"])
    assert env.orders.requests()[0]["status"] == "blocked" and env.book.orders() == []
    _blocked(env, "한도")


def test_risk_recheck_auto_path_ignores_engine_result(env):
    env.auto.set_enabled(True, PIN)
    big = env.buy_order(qty=20_000)
    forged = {**env.risk_check(T, M, 101.0, 96.0, 110.0), "qty": 50_000}   # 엔진이 잘못된 결과를 넘겨도
    with pytest.raises(OrderBlocked, match="한도 초과"):
        env.orders.auto_fill(big, forged, "s", "test")
    env.orders.risk_fn = None                                        # 재계산 수단이 없으면 매수하지 않음
    with pytest.raises(OrderBlocked, match="리스크를 다시 계산"):
        env.orders.auto_fill(env.buy_order(qty=1), forged, "s", "test")
    assert env.auto_fills() == []


# ---------- 5. 화이트리스트 ----------
def test_whitelist_approved_path(env):
    env.orders.update_settings([], 3)
    with pytest.raises(OrderBlocked, match="화이트리스트"):
        env.request()


def test_whitelist_auto_path(env):
    env.auto.set_enabled(True, PIN)
    env.orders.update_settings(["KR:000660"], 3)
    r = env.auto.run_once()["results"][0]
    assert r["action"] == "blocked" and "화이트리스트" in r["detail"]
    _blocked(env, "화이트리스트")
    assert env.auto_fills() == []


# ---------- 6. 주문 수 한도 ----------
def test_order_count_approved_path(env):
    env.orders.update_settings([f"{M}:{T}"], 1)
    env.approve(env.request(qty=1)["id"])
    with pytest.raises(OrderBlocked, match="횟수"):
        env.request(qty=1)


def test_order_count_auto_path_buys_only(env):
    env.auto.set_enabled(True, PIN)
    env.auto.update_settings(1, 60, 10)
    env.orders.auto_fill(env.buy_order(qty=1), None, "s", "t")
    with pytest.raises(OrderBlocked, match="자동 매수 횟수"):
        env.orders.auto_fill(env.buy_order(qty=1), None, "s", "t")
    sell = env.book.build(T, M, "x", "sell", 1, 101.0, 1.0)
    env.orders.auto_fill(sell, None, "s", "t")                       # 청산은 횟수 제한 밖
    assert [o["side"] for o in env.auto_fills()] == ["buy", "sell"]


# ---------- 7. 현재가 이탈 (±2%) ----------
def test_price_deviation_approved_path(env):
    assert MAX_PRICE_DEVIATION_PCT == 2.0
    with pytest.raises(OrderBlocked, match="현재가 이탈"):           # 직접 입력 가격 103.5 = +2.5%
        env.request(price=103.5, stop=98.0, target=112.0)
    req = env.request(price=102.5, stop=97.0, target=111.0)          # +1.5%는 허용
    env.prices.price = 99.0                                          # 승인 전에 현재가가 움직이면 (+3.5%)
    with pytest.raises(OrderBlocked, match="현재가 이탈"):
        env.approve(req["id"])
    assert env.book.orders() == []
    _blocked(env, "현재가 이탈")


def test_price_deviation_auto_path(env):
    env.auto.set_enabled(True, PIN)
    with pytest.raises(OrderBlocked, match="현재가 이탈"):
        env.orders.auto_fill(env.buy_order(price=98.0, stop=93.0, target=108.0), None, "s", "t")
    env.prices.price = 120.0                                         # 전일 종가 대비 이상치 → 엔진이 진입 안 함
    assert "이상치" in env.auto.run_once()["results"][0]["detail"]
    assert env.auto_fills() == []


def test_price_check_not_wired_blocks(env):
    env.orders.quote = None
    with pytest.raises(OrderBlocked, match="현재가 확인 수단"):
        env.request()


# ---------- 8. 중복 주문 ----------
def test_duplicate_approved_path(env):
    first = env.request()
    with pytest.raises(OrderBlocked, match="중복"):
        env.request()
    _blocked(env, "중복")
    env.orders.reject(first["id"])
    assert env.request()["status"] == "pending"                      # 거절 후에는 다시 요청 가능
    with pytest.raises(OrderBlocked):                                # 이미 처리된 요청은 두 번 승인 불가
        env.orders.approve(first["id"], PIN, recheck=lambda o: None)


def test_duplicate_auto_path(env):
    env.auto.set_enabled(True, PIN)
    assert env.auto.run_once()["results"][0]["action"] == "buy"
    assert env.auto.run_once()["results"][0]["action"] == "hold"     # 보유 중 재매수 없음
    env.prices.price = 112.0
    assert env.auto.run_once()["results"][0]["action"] == "sell"
    env.prices.price = 101.0
    assert env.auto.run_once()["results"][0]["action"] == "none"     # 같은 신호 봉은 한 번만
    assert len(env.auto_fills("buy")) == 1


# ---------- 9. 데이터 지연·연결 끊김 ----------
def test_data_delay_approved_path(env):
    req = env.request()
    env.prices.stale = True
    with pytest.raises(OrderBlocked, match="지연"):
        env.approve(req["id"])
    env.prices.stale, env.prices.down = False, True
    with pytest.raises(OrderBlocked, match="연결 끊김"):
        env.request()
    assert env.book.orders() == []


def test_data_delay_auto_path(env):
    env.auto.set_enabled(True, PIN)
    env.prices.stale = True
    assert env.auto.run_once()["results"][0]["action"] == "skip"
    env.prices.stale = False
    env.prices.today = "2026-11-27"                                  # 오늘 봉 없음
    assert "오늘 일봉" in env.auto.run_once()["results"][0]["detail"]
    env.prices.today, env.prices.down = "2026-11-30", True
    with pytest.raises(OrderBlocked, match="연결 끊김"):              # 주문 모듈 단독으로도 막음
        env.orders.auto_fill(env.buy_order(), None, "s", "t")
    assert env.auto_fills() == []


# ---------- 감사 로그 ----------
def test_every_block_is_audited(env):
    env.orders.update_settings([], 3)
    for fn in (env.request, lambda: env.orders.auto_fill(env.buy_order(), None, "s", "t")):
        with pytest.raises(OrderBlocked):
            fn()
    events = [e["event"] for e in env.audit("orders")]
    assert "order_request_blocked" in events and "auto_order_blocked" in events
    assert all(e.get("reason") and e.get("at") and e.get("mode") == "mock"
               for e in env.audit("orders") if e["event"].endswith("blocked"))
