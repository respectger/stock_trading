"""2단계 테스트: 지표, 조건 판정, 신호 기록, API. 네트워크 없이 돈다."""
import json

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import conditions as cond
from domains.stock.indicators import rsi, sma
from domains.stock.routes import register


def bars_from(closes, volumes=None):
    volumes = volumes or [1000.0] * len(closes)
    return [{"date": f"2026-{9 + i // 28:02d}-{1 + i % 28:02d}", "open": c, "high": c, "low": c,
             "close": float(c), "volume": float(v)} for i, (c, v) in enumerate(zip(closes, volumes))]


# ---- 지표 ----
def test_sma_and_rsi():
    assert sma([1, 2, 3, 4], 2) == 3.5 and sma([1, 2], 3) is None
    assert rsi(list(range(1, 20))) == 100.0           # 계속 오르면 100
    assert rsi(list(range(20, 1, -1))) == 0.0          # 계속 내리면 0
    assert rsi([10] * 14) is None                      # 15개 미만은 계산 안 함
    # 알려진 예시(Wilder 원 예제와 같은 방식) 대략 범위 확인
    closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08,
              45.89, 46.03, 45.61, 46.28, 46.28]
    assert 70.0 < rsi(closes) < 70.8


# ---- 조건 입력 확인 ----
def test_validate():
    assert cond.validate("ma_cross_up", None, None) == (None, 20)
    assert cond.validate("price_above", 100, 5) == (100, None)
    for args in [("price_above", None, None), ("price_below", -1, None), ("rsi_below", 120, None),
                 ("volume_spike", 1, None), ("ma_cross_up", None, 500), ("nope", 1, None)]:
        with pytest.raises(ValueError):
            cond.validate(*args)


# ---- 조건 판정 ----
def test_price_and_change():
    b = bars_from([100, 110])
    assert cond.evaluate({"type": "price_above", "value": 110}, b, "KRW")["status"] == "met"
    assert cond.evaluate({"type": "price_below", "value": 105}, b, "KRW")["status"] == "not_met"
    assert cond.evaluate({"type": "change_above", "value": 5}, b, "KRW")["status"] == "met"
    assert cond.evaluate({"type": "change_below", "value": -5}, b, "KRW")["status"] == "not_met"
    assert cond.evaluate({"type": "change_above", "value": 5}, b[:1], "KRW")["status"] == "no_data"
    assert cond.evaluate({"type": "price_above", "value": 1}, [], "KRW")["status"] == "no_data"


def test_ma_cross():
    down_then_up = [100] * 5 + [90, 120]   # 3일 평균 기준: 전일 90 < 평균, 오늘 120 > 평균
    r = cond.evaluate({"type": "ma_cross_up", "n": 3}, bars_from(down_then_up), "KRW")
    assert r["status"] == "met"
    still_above = [100] * 5 + [120, 125]
    assert cond.evaluate({"type": "ma_cross_up", "n": 3}, bars_from(still_above), "KRW")["status"] == "not_met"
    up_then_down = [100] * 5 + [110, 80]
    assert cond.evaluate({"type": "ma_cross_down", "n": 3}, bars_from(up_then_down), "KRW")["status"] == "met"
    assert cond.evaluate({"type": "ma_cross_up", "n": 20}, bars_from([1] * 10), "KRW")["status"] == "no_data"


def test_volume_spike_and_rsi():
    b = bars_from([100] * 21, [1000.0] * 20 + [3500.0])
    assert cond.evaluate({"type": "volume_spike", "value": 3, "n": 20}, b, "KRW")["status"] == "met"
    assert cond.evaluate({"type": "volume_spike", "value": 4, "n": 20}, b, "KRW")["status"] == "not_met"
    assert cond.evaluate({"type": "volume_spike", "value": 2, "n": 20}, b[:10], "KRW")["status"] == "no_data"
    falling = bars_from(list(range(130, 100, -1)))
    assert cond.evaluate({"type": "rsi_below", "value": 30}, falling, "USD")["status"] == "met"
    assert "RSI(14)" in cond.evaluate({"type": "rsi_above", "value": 70}, falling, "USD")["detail"]


# ---- API와 기록 ----
class Fake:
    def __init__(self):
        self.closes = [100.0] * 30

    def bars(self, ticker, market):
        return bars_from(self.closes)

    def name(self, ticker, market):
        return "테스트전자"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    fake = Fake()
    clock = {"t": 1_000_000.0}
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=fake, cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal", orders_dir=tmp_path / "orders")])
    app.state.prices.clock = lambda: clock["t"]
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    assert c.post("/api/watchlist", json={"ticker": "005930"}).status_code == 200
    return c, fake, clock, tmp_path


def test_rule_crud_and_validation(env):
    c, *_ = env
    assert c.post("/api/signals/rules", json={"ticker": "000660", "market": "KR", "type": "price_above",
                                              "value": 1}).status_code == 400   # 관심종목 아님
    assert c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "rsi_below",
                                              "value": 200}).status_code == 400
    r = c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "ma_cross_up"}).json()
    assert r["n"] == 20 and r["enabled"]
    d = c.get("/api/signals").json()
    assert len(d["rules"]) == 1 and d["rules"][0]["text"].startswith("종가가 20일")
    assert "price_above" in d["types"] and d["stocks"][0]["name"] == "테스트전자"
    assert c.patch(f"/api/signals/rules/{r['id']}", json={"enabled": False}).json()["enabled"] is False
    assert c.get("/api/signals").json()["rules"][0]["status"] == "off"
    assert c.delete(f"/api/signals/rules/{r['id']}").status_code == 200
    assert c.delete(f"/api/signals/rules/{r['id']}").status_code == 404


def test_signal_logged_once_per_transition(env):
    c, fake, clock, tmp = env
    c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "price_above", "value": 105})
    assert c.get("/api/signals").json()["events"] == []          # 100 < 105: 미충족

    fake.closes = [100.0] * 29 + [106.0]
    clock["t"] += 10_000                                           # 캐시 만료
    d = c.get("/api/signals").json()
    assert d["rules"][0]["status"] == "met" and len(d["events"]) == 1
    ev = d["events"][0]
    assert ev["note"].startswith("사용자 조건") and ev["source"] and ev["fetched_at"] and ev["bar_date"]

    clock["t"] += 10_000
    assert len(c.get("/api/signals").json()["events"]) == 1       # 계속 충족: 중복 기록 안 함
    assert c.get("/api/watchlist").json()["items"][0]["signals_met"] == 1

    # 같은 날짜 봉에서 내려갔다가 다시 올라와도 한 번만
    fake.closes = [100.0] * 29 + [101.0]; clock["t"] += 10_000; c.get("/api/signals")
    fake.closes = [100.0] * 29 + [107.0]; clock["t"] += 10_000
    assert len(c.get("/api/signals").json()["events"]) == 1

    # journal/signals/날짜.jsonl 에도 남는다
    files = list((tmp / "journal").glob("*.jsonl"))
    assert len(files) == 1
    lines = files[0].read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1 and json.loads(lines[0])["rule"].startswith("현재가 ≥")


def test_detail_shows_rules_and_delete_stock_removes_rules(env):
    c, *_ = env
    c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "price_below", "value": 200})
    det = c.get("/api/stocks/KR/005930").json()
    assert len(det["rules"]) == 1 and det["rules"][0]["status"] == "met"
    assert c.delete("/api/watchlist/KR/005930").json()["rules_removed"] == 1
    d = c.get("/api/signals").json()
    assert d["rules"] == [] and len(d["events"]) == 1             # 기록은 남는다
