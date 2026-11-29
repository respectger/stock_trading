"""장 전 브리핑 테스트."""
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import brief
from domains.stock.routes import register
import json

from tests.test_push import FakeSession, decrypt, make_browser

KST = ZoneInfo("Asia/Seoul")


def test_due_times_kr_and_us_with_dst():
    assert brief.due("KR", datetime(2026, 11, 30, 8, 29, tzinfo=KST)) is None
    assert brief.due("KR", datetime(2026, 11, 30, 8, 30, tzinfo=KST)) == "2026-11-30"   # 월요일
    assert brief.due("KR", datetime(2026, 11, 30, 9, 31, tzinfo=KST)) is None
    assert brief.due("KR", datetime(2026, 11, 29, 8, 40, tzinfo=KST)) is None           # 일요일
    # 미국 겨울: 뉴욕 08:30 = 한국 22:30, 여름(서머타임): 21:30
    assert brief.due("US", datetime(2026, 11, 30, 22, 30, tzinfo=KST)) == "2026-11-30"
    assert brief.due("US", datetime(2026, 11, 30, 21, 30, tzinfo=KST)) is None
    assert brief.due("US", datetime(2026, 7, 6, 21, 30, tzinfo=KST)) == "2026-07-06"
    assert brief.due("US", datetime(2026, 11, 28, 22, 40, tzinfo=KST)) is None           # 토요일

def make_bars(n=260, start=100.0, step=1.0, last_jump=0.0):
    d0 = date(2025, 1, 1)
    bars = []
    for i in range(n):
        c = start + step * i
        bars.append({"date": (d0 + timedelta(days=i)).isoformat(), "open": c, "high": c, "low": c, "close": c,
                     "volume": 1000.0})
    if last_jump:
        bars[-1] = {**bars[-1], "close": bars[-2]["close"] * (1 + last_jump / 100), "volume": 3000.0}
    return bars


def test_stock_stats_values():
    s = brief.stock_stats(make_bars(260, 100, 1, last_jump=10))
    assert s["change_pct"] == pytest.approx(10)
    assert s["vol_ratio"] == pytest.approx(3)
    assert s["ret5_pct"] == pytest.approx((358 * 1.1) / 354 * 100 - 100)
    assert s["above_ma20"] is True and s["from_high_pct"] == pytest.approx(0)
    short = brief.stock_stats(make_bars(10))
    assert short["ret20_pct"] is None and short["rsi14"] is None and short["from_high_pct"] is None   # 확인 불가


class Fake:
    def bars(self, t, m, days=270):
        if m == "IDX" and t == "IXIC":
            raise ConnectionError("down")
        jump = 7 if t == "005930" else 0
        return make_bars(260, {"KR": 50_000, "US": 150, "FX": 1300, "IDX": 2500}[m], 1, last_jump=jump)

    def name(self, t, m):
        return {"005930": "삼성전자", "AAPL": "Apple Inc."}[t]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    clock = {"now": datetime(2026, 11, 30, 8, 31, tzinfo=KST)}
    session = FakeSession()
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    briefs_dir=tmp_path / "briefs", push_session=session,
                                                    clock=lambda: clock["now"])])
    monkeypatch.setattr(app.state.push, "send_async", app.state.push.send_all)
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    c.post("/api/watchlist", json={"ticker": "005930", "market": "KR"})
    c.post("/api/watchlist", json={"ticker": "AAPL", "market": "US"})
    return c, app, clock, session, tmp_path


def test_brief_content_and_files(env):
    c, app, clock, _, tmp = env
    c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "change_above", "value": 5})
    c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 1,
                                "stop": 52_000, "target": 60_000})
    b = c.post("/api/briefs/KR").json()
    assert b["id"] == "2026-11-30_kr" and b["title"] == "국내 장 전 브리핑"
    assert {s["ticker"] for s in b["stocks"]} == {"005930", "AAPL"}          # 국내 브리핑엔 전일 미국장도
    sam = next(s for s in b["stocks"] if s["ticker"] == "005930")
    assert sam["change_pct"] == pytest.approx(7) and sam["source"].startswith("FinanceDataReader")
    assert any("큰 변동" in x and "삼성전자" in x for x in b["summary"])
    assert any("새로 충족된 조건 1건" in x for x in b["summary"])
    nas = next(i for i in b["indexes"] if i["name"] == "나스닥 종합")
    assert nas["close"] is None and nas["error"]                             # 못 받으면 추정 안 함
    assert any("가격을 못 받은 항목" in x and "나스닥" in x for x in b["summary"])
    h = b["holdings"][0]
    assert h["stop"] == 52_000 and h["target"] == 60_000
    assert b["fx"]["rate"] and "추천이 아니에요" in b["disclaimer"]
    md = (tmp / "briefs" / "2026-11-30_kr.md").read_text(encoding="utf-8")
    assert "## 6. 리스크 상태" in md and "확인 불가" in md
    us = c.post("/api/briefs/US").json()
    assert {s["ticker"] for s in us["stocks"]} == {"AAPL"}
    lst = c.get("/api/briefs").json()["briefs"]
    assert [x["id"] for x in lst] == ["2026-11-29_us", "2026-11-30_kr"]     # 미국 브리핑은 뉴욕 날짜
    assert c.get("/api/briefs/2026-11-30_kr").json()["id"] == "2026-11-30_kr"
    assert c.get("/api/briefs/nope").status_code == 404
    assert c.post("/api/briefs/JP").status_code == 400


def test_scheduled_brief_once_with_push(env):
    c, app, clock, session, _ = env
    ua, auth, sub = make_browser()
    c.post("/api/push/subscribe", json={"subscription": sub})
    app.state.scheduled_briefs()
    assert len(session.calls) == 1
    msg = json.loads(decrypt(session.calls[0][1], ua, auth))
    assert msg["title"] == "국내 장 전 브리핑" and msg["url"] == "/#brief"
    clock["now"] += timedelta(minutes=5)
    app.state.scheduled_briefs()                                             # 같은 날 두 번 안 만듦
    assert len(session.calls) == 1
    c.put("/api/settings/brief?push_on=false")
    clock["now"] = datetime(2026, 11, 30, 22, 35, tzinfo=KST)                # 미국 브리핑 시간
    app.state.scheduled_briefs()
    assert len(session.calls) == 1                                          # 알림 끔 → 만들기만
    assert c.get("/api/briefs").json()["briefs"][0]["id"] == "2026-11-30_us"
    clock["now"] = datetime(2026, 11, 30, 14, 0, tzinfo=KST)
    app.state.scheduled_briefs()
    assert len(c.get("/api/briefs").json()["briefs"]) == 2
