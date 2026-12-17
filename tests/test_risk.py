"""리스크 점검·수량 계산 테스트 (CLAUDE.md 3절 한도)."""
import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import risk
from domains.stock.routes import register


def acc(**kw):
    base = dict(equity_krw=10_000_000, cash_krw=10_000_000, position_krw=0.0, holdings=0,
                holds_this=False, realized_today_krw=0.0, realized_month_krw=0.0)
    return risk.Account(**{**base, **kw})


def test_qty_from_one_percent_risk():
    # 허용 손실 10만원, 1주당 손실 2,000원 → 50주. 비중 10% = 100만원 / 50,000 = 20주 → 20주가 더 빡빡
    r = risk.size(acc(), entry=50_000, stop=48_000, target=55_000)
    q = {c["name"]: c["max_qty"] for c in r["checks"]}
    assert q["1회 최대 손실"] == 50 and q["종목 비중"] == 20
    assert r["qty"] == 20 and r["binding"] == "종목 비중" and r["ok"]
    assert r["rr"] == pytest.approx(2.5)
    assert r["expected_loss_krw"] == pytest.approx(40_000)


def test_risk_binds_when_stop_is_wide():
    r = risk.size(acc(), entry=10_000, stop=5_000, target=20_000)   # 1주 손실 5,000 → 20주, 비중 100주
    assert r["qty"] == 20 and r["binding"] == "1회 최대 손실"


def test_rr_below_min_blocks():
    r = risk.size(acc(), entry=100, stop=90, target=110)            # R:R 1.0
    assert r["qty"] == 0 and not r["ok"] and "R:R" in r["blocked"][0]


def test_costs_reduce_rr_and_qty():
    no_cost = risk.size(acc(), entry=10_000, stop=9_000, target=11_600)
    with_cost = risk.size(acc(), entry=10_000, stop=9_000, target=11_600, buy_cost_pct=0.5, sell_cost_pct=0.7)
    assert with_cost["rr"] < no_cost["rr"] and with_cost["loss_per_share_krw"] > 1000


def test_usd_converted_with_fx():
    r = risk.size(acc(), entry=100, stop=95, target=110, fx=1400)   # 1주 손실 7,000원 → 14주, 비중 7주
    q = {c["name"]: c["max_qty"] for c in r["checks"]}
    assert q["1회 최대 손실"] == 14 and q["종목 비중"] == 7 and r["qty"] == 7


def test_cash_floor_and_existing_position():
    r = risk.size(acc(cash_krw=2_300_000), entry=10_000, stop=9_500, target=11_000)
    assert {c["name"]: c["max_qty"] for c in r["checks"]}["현금 최소 비중"] == 30
    r2 = risk.size(acc(position_krw=900_000, holds_this=True), entry=10_000, stop=9_500, target=11_000)
    assert {c["name"]: c["max_qty"] for c in r2["checks"]}["종목 비중"] == 10


def test_holdings_daily_monthly_limits():
    assert not risk.size(acc(holdings=8), entry=100, stop=90, target=130)["ok"]
    assert risk.size(acc(holdings=8, holds_this=True), entry=100, stop=90, target=130)["ok"]
    assert "일일" in risk.size(acc(realized_today_krw=-200_000), entry=100, stop=90, target=130)["blocked"][0]
    assert "월간" in risk.size(acc(realized_month_krw=-600_000), entry=100, stop=90, target=130)["blocked"][0]


def test_bad_inputs():
    for args in [(100, 100, 120), (100, 110, 120), (100, 90, 100), (0, 0, 0)]:
        with pytest.raises(ValueError):
            risk.size(acc(), *args)


def test_check_qty_and_sector_unknown():
    r = risk.size(acc(), entry=50_000, stop=48_000, target=55_000)
    assert risk.check_qty(r, 20) == [] and "최대 20주" in risk.check_qty(r, 21)[0]
    assert r["sector"].startswith("확인 불가")


# ---- API ----
class Fake:
    px = {("005930", "KR"): 50_000.0, ("AAPL", "US"): 100.0, ("USDKRW", "FX"): 1400.0}

    def bars(self, t, m):
        c = self.px.get((t, m))
        return [] if c is None else [{"date": "2026-11-26", "open": c, "high": c, "low": c, "close": c, "volume": 1.0},
                                     {"date": "2026-11-27", "open": c, "high": c, "low": c, "close": c, "volume": 1.0}]

    def name(self, t, m):
        return t


@pytest.fixture
def c(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "j", orders_dir=tmp_path / "o")])
    cl = TestClient(app)
    cl.post("/api/login", json={"pin": "2468"})
    for t in ("005930", "AAPL"):
        cl.post("/api/watchlist", json={"ticker": t})
    return cl


def test_api_size_and_preview(c):
    r = c.post("/api/risk/size", json={"ticker": "005930", "market": "KR", "stop": 48_000, "target": 55_000}).json()
    assert r["qty"] == 20 and r["entry"] == 50_000 and r["price_source"]
    us = c.post("/api/risk/size", json={"ticker": "AAPL", "market": "US", "stop": 95, "target": 110}).json()
    assert us["qty"] == 7 and us["fx"] == 1400
    bad = c.post("/api/risk/size", json={"ticker": "005930", "market": "KR", "stop": 51_000, "target": 55_000})
    assert bad.status_code == 400

    pv = c.post("/api/orders/preview", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 25,
                                             "stop": 48_000, "target": 55_000}).json()
    assert pv["risk"]["qty"] == 20 and "최대 20주" in pv["warnings"][0]
    nostop = c.post("/api/orders/preview", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 1}).json()
    assert nostop["risk"] is None and "손절가" in nostop["warnings"][0]
    rec = c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 20,
                                      "stop": 48_000, "target": 55_000}).json()
    assert rec["stop"] == 48_000 and rec["target"] == 55_000


def test_unrealized_drop_counts_toward_loss_limits():
    """평가손실 포함 (2026-11-30): 시작 평가액 대비 줄어든 만큼과 실현 손실 중 큰 값."""
    # 실현 손실 0이지만 오늘 시작 10,000,000 → 지금 9,790,000 (-2.1%) → 일일 한도
    a = acc(equity_krw=9_790_000, cash_krw=9_790_000, day_start_equity_krw=10_000_000)
    r = risk.size(a, entry=100, stop=90, target=130)
    assert not r["ok"] and "일일" in r["blocked"][0] and "실현+평가" in r["blocked"][0]
    assert r["loss_detail"]["day"]["equity_drop_krw"] == 210_000
    # 이번 달 시작 대비 -6% → 월간 한도
    a = acc(equity_krw=9_400_000, cash_krw=9_400_000, month_start_equity_krw=10_000_000)
    assert any("월간" in b for b in risk.size(a, entry=100, stop=90, target=130)["blocked"])
    # 오르면 손실 아님, 시작 평가액을 모르면 실현 손실만
    a = acc(day_start_equity_krw=9_000_000)
    assert risk.size(a, entry=100, stop=90, target=130)["ok"]
    assert risk.losses(acc())["day"]["basis"].startswith("실현만")


def test_start_equity_uses_prior_close():
    from domains.stock import mock
    orders = [{"ticker": "A", "market": "KR", "name": "A", "side": "buy", "qty": 10, "price": 100.0, "fx": 1.0,
               "cost_local": 0.0, "at": "2026-11-27T09:10:00+09:00"},
              {"ticker": "B", "market": "KR", "name": "B", "side": "buy", "qty": 5, "price": 100.0, "fx": 1.0,
               "cost_local": 0.0, "at": "2026-11-30T09:10:00+09:00"}]          # 오늘 산 B는 시작 평가에 없음
    eq = mock.start_equity(orders, 10_000, "2026-11-30", lambda t, m, c: 90.0, 1.0)
    assert eq == 10_000 - 1_000 + 900
    assert mock.start_equity(orders, 10_000, "2026-11-30", lambda t, m, c: None, 1.0) is None
