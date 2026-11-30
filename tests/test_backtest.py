"""조건 백테스트 테스트: 앱 판정과 같은지, 미래 데이터를 안 쓰는지, 체결·비용 규칙."""
import random
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import backtest as bt
from domains.stock import conditions as cond
from domains.stock.routes import register


def rand_bars(n=400, seed=1, start=100.0):
    rnd = random.Random(seed)
    bars, c = [], start
    d = date(2020, 1, 1)
    for i in range(n):
        o = c * (1 + rnd.uniform(-0.02, 0.02))
        c = max(1.0, o * (1 + rnd.uniform(-0.04, 0.04)))
        bars.append({"date": (d + timedelta(days=i)).isoformat(), "open": o, "high": max(o, c) * 1.01,
                     "low": min(o, c) * 0.99, "close": c, "volume": rnd.uniform(1e5, 5e5)})
    return bars


def bar(day, o, h, l, c):
    return {"date": (date(2024, 1, 1) + timedelta(days=day)).isoformat(), "open": o, "high": h, "low": l,
            "close": c, "volume": 1.0}


RULES = [
    {"type": "price_above", "value": 100.0, "n": None}, {"type": "price_below", "value": 90.0, "n": None},
    {"type": "change_above", "value": 2.0, "n": None}, {"type": "change_below", "value": -2.0, "n": None},
    {"type": "ma_cross_up", "value": None, "n": 20}, {"type": "ma_cross_down", "value": None, "n": 5},
    {"type": "volume_spike", "value": 1.5, "n": 10}, {"type": "rsi_below", "value": 35.0, "n": None},
    {"type": "rsi_above", "value": 65.0, "n": None}, {"type": "ma_above", "value": None, "n": 30},
    {"conds": [{"type": "ma_above", "value": None, "n": 60}, {"type": "ma_cross_up", "value": None, "n": 20}]},
    {"conds": [{"type": "ma_above", "value": None, "n": 120}, {"type": "rsi_below", "value": 45.0, "n": None}]},
]


@pytest.mark.parametrize("rule", RULES, ids=lambda r: r.get("type") or "group")
def test_statuses_match_live_evaluation(rule):
    # 각 날짜의 판정이 '그날까지 데이터만으로' 앱이 내린 판정과 같아야 한다 (= 미래 데이터 안 씀)
    bars = rand_bars(160, seed=7)
    st = bt.statuses(rule, bars, "KRW")
    for i in range(len(bars)):
        assert st[i] == cond.evaluate(rule, bars[:i + 1], "KRW")["status"], i


def test_future_bars_do_not_change_past_trades():
    bars = rand_bars(400, seed=3)
    rule = {"type": "rsi_below", "value": 40.0, "n": None}
    kw = dict(stop_pct=5, target_pct=8, max_days=10, fee_pct=0.015, sell_tax_pct=0.18, slip_pct=0.1)
    cut = 250
    a = bt.simulate(bars[:cut], bt.entry_signals(bt.statuses(rule, bars[:cut], "KRW")), 0, cut, **kw)["trades"]
    changed = bars[:cut] + [{**b, "close": b["close"] * 3, "high": b["high"] * 3} for b in bars[cut:]]
    b = bt.simulate(changed, bt.entry_signals(bt.statuses(rule, changed, "KRW")), 0, len(changed), **kw)["trades"]
    done = [t for t in a if t["reason"] != "기간 끝 (보유 중)"]
    assert done and b[:len(done)] == done


def test_entry_next_open_target_and_costs():
    bars = [bar(0, 10, 10, 10, 10), bar(1, 10, 10, 10, 10), bar(2, 100, 101, 99, 100),
            bar(3, 101, 112, 100, 111), bar(4, 111, 111, 111, 111)]
    sig = [False, False, True, False, False]                  # 2일 종가 신호
    r = bt.simulate(bars, sig, 0, 5, stop_pct=5, target_pct=10, max_days=20,
                    fee_pct=0.1, sell_tax_pct=0.2, slip_pct=0.5)
    t, = r["trades"]
    assert t["entry_date"] == bars[3]["date"]                 # 다음 날 시가 진입
    assert t["entry"] == pytest.approx(101 * 1.005)
    assert t["reason"] == "목표" and t["exit"] == pytest.approx(101 * 1.1 * 0.995)
    expect = (101 * 1.1 * 0.995 * (1 - 0.001 - 0.002)) / (101 * 1.005 * 1.001) - 1
    assert t["return_pct"] == pytest.approx(expect * 100)


def test_same_day_stop_and_target_counts_as_stop():
    bars = [bar(0, 100, 100, 100, 100), bar(1, 100, 120, 80, 100), bar(2, 100, 100, 100, 100)]
    r = bt.simulate(bars, [True, False, False], 0, 3, stop_pct=5, target_pct=10, max_days=20,
                    fee_pct=0, sell_tax_pct=0, slip_pct=0)
    assert r["trades"][0]["reason"] == "손절" and r["trades"][0]["return_pct"] == pytest.approx(-5)


def test_gap_down_exits_at_open_and_time_stop():
    bars = [bar(0, 100, 100, 100, 100), bar(1, 100, 101, 99, 100), bar(2, 90, 91, 89, 90)]
    r = bt.simulate(bars, [True, False, False], 0, 3, stop_pct=5, target_pct=10, max_days=20,
                    fee_pct=0, sell_tax_pct=0, slip_pct=0)
    assert r["trades"][0]["reason"] == "손절(갭)" and r["trades"][0]["return_pct"] == pytest.approx(-10)
    flat = [bar(i, 100, 100.5, 99.5, 100) for i in range(6)]
    r = bt.simulate(flat, [True] + [False] * 5, 0, 6, stop_pct=5, target_pct=10, max_days=3,
                    fee_pct=0, sell_tax_pct=0, slip_pct=0)
    assert r["trades"][0]["reason"] == "보유기간 만료" and r["trades"][0]["days"] == 3


def test_metrics_mdd_and_verdict_default_no_trade():
    curve = [("2024-01-01", 1.0), ("2024-01-02", 1.2), ("2024-01-03", 0.9), ("2024-01-04", 1.1)]
    m = bt.metrics({"curve": curve, "trades": [], "in_market_days": 0})
    assert m["mdd_pct"] == pytest.approx(-25) and m["total_return_pct"] == pytest.approx(10)
    res = bt.run({"type": "ma_cross_up", "value": None, "n": 20}, rand_bars(300, seed=5), "KRW",
                 stop_pct=5, target_pct=10, max_days=20, fee_pct=0.015, sell_tax_pct=0.18, slip_pct=0.1, warmup=21)
    assert res["verdict"]["level"] in ("weak", "ok") and len(res["grid"]) == 9
    assert set(res["metrics"]) == {"full", "in_sample", "out_sample", "buy_hold"}
    if res["metrics"]["full"]["trades"] < bt.MIN_TRADES:
        assert res["verdict"]["level"] == "weak"
    with pytest.raises(ValueError):
        bt.run(RULES[0], rand_bars(50), "KRW", stop_pct=5, target_pct=10, max_days=5,
               fee_pct=0, sell_tax_pct=0, slip_pct=0)


class Fake:
    def bars(self, t, m, days=270):
        return rand_bars(min(days, 1200), seed=11, start=50_000)

    def name(self, t, m):
        return "삼성전자"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports")])
    c = TestClient(app)
    assert c.post("/api/backtest", json={"ticker": "005930", "type": "rsi_below", "value": 30}).status_code == 401
    c.post("/api/login", json={"pin": "2468"})
    return c, tmp_path


def test_backtest_api(client):
    c, tmp = client
    r = c.post("/api/backtest", json={"ticker": "005930", "market": "KR", "type": "rsi_below", "value": 35,
                                      "stop_pct": 5, "target_pct": 10, "max_days": 15, "years": 3})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["name"] == "삼성전자" and d["rule_text"] == "RSI(14) ≤ 35"
    assert d["data"]["bars"] == 3 * 365 + 10 and d["data"]["source"].startswith("FinanceDataReader")
    assert "미래를 보장하지 않아요" in d["disclaimer"] and any("수수료" in x for x in d["limits"])
    assert (tmp / "reports" / f"{d['id']}.json").exists()
    assert c.get("/api/backtests").json()["reports"][0]["id"] == d["id"]
    assert c.get(f"/api/backtests/{d['id']}").json()["metrics"] == d["metrics"]
    assert c.get("/api/backtests/../../etc").status_code == 404
    assert c.post("/api/backtest", json={"ticker": "005930", "type": "nope"}).status_code == 400
    assert c.post("/api/backtest", json={"ticker": "005930", "type": "rsi_below", "value": 30,
                                         "stop_pct": 0}).status_code == 422
