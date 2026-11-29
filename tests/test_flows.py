"""수급(외국인·기관 순매수) 테스트 (보강 5번)."""
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import flows
from domains.stock.routes import register
from tests.test_card import trend

RAW = [{"bizdate": f"202611{d:02d}", "foreignerPureBuyQuant": f"{v:+,}", "organPureBuyQuant": f"{-v // 2:+,}",
        "individualPureBuyQuant": "0", "foreignerHoldRatio": "50.12%", "closePrice": "100"}
       for d, v in zip(range(1, 26), [-100] * 20 + [1000, 2000, 3000, 4000, 5000])]


def test_parse_and_summary():
    days = flows.parse(list(reversed(RAW)) + [{"bizdate": "20261130"}, "x"])   # 순서 섞임·빈 행·이상한 행
    assert len(days) == 25 and days[0]["date"] == "2026-11-01" and days[-1]["foreign"] == 5000
    s = flows.summarize(days)
    assert s["days"] == 20 and s["from"] == "2026-11-06"
    assert s["foreign_sum"] == -100 * 15 + 15000 and s["foreign_streak"] == 5
    assert s["institution_streak"] == -5 and s["foreign_ratio"] == 50.12 and not s["both_buying"]
    assert "5일 연속 순매수" in flows.describe(s) and flows.describe(None) == "수급 확인 불가"
    assert flows.parse([{"bizdate": "20261101", "closePrice": "1"}]) == []   # 외국인·기관 값 없으면 버림
    assert flows.summarize([]) is None


class Fake:
    def __init__(self):
        self.fail = False

    def bars(self, t, m, days=270):
        return trend()

    def name(self, t, m):
        return t

    def flows(self, t, m):
        if self.fail:
            raise ConnectionError("blocked")
        return RAW


def test_api_flows(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    fake = Fake()
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=fake, cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    c.post("/api/watchlist", json={"ticker": "005930"})
    c.post("/api/watchlist", json={"ticker": "AAPL"})
    d = c.get("/api/stocks/KR/005930").json()["flows"]
    assert d["ok"] and d["summary"]["foreign_streak"] == 5 and d["source"].startswith("네이버")
    fake.fail = True
    assert c.get("/api/stocks/KR/005930").json()["flows"]["ok"]           # 1시간 캐시
    us = c.get("/api/stocks/US/AAPL").json()["flows"]
    assert us["ok"] is False and "해당 없음" in us["text"]
