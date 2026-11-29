"""3단계 테스트: 모의 주문 계산, 경고, 취소, 감사 로그, API. 실제 주문 경로는 없다."""
import json

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import mock
from domains.stock.routes import register


def o(ticker, side, qty, price, market="KR", fx=1.0, cost=0.0, voided=False):
    return {"ticker": ticker, "market": market, "name": ticker, "side": side, "qty": qty,
            "price": price, "fx": fx, "cost_local": cost, "voided": voided}


def test_ledger_average_cost_and_realized():
    led = mock.ledger([o("A", "buy", 10, 100), o("A", "buy", 10, 200), o("A", "sell", 5, 300)], 10_000)
    p = led["positions"][("A", "KR")]
    assert p["qty"] == 15 and p["cost_krw"] == pytest.approx(2250)        # 평균 150원 × 15
    assert led["realized_krw"] == pytest.approx(5 * (300 - 150))
    assert led["cash_krw"] == pytest.approx(10_000 - 3000 + 1500)


def test_ledger_costs_fx_and_voided():
    led = mock.ledger([o("AAPL", "buy", 2, 100, "US", fx=1400, cost=1), o("X", "buy", 1, 5, voided=True)], 1_000_000)
    p = led["positions"][("AAPL", "US")]
    assert led["cash_krw"] == pytest.approx(1_000_000 - (200 + 1) * 1400)
    assert p["cost_local"] == pytest.approx(201) and ("X", "KR") not in led["positions"]
    assert led["costs_krw"] == pytest.approx(1400)


def test_ledger_blocks_short_and_margin():
    with pytest.raises(mock.OrderError):
        mock.ledger([o("A", "sell", 1, 100)], 1000)
    with pytest.raises(mock.OrderError):
        mock.ledger([o("A", "buy", 11, 100)], 1000)


def test_costs_rates():
    rates = {"fee_pct_kr": 0.1, "tax_pct_kr_sell": 0.2, "fee_pct_us": 0.25}
    assert mock.costs("KR", "buy", 10_000, rates) == pytest.approx(10)
    assert mock.costs("KR", "sell", 10_000, rates) == pytest.approx(30)
    assert mock.costs("US", "sell", 1000, rates) == pytest.approx(2.5)
    assert mock.costs("KR", "sell", 10_000, {}) == 0


def test_snapshot_weights_and_unpriced():
    led = mock.ledger([o("A", "buy", 10, 100)], 10_000)
    snap = mock.snapshot(led, {("A", "KR"): 120}, 1.0)
    assert snap["equity_krw"] == pytest.approx(9000 + 1200)
    assert snap["rows"][0]["pnl_krw"] == pytest.approx(200) and snap["rows"][0]["weight_pct"] == pytest.approx(1200 / 10200 * 100)
    none = mock.snapshot(led, {("A", "KR"): None}, 1.0)
    assert none["equity_krw"] is None and none["unpriced"] == ["A"]


# ---- API ----
def bars(c):
    return [{"date": "2026-11-26", "open": c, "high": c, "low": c, "close": c, "volume": 1.0},
            {"date": "2026-11-27", "open": c, "high": c, "low": c, "close": c, "volume": 1.0}]


class Fake:
    def __init__(self):
        self.px = {("005930", "KR"): 50_000.0, ("AAPL", "US"): 100.0, ("USDKRW", "FX"): 1400.0}
        self.fx_fail = False

    def bars(self, t, m):
        if m == "FX" and self.fx_fail:
            raise ConnectionError("fx down")
        return bars(self.px[(t, m)]) if (t, m) in self.px else []

    def name(self, t, m):
        return {"005930": "삼성전자", "AAPL": "Apple"}.get(t)


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    fake = Fake()
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=fake, cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal", orders_dir=tmp_path / "orders")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    for t in ("005930", "AAPL"):
        assert c.post("/api/watchlist", json={"ticker": t}).status_code == 200
    return c, fake, tmp_path


def test_preview_warns_and_does_not_save(env):
    c, *_ = env
    r = c.post("/api/orders/preview", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 30})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["order"]["price"] == 50_000 and d["total_krw"] == 1_500_000
    assert any("한도 10%" in w for w in d["warnings"])               # 150만/1000만 = 15%
    assert c.get("/api/orders").json()["orders"] == []


def test_record_us_order_with_fx_and_portfolio(env):
    c, fake, tmp = env
    r = c.post("/api/orders", json={"ticker": "AAPL", "market": "US", "side": "buy", "qty": 5, "memo": "테스트"})
    assert r.status_code == 200, r.text
    order = r.json()
    assert order["fx"] == 1400 and order["mock"] is True and order["fx_source"]
    fake.px[("AAPL", "US")] = 110.0
    c.app.state.prices.clock = lambda: 4e9                         # 캐시 만료
    pf = c.get("/api/orders").json()["portfolio"]
    row = pf["rows"][0]
    assert row["qty"] == 5 and row["pnl_krw"] == pytest.approx(5 * 10 * 1400)
    assert pf["cash_krw"] == pytest.approx(10_000_000 - 5 * 100 * 1400)
    log = list((tmp / "orders").glob("*.jsonl"))[0].read_text(encoding="utf-8").splitlines()
    assert json.loads(log[0])["event"] == "mock_order_recorded"


def test_us_order_blocked_without_fx(env):
    c, fake, _ = env
    fake.fx_fail = True
    r = c.post("/api/orders", json={"ticker": "AAPL", "market": "US", "side": "buy", "qty": 1})
    assert r.status_code == 400 and "환율" in r.json()["detail"]


def test_sell_more_than_held_and_void_rules(env):
    c, *_ = env
    assert c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": 1}).status_code == 400
    b = c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 10, "price": 49_000}).json()
    assert b["price_source"] == "직접 입력"
    s = c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": 10}).json()
    # 매수를 먼저 취소하면 매도가 보유보다 많아져서 막힘
    assert c.post(f"/api/orders/{b['id']}/void").status_code == 400
    assert c.post(f"/api/orders/{s['id']}/void").json()["voided"] is True
    assert c.post(f"/api/orders/{b['id']}/void").json()["voided"] is True
    assert c.get("/api/orders").json()["portfolio"]["rows"] == []
    assert c.post("/api/orders/nope/void").status_code == 404


def test_mock_settings(env):
    c, *_ = env
    body = {"mock_capital_krw": 5_000_000, "fee_pct_kr": 0.015, "tax_pct_kr_sell": 0.2, "fee_pct_us": 0.1}
    assert c.put("/api/settings/mock", json=body).json()["fee_pct_kr"] == 0.015
    c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 60})   # 300만
    bad = {**body, "mock_capital_krw": 1_000_000}
    assert c.put("/api/settings/mock", json=bad).status_code == 400        # 기존 기록과 안 맞음
    assert c.get("/api/settings").json()["mock_capital_krw"] == 5_000_000
    assert c.put("/api/settings/mock", json={**body, "fee_pct_kr": 9}).status_code == 422


def test_no_real_order_code():
    """모의 주문 모듈에는 네트워크·주문 API 호출 코드가 없어야 한다."""
    import inspect
    src = inspect.getsource(mock)
    for word in ("requests", "httpx", "urllib", "/orders", "tossinvest"):
        assert word not in src
