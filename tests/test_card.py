"""신호 카드 강화 테스트: ATR, 카드 계산(손절·목표·R:R·반증), 조건 묶음, 신호 기록에 카드 포함."""
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import card as card_mod
from domains.stock import conditions as cond
from domains.stock.indicators import atr, sma_series
from domains.stock.routes import register


def trend(n=120, start=100.0, step=0.003, rng=2.0, last=None):
    d0, out, p = date(2026, 5, 1), [], start
    for i in range(n):
        p *= 1 + step + (0.01 if i % 2 else -0.01)
        out.append({"date": (d0 + timedelta(days=i)).isoformat(), "open": p, "high": p + rng / 2,
                    "low": p - rng / 2, "close": p, "volume": 1000.0})
    if last is not None:
        out[-1].update(close=last, high=max(out[-1]["high"], last), low=min(out[-1]["low"], last))
    return out


def test_atr_and_sma_series():
    b = [{"date": str(i), "high": 11.0, "low": 9.0, "close": 10.0} for i in range(20)]
    assert atr(b, 14) == pytest.approx(2.0)
    assert atr(b[:10], 14) is None
    assert atr([{**x, "high": None} for x in b], 14) is None      # 고가 없으면 추정 안 함
    assert sma_series([1, 2, 3, 4], 2) == [None, 1.5, 2.5, 3.5]


def test_card_basic_fields_and_rr():
    b = trend()
    c = card_mod.build(b, "KRW", "swing", buy_cost_pct=0.015, sell_cost_pct=0.2)
    a = c["atr"]
    assert c["ok"] and c["entry"] == b[-1]["close"]
    assert c["stop"] == pytest.approx(c["entry"] - 2 * a)
    assert c["entry_low"] < c["entry"] < c["entry_high"]
    assert c["stop"] < c["entry"] < c["target"] and c["falsify"] and c["data_limits"]
    assert c["rr"] == pytest.approx(card_mod.rr_after_costs(c["entry"], c["stop"], c["target"], 0.015, 0.2))
    assert c["decision"] == "후보" and c["confidence"] == "낮음"         # 조건 1개 → 낮음
    short = card_mod.build(b, "KRW", "short")
    assert short["stop"] == pytest.approx(short["entry"] - 1.5 * short["atr"]) and "저가" in short["falsify"]


def test_card_resistance_cuts_target_and_rr_below_min_is_no_trade():
    b = trend(step=0.0)
    peak = b[-1]["close"] + 2.2 * card_mod.atr(b, 14)        # 2R 목표 안쪽, 1×ATR보다 먼 저항
    b[-30]["high"] = peak
    c = card_mod.build(b, "KRW", "swing")
    assert c["target"] == pytest.approx(peak) and "저항" in c["target_basis"]
    assert c["rr"] < 1.5 and c["decision"] == "매매 안 함" and "R:R" in c["reasons"][0]


def test_card_near_resistance_keeps_target_and_mentions_breakout():
    b = trend(step=0.0)
    a = card_mod.atr(b, 14)
    b[-30]["high"] = b[-1]["close"] + 0.5 * a
    c = card_mod.build(b, "KRW", "swing")
    assert c["target"] == pytest.approx(c["entry"] + 4 * c["atr"]) and "넘지 못하면" in c["falsify"]


def test_card_medium_confidence_needs_group_trend_and_rr():
    c = card_mod.build(trend(step=0.004), "KRW", "swing", conditions=2)
    assert c["confidence"] == "중간"


def test_card_no_data():
    assert card_mod.build(trend(n=30), "KRW")["ok"] is False


def test_card_size_blocked_becomes_no_trade():
    c = card_mod.build(trend(), "KRW", "swing", size_fn=lambda e, s, t: {"ok": False, "qty": 0, "blocked": ["한도 초과"]})
    assert c["decision"] == "매매 안 함" and "한도 초과" in c["reasons"]


def test_condition_group():
    g = cond.validate_group([{"type": "price_above", "value": 1}, {"type": "rsi_below", "value": 99}])
    assert len(g) == 2 and g[0]["n"] is None
    for bad in ([{"type": "price_above", "value": 1}], [{"type": "all"}] * 2, [{"type": "nope"}] * 2):
        with pytest.raises(ValueError):
            cond.validate_group(bad)
    b = trend()
    rule = {"type": "all", "conds": g}
    r = cond.evaluate(rule, b, "KRW")
    assert r["status"] == "met" and r["met_count"] == 2 and "✓" in r["detail"]
    assert "그리고" in cond.describe(rule, "KRW")
    g2 = [{"type": "price_above", "value": 1}, {"type": "price_above", "value": 10_000_000}]
    assert cond.evaluate({"type": "all", "conds": g2}, b, "KRW")["status"] == "not_met"
    g3 = [{"type": "price_above", "value": 1}, {"type": "ma_cross_up", "n": 120, "value": None}]
    assert cond.evaluate({"type": "all", "conds": g3}, b[:50], "KRW")["status"] == "no_data"


class Fake:
    def bars(self, t, m, days=270):
        return trend()

    def name(self, t, m):
        return "테스트전자"


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    assert c.post("/api/watchlist", json={"ticker": "005930"}).status_code == 200
    return c, tmp_path


def test_group_rule_signal_has_card(client):
    c, tmp = client
    r = c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "all", "style": "swing",
                                           "conds": [{"type": "price_above", "value": 1},
                                                     {"type": "rsi_below", "value": 99}]})
    assert r.status_code == 200, r.text
    assert r.json()["type"] == "all" and len(r.json()["conds"]) == 2
    d = c.get("/api/signals").json()
    rule = d["rules"][0]
    assert rule["status"] == "met" and rule["card"]["ok"] and rule["card"]["size"]["qty"] > 0
    ev = d["events"][0]
    assert ev["card"]["stop"] < ev["card"]["entry"] < ev["card"]["target"] and ev["card"]["falsify"]
    line = next((tmp / "journal" / "signals").glob("*.jsonl")).read_text(encoding="utf-8")
    assert '"card"' in line and '"falsify"' in line                    # 사후 검증용 기록에도 카드
    bad = c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "all",
                                             "conds": [{"type": "price_above", "value": 1}]})
    assert bad.status_code == 400
    assert c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "price_above",
                                              "value": 1, "style": "day"}).status_code == 422


def test_detail_has_cards_and_ma(client):
    c, _ = client
    d = c.get("/api/stocks/KR/005930").json()
    assert set(d["cards"]) == {"swing", "short"} and d["cards"]["swing"]["ok"]
    assert len(d["ma20"]) == len(d["bars"]) and d["ma60"][-1] is not None
