"""시장 스크리닝 테스트."""
from datetime import date, timedelta

from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import screener as scr
from domains.stock.routes import register


def series(n=150, start=10_000.0, step=0.004, last_vol_mult=1.0, last_change=0.0, wiggle=0.0):
    """매일 step만큼 오르는 일봉 (마지막 봉 거래량·등락 조절)."""
    d0 = date(2026, 3, 2)
    bars, p = [], start
    for i in range(n):
        p *= 1 + step + (wiggle if i % 2 else -wiggle)
        bars.append({"date": (d0 + timedelta(days=i)).isoformat(), "open": p, "high": p * 1.01,
                     "low": p * 0.99, "close": p, "volume": 1_000_000.0})
    if last_change:
        prev = bars[-2]["close"]
        c = prev * (1 + last_change / 100)
        bars[-1].update(open=prev, close=c, high=c, low=prev)
    bars[-1]["volume"] *= last_vol_mult
    return bars


UNI = [
    {"ticker": "000010", "name": "추세주", "close": 20_000, "amount": 2e10, "dept": "우량기업부"},
    {"ticker": "000020", "name": "급등주", "close": 20_000, "amount": 1e10, "dept": ""},
    {"ticker": "000030", "name": "관리주", "close": 20_000, "amount": 9e10, "dept": "관리종목(소속부없음)"},
    {"ticker": "000040", "name": "OO스팩1호", "close": 2_000, "amount": 9e10, "dept": ""},
    {"ticker": "000045", "name": "우선주", "close": 20_000, "amount": 9e10, "dept": ""},
    {"ticker": "000050", "name": "소형주", "close": 20_000, "amount": 1e8, "dept": ""},
    {"ticker": "000060", "name": "동전주", "close": 500, "amount": 9e10, "dept": ""},
    {"ticker": "000070", "name": "하락주", "close": 20_000, "amount": 3e10, "dept": ""},
]


class Fake:
    def bars(self, t, m, days=270):
        if m == "IDX":
            return series(step=0.001, start=2500)
        if t == "000010":
            return series(step=0.004, wiggle=0.015)  # 오르내리며 상승 → 스윙
        if t == "000020":
            return series(step=0.0, last_vol_mult=3, last_change=5)  # 거래량 3배 + 5% → 단기
        return series(step=-0.003)                # 하락 → 탈락

    def name(self, t, m):
        return t

    def universe(self, m):
        return {"rows": UNI, "source": "테스트 목록", "date": "2026-07-30"}


def test_filter_universe():
    kept, out = scr.filter_universe([{**r, "market": "KR"} for r in UNI], "KR", 5e9, 1000)
    assert [r["ticker"] for r in kept] == ["000070", "000010", "000020"]   # 거래대금 큰 순
    assert out["warning"] == 1 and out["spac"] == 1 and out["preferred"] == 1
    assert out["low_amount"] == 1 and out["low_price"] == 1


def test_features_and_match():
    idx = series(step=0.001, start=2500)
    f = scr.features(series(step=0.004, wiggle=0.015), idx)
    assert f["close"] > f["ma20"] > f["ma60"] and f["rs_pct"] > 0 and scr.match(f, "swing")[0]
    assert not scr.match(scr.features(series(step=0.004), idx), "swing")[0]   # RSI 과열(>75) 제외
    assert scr.features(series(n=40)) is None                  # 길이 부족 → 추정하지 않음
    ok_short, _, why = scr.match(scr.features(series(step=0.0, last_vol_mult=3, last_change=5), idx), "short")
    assert ok_short and "3.0배" in why[0]
    assert not scr.match(scr.features(series(step=-0.003), idx), "swing")[0]


def test_completed_drops_today():
    b = series(n=5)
    assert scr.completed(b, b[-1]["date"]) == b[:-1] and scr.completed(b, None) == b


def test_screen_api(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports")])
    c = TestClient(app)
    assert c.post("/api/screen", json={"market": "KR"}).status_code == 401
    c.post("/api/login", json={"pin": "2468"})
    assert c.get("/api/screen/KR").json()["candidates"] == []
    r = c.post("/api/screen", json={"market": "KR", "scan_n": 10})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["universe"]["after_filter"] == 3 and d["scanned"] == 3
    by = {(x["ticker"], x["style"]) for x in d["candidates"]}
    assert ("000010", "swing") in by and ("000020", "short") in by
    assert all(t != "000070" for t, _ in by)
    c0 = d["candidates"][0]
    assert c0["stop"] < c0["entry"] < c0["target"] and c0["falsify"] and c0["confidence"] == "낮음"
    assert c0["risk"]["rr"] >= 1.5 and c0["risk"]["ok"] and c0["risk"]["qty"] > 0
    assert c.get("/api/screen/KR").json()["created_at"] == d["created_at"]
    logs = list((tmp_path / "journal" / "screening").glob("*.jsonl"))
    assert logs and "screen_run" in logs[0].read_text(encoding="utf-8")
    assert c.post("/api/screen", json={"market": "JP"}).status_code == 422


def test_prefilter_amount_intraday():
    assert scr.prefilter_amount(5e9, False) == 5e9 and scr.prefilter_amount(5e9, True) == 2.5e8


def test_filter_universe_missing_amount_uses_marcap():
    rows = [{"ticker": "000100", "name": "A", "close": None, "amount": None, "marcap": 5e12, "market": "KR"},
            {"ticker": "000200", "name": "B", "close": None, "amount": None, "marcap": 9e12, "market": "KR"},
            {"ticker": "000300", "name": "C", "close": 20_000, "amount": 6e9, "market": "KR"},
            {"ticker": "000400", "name": "D", "close": None, "amount": None, "market": "KR"}]
    kept, out = scr.filter_universe(rows, "KR", 5e9, 1000)
    assert [r["ticker"] for r in kept] == ["000300", "000200", "000100"] and out["no_data"] == 1
