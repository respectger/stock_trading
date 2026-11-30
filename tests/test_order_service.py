"""승인 주문 모듈 테스트 (모의 모드). 실제 주문 전송 경로가 없는지도 확인한다."""
import inspect
import json
from datetime import datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import order_service as osvc
from domains.stock.market import KST
from domains.stock.routes import register


class Fake:
    px = {("005930", "KR"): 50_000.0, ("AAPL", "US"): 100.0, ("USDKRW", "FX"): 1400.0}

    def bars(self, t, m):
        c = self.px.get((t, m))
        return [] if c is None else [{"date": "2026-11-26", "open": c, "high": c, "low": c, "close": c, "volume": 1.0},
                                     {"date": "2026-11-27", "open": c, "high": c, "low": c, "close": c, "volume": 1.0}]

    def name(self, t, m):
        return t


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "j", orders_dir=tmp_path / "o")])
    clock = {"t": datetime(2026, 11, 30, 10, 0, tzinfo=KST)}
    app.state.order_service.now = lambda: clock["t"]
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    for t in ("005930", "AAPL"):
        c.post("/api/watchlist", json={"ticker": t})
    return c, clock, tmp_path


BUY = {"ticker": "005930", "market": "KR", "side": "buy", "qty": 20, "stop": 48_000, "target": 55_000}


def allow(c, *names, n=3):
    assert c.put("/api/order-settings", json={"whitelist": list(names), "max_orders_per_day": n}).status_code == 200


def test_full_flow_request_approve_fill(env):
    c, _, tmp = env
    allow(c, "KR:005930")
    r = c.post("/api/order-requests", json=BUY)
    assert r.status_code == 200, r.text
    req = r.json()
    assert req["status"] == "pending" and req["mode"] == "mock" and req["risk"]["qty"] == 20
    assert c.post(f"/api/order-requests/{req['id']}/approve", json={"pin": "0000"}).status_code == 400
    ok = c.post(f"/api/order-requests/{req['id']}/approve", json={"pin": "2468"}).json()
    assert ok["status"] == "filled_mock" and ok["mock_order_id"]
    orders = c.get("/api/orders").json()["orders"]
    assert orders[0]["via"] == "approved_order" and orders[0]["request_id"] == req["id"]
    # 두 번 승인 불가
    assert c.post(f"/api/order-requests/{req['id']}/approve", json={"pin": "2468"}).status_code == 400
    events = [json.loads(l)["event"] for f in (tmp / "o").glob("*.jsonl") for l in f.read_text(encoding="utf-8").splitlines()]
    for e in ("order_settings_changed", "order_requested", "order_approve_failed_pin", "order_approved_filled_mock"):
        assert e in events


def test_blocks_whitelist_risk_and_missing_stop(env):
    c, *_ = env
    assert "화이트리스트" in c.post("/api/order-requests", json=BUY).json()["detail"]
    allow(c, "KR:005930")
    assert "한도 초과" in c.post("/api/order-requests", json={**BUY, "qty": 21}).json()["detail"]
    no_stop = {k: v for k, v in BUY.items() if k not in ("stop", "target")}
    assert "손절가" in c.post("/api/order-requests", json=no_stop).json()["detail"]
    assert "R:R" in c.post("/api/order-requests", json={**BUY, "target": 50_500}).json()["detail"]


def test_daily_limit_and_expiry(env):
    c, clock, _ = env
    allow(c, "KR:005930", "US:AAPL", n=1)
    a = c.post("/api/order-requests", json={**BUY, "qty": 5}).json()
    b = c.post("/api/order-requests", json={"ticker": "AAPL", "market": "US", "side": "buy", "qty": 1,
                                            "stop": 95, "target": 110}).json()
    assert c.post(f"/api/order-requests/{a['id']}/approve", json={"pin": "2468"}).status_code == 200
    r = c.post(f"/api/order-requests/{b['id']}/approve", json={"pin": "2468"})
    assert r.status_code == 400 and "횟수" in r.json()["detail"]
    assert "횟수" in c.post("/api/order-requests", json={**BUY, "qty": 5}).json()["detail"]
    clock["t"] += timedelta(days=1)
    d = c.post("/api/order-requests", json={**BUY, "qty": 5}).json()
    clock["t"] += timedelta(minutes=6)
    r = c.post(f"/api/order-requests/{d['id']}/approve", json={"pin": "2468"})
    assert r.status_code == 400 and "만료" in r.json()["detail"]


def test_kill_switch(env):
    c, *_ = env
    allow(c, "KR:005930")
    pending = c.post("/api/order-requests", json=BUY).json()
    assert c.post("/api/kill-switch", json={"on": True}).json()["kill_switch"] is True
    assert c.get("/api/order-requests").json()["requests"][0]["status"] == "cancelled"
    assert "kill switch" in c.post("/api/order-requests", json=BUY).json()["detail"]
    assert c.post("/api/kill-switch", json={"on": False, "pin": "1111"}).status_code == 400   # 끌 때 PIN
    assert c.post("/api/kill-switch", json={"on": False, "pin": "2468"}).json()["kill_switch"] is False
    assert c.post(f"/api/order-requests/{pending['id']}/approve", json={"pin": "2468"}).status_code == 400


def test_sell_flow_and_reject(env):
    c, *_ = env
    allow(c, "KR:005930")
    assert c.post("/api/order-requests", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": 1}).status_code == 400
    buy = c.post("/api/order-requests", json=BUY).json()
    c.post(f"/api/order-requests/{buy['id']}/approve", json={"pin": "2468"})
    sell = c.post("/api/order-requests", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": 5}).json()
    assert sell["status"] == "pending"
    assert c.post(f"/api/order-requests/{sell['id']}/reject").json()["status"] == "rejected"


def test_settings_validation(env):
    c, *_ = env
    assert c.put("/api/order-settings", json={"whitelist": ["005930"], "max_orders_per_day": 3}).status_code == 400
    assert c.put("/api/order-settings", json={"whitelist": [], "max_orders_per_day": 99}).status_code == 400
    assert c.get("/api/order-requests").json()["settings"]["mode"] == "mock"


def test_no_live_order_path_in_source():
    src = inspect.getsource(osvc)
    for word in ("import requests", "httpx", "urllib", "toss_client", "TossReadClient", "/api/v1/orders", "http://", "https://"):
        assert word not in src
    assert osvc.MODE == "mock"
