"""1단계 테스트: 종목코드 확인, 장 상태, 가격 캐시, 관심종목 API. 네트워크 없이 가짜 제공자로 돈다."""
from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.store import Store
from core.web import create_app
from domains.stock import market as mk
from domains.stock.prices import PriceService, quote_from_bars
from domains.stock.routes import register


def make_bars(closes, start_day=1):
    return [{"date": f"2026-11-{start_day + i:02d}", "open": c, "high": c, "low": c, "close": c, "volume": 1000.0}
            for i, c in enumerate(closes)]


class FakeProvider:
    def __init__(self):
        self.calls = 0
        self.fail = False
        self.data = {("005930", "KR"): make_bars([70000, 71000, 69580]),
                     ("AAPL", "US"): make_bars([200.0, 210.0])}

    def bars(self, ticker, market):
        self.calls += 1
        if self.fail:
            raise ConnectionError("network down")
        return self.data.get((ticker, market), [])

    def name(self, ticker, market):
        return {"005930": "삼성전자", "AAPL": "Apple Inc."}.get(ticker)


# ---- 종목코드, 장 상태 ----
@pytest.mark.parametrize("raw,market,expected", [
    ("005930", "AUTO", ("005930", "KR")),
    (" 0001a0 ", "AUTO", ("0001A0", "KR")),
    ("aapl", "AUTO", ("AAPL", "US")),
    ("brk.b", "US", ("BRK-B", "US")),
])
def test_normalize_ok(raw, market, expected):
    assert mk.normalize(raw, market) == expected


@pytest.mark.parametrize("raw,market", [("AAPL", "KR"), ("12345", "KR"), ("", "AUTO"), ("1ABC", "US"), ("X", "JP")])
def test_normalize_bad(raw, market):
    with pytest.raises(ValueError):
        mk.normalize(raw, market)


def test_session_status_kr_and_us():
    # 2026-11-30(월) 10:00 KST → 국내 장중, 뉴욕은 일요일 밤 → 주말 휴장
    mon_kst = datetime(2026, 11, 30, 10, 0, tzinfo=mk.KST)
    assert mk.session_status("KR", mon_kst)["state"] == "open"
    assert mk.session_status("US", mon_kst)["state"] == "closed"
    # 2026-12-01(화) 00:00 KST = 뉴욕 월요일 10:00 (서머타임 아님) → 미국 장중
    assert mk.session_status("US", datetime(2026, 12, 1, 0, 0, tzinfo=mk.KST))["state"] == "open"
    assert mk.session_status("KR", datetime(2026, 11, 30, 15, 31, tzinfo=mk.KST))["label"] == "장 마감"


# ---- 가격 계산, 캐시 ----
def test_quote_from_bars():
    q = quote_from_bars(make_bars([100.0, 110.0]))
    assert q["price"] == 110.0 and q["change"] == 10.0 and round(q["change_pct"], 4) == 10.0
    assert quote_from_bars([]) is None
    single = quote_from_bars(make_bars([50.0]))
    assert single["change"] is None and single["change_pct"] is None


def test_cache_ttl_force_and_stale(tmp_path):
    now = [1_000_000.0]
    fake = FakeProvider()
    svc = PriceService(fake, Store(tmp_path), ttl_seconds=lambda: 180, clock=lambda: now[0])
    assert svc.get("AAPL", "US")["quote"]["price"] == 210.0 and fake.calls == 1
    svc.get("AAPL", "US")
    assert fake.calls == 1                      # 캐시 사용
    now[0] += 30
    svc.get("AAPL", "US", force=True)
    assert fake.calls == 1                      # 1분 안의 수동 새로고침은 캐시
    now[0] += 60
    svc.get("AAPL", "US", force=True)
    assert fake.calls == 2                      # 1분 지나면 실제 요청
    now[0] += 200
    fake.fail = True
    r = svc.get("AAPL", "US")
    assert r["ok"] and r["stale"] and "network down" in r["error"]   # 실패 시 이전 값 + 표시
    r2 = svc.get("MSFT", "US")
    assert not r2["ok"]                          # 이전 값이 없으면 추정하지 않고 오류


# ---- API ----
@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    env = tmp_path / ".env"
    env.write_text("APP_PIN=2468\n", encoding="utf-8")
    fake = FakeProvider()
    app = create_app(load_settings(env_path=env, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=fake, cache_dir=tmp_path / "cache", journal_dir=tmp_path / "journal", orders_dir=tmp_path / "orders")])
    c = TestClient(app)
    assert c.post("/api/login", json={"pin": "2468"}).status_code == 200
    return c, fake


def test_watchlist_add_list_detail_delete(setup):
    c, _ = setup
    assert c.get("/api/watchlist").json()["items"] == []
    r = c.post("/api/watchlist", json={"ticker": "005930"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["name"] == "삼성전자" and body["currency"] == "KRW" and body["quote"]["price"] == 69580
    assert "FinanceDataReader" in body["source"] and body["fetched_at"]
    assert c.post("/api/watchlist", json={"ticker": "aapl", "name": "애플"}).json()["name"] == "애플"
    assert c.post("/api/watchlist", json={"ticker": "005930"}).status_code == 409

    d = c.get("/api/watchlist").json()
    assert [i["ticker"] for i in d["items"]] == ["005930", "AAPL"]
    assert set(d["sessions"]) == {"KR", "US"} and d["refresh_minutes"] == 3

    det = c.get("/api/stocks/KR/005930").json()
    assert len(det["bars"]) == 3 and det["session"]["market"] == "KR"

    assert c.delete("/api/watchlist/KR/005930").status_code == 200
    assert c.get("/api/stocks/KR/005930").status_code == 404
    assert [i["ticker"] for i in c.get("/api/watchlist").json()["items"]] == ["AAPL"]


def test_add_rejects_bad_or_unknown(setup):
    c, _ = setup
    assert c.post("/api/watchlist", json={"ticker": "AAPL", "market": "KR"}).status_code == 400
    r = c.post("/api/watchlist", json={"ticker": "ZZZZ"})       # 가격이 안 나오는 코드
    assert r.status_code == 400 and "가격" in r.json()["detail"]
    assert c.get("/api/watchlist").json()["items"] == []


def test_refresh_setting(setup):
    c, _ = setup
    assert c.put("/api/settings/refresh?minutes=7").status_code == 400
    assert c.put("/api/settings/refresh?minutes=5").json() == {"refresh_minutes": 5}
    assert c.get("/api/settings").json()["refresh_minutes"] == 5
    assert c.get("/api/watchlist").json()["refresh_minutes"] == 5


def test_frame_to_bars_handles_library_formats():
    import pandas as pd
    from domains.stock.prices import _frame_to_bars
    # FinanceDataReader 형식 (날짜 인덱스, Change 열)
    fdr_df = pd.DataFrame({"Open": [1, 2], "High": [1, 2], "Low": [1, 2], "Close": [100, 101],
                           "Volume": [10, 20], "Change": [0, 0.01]},
                          index=pd.to_datetime(["2026-11-26", "2026-11-27"]))
    assert [b["date"] for b in _frame_to_bars(fdr_df)] == ["2026-11-26", "2026-11-27"]
    # yfinance 형식 (뉴욕 시간대 인덱스, 빈 값 포함) → 빈 종가 봉은 버림
    idx = pd.DatetimeIndex(["2026-11-26", "2026-11-27"]).tz_localize("America/New_York")
    yf_df = pd.DataFrame({"Open": [1.0, 2.0], "High": [1, 2], "Low": [1, 2], "Close": [float("nan"), 230.5],
                          "Adj Close": [1, 2], "Volume": [5, 6]}, index=idx)
    bars = _frame_to_bars(yf_df)
    assert len(bars) == 1 and bars[0]["date"] == "2026-11-27" and bars[0]["close"] == 230.5


def test_frame_to_bars_zero_ohl_on_halt_days_become_empty():
    """거래정지일처럼 시가·고가·저가가 0으로 오면 비워 두고, 백테스트가 0원에 청산하지 않는다."""
    import pandas as pd
    from domains.stock import backtest as bt
    from domains.stock.prices import _frame_to_bars
    df = pd.DataFrame({"Open": [100, 100, 0, 100], "High": [100, 100, 0, 100], "Low": [100, 100, 0, 100],
                       "Close": [100, 100, 100, 100], "Volume": [1, 1, 0, 1]},
                      index=pd.to_datetime(["2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27"]))
    bars = _frame_to_bars(df)
    assert bars[2]["open"] is None and bars[2]["high"] is None and bars[2]["low"] is None
    r = bt.simulate(bars, [True, False, False, False], 0, 4, stop_pct=5, target_pct=10, max_days=20,
                    fee_pct=0, sell_tax_pct=0, slip_pct=0)
    assert all(t["exit"] > 0 for t in r["trades"]) and "손절(갭)" not in [t["reason"] for t in r["trades"]]
