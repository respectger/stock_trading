"""매매 일지·주간 복기 테스트."""
import csv
import io
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import journal as jr
from domains.stock.routes import register

KST = ZoneInfo("Asia/Seoul")


def o(i, at, side, qty, price, ticker="005930", market="KR", fx=1.0, cost=0.0, stop=None, target=None, voided=False):
    return {"id": f"o{i}", "at": at, "ticker": ticker, "market": market, "name": ticker, "side": side, "qty": qty,
            "price": price, "fx": fx, "cost_local": cost, "stop": stop, "target": target, "voided": voided, "memo": ""}


def test_round_trips_pnl_r_and_plan():
    orders = [
        o(1, "2026-11-23T10:00:00+09:00", "buy", 10, 100, stop=95, target=110, cost=1),
        o(2, "2026-11-24T10:00:00+09:00", "buy", 10, 104, cost=1),
        o(3, "2026-11-25T10:00:00+09:00", "sell", 5, 110, cost=1),
        o(4, "2026-11-26T10:00:00+09:00", "sell", 15, 111, cost=2),
        o(5, "2026-11-26T11:00:00+09:00", "buy", 3, 200, voided=True),
        o(6, "2026-11-27T10:00:00+09:00", "buy", 2, 50, ticker="AAPL", market="US", fx=1300),
    ]
    events = [{"ticker": "005930", "market": "KR", "at": "2026-11-21T15:00:00+09:00", "rule_id": "r1", "rule": "RSI(14) ≤ 30"},
              {"ticker": "005930", "market": "KR", "at": "2026-11-10T15:00:00+09:00", "rule_id": "r0", "rule": "옛날"}]
    t, u = jr.round_trips(orders, events)
    assert t["status"] == "closed" and t["qty_bought"] == 20 and t["avg_buy"] == pytest.approx(102)
    cost_in = 10 * 100 + 1 + 10 * 104 + 1
    proceeds = 5 * 110 - 1 + 15 * 111 - 2
    assert t["pnl_krw"] == pytest.approx(proceeds - cost_in)
    assert t["return_pct"] == pytest.approx((proceeds - cost_in) / cost_in * 100)
    assert t["days"] == 4 and t["week"] == "2026-W48" and t["vs_plan"] == "목표가 도달"
    assert t["r_multiple"] == pytest.approx((proceeds - cost_in) / ((102 - 95) * 20))
    assert t["signal"]["rule"] == "RSI(14) ≤ 30"           # 진입 전 5일 안 신호만 연결
    assert u["status"] == "open" and u["vs_plan"] == "보유 중" and u["signal"] is None


def test_stats_weekly_and_small_sample():
    orders = [o(1, "2026-11-23T10:00:00+09:00", "buy", 1, 100), o(2, "2026-11-24T10:00:00+09:00", "sell", 1, 90),
              o(3, "2026-11-30T10:00:00+09:00", "buy", 1, 100, stop=90), o(4, "2026-12-01T10:00:00+09:00", "sell", 1, 120)]
    trades = jr.round_trips(orders)
    notes = {"o1": {"followed": "no"}, "o3": {"followed": "yes"}}
    s = jr.stats(trades, notes)
    assert s["trades"] == 2 and s["win_rate_pct"] == 50 and s["payoff"] == pytest.approx(2)
    assert s["rules_followed_pct"] == 50 and s["small_sample"] and s["no_plan"] == 1
    assert s["avg_r"] == pytest.approx(2)
    weeks = jr.weekly(trades, notes, {"2026-W47": {"text": "메모만"}})
    assert [w["week"] for w in weeks] == ["2026-W49", "2026-W48", "2026-W47"]
    assert weeks[0]["from"] == "2026-11-30" and weeks[2]["trades"] == 0 and weeks[2]["memo"] == "메모만"
    md = jr.review_markdown(weeks[1], trades, {"o1": {"followed": "no", "exit_reason": "손절 안 하고 버팀"}})
    assert "표본이 적어 결론을 유보" in md and "안 지킴" in md and "손절 안 하고 버팀" in md
    p = jr.progress(orders, datetime(2026, 12, 1).date())
    assert p["days"] == 9 and p["pct"] == pytest.approx(10)


class Fake:
    def bars(self, t, m, days=270):
        c = {"KR": 50_000.0, "US": 150.0, "FX": 1300.0, "IDX": 2500.0}[m]
        return [{"date": "2026-11-26", "open": c, "high": c, "low": c, "close": c, "volume": 1.0},
                {"date": "2026-11-27", "open": c, "high": c, "low": c, "close": c, "volume": 1.0}]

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
                                                    # 모의 주문 기록 시각은 실제 시계라 날짜를 오늘에 맞춤 (자정 넘어 돌리면 깨지던 문제)
                                                    clock=lambda: datetime.now(KST).replace(hour=17, minute=0))])
    c = TestClient(app)
    assert c.get("/api/journal").status_code == 401
    c.post("/api/login", json={"pin": "2468"})
    c.post("/api/watchlist", json={"ticker": "005930", "market": "KR"})
    return c, tmp_path


def test_journal_api_notes_memo_csv(client):
    c, tmp = client
    c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 2, "stop": 48_000,
                                "target": 55_000, "memo": "눌림목"})
    j = c.get("/api/journal").json()
    t = j["trades"][0]
    assert t["status"] == "open" and t["mark"] == 50_000 and t["unrealized_krw"] == pytest.approx(0)
    assert j["progress"]["days"] >= 1 and j["overall"]["trades"] == 0
    c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": 2, "price": 51_000})
    j = c.get("/api/journal").json()
    t = j["trades"][0]
    assert t["status"] == "closed" and t["pnl_krw"] == pytest.approx(2000) and t["entry_memo"] == "눌림목"
    r = c.put(f"/api/journal/trades/{t['id']}/note", json={"exit_reason": "목표 전 매도", "followed": "no", "lesson": "계획 지키기"})
    assert r.status_code == 200
    assert c.put(f"/api/journal/trades/{t['id']}/note", json={"followed": "maybe"}).status_code == 422
    assert c.put("/api/journal/trades/nope/note", json={}).status_code == 404
    j = c.get("/api/journal").json()
    assert j["trades"][0]["note"]["followed"] == "no" and j["overall"]["rules_followed_pct"] == 0
    wk = j["weeks"][0]["week"]
    r = c.put(f"/api/journal/weeks/{wk}/memo", json={"text": "손절·목표 지키기"})
    assert r.json()["saved"]
    md = (tmp / "journal" / "reviews" / f"{wk}.md").read_text(encoding="utf-8")
    assert "손절·목표 지키기" in md and "목표 전 매도" in md
    assert c.put("/api/journal/weeks/bad/memo", json={"text": "x"}).status_code == 400
    assert list((tmp / "journal" / "trades").glob("*.jsonl"))
    rows = list(csv.reader(io.StringIO(c.get("/api/export/trades.csv").content.decode("utf-8-sig"))))
    assert rows[0][0] == "진입 시각" and "안 지킴" in rows[1] and "계획 지키기" in rows[1]


def test_saturday_review_reminder(tmp_path, monkeypatch):
    import json
    from tests.test_push import FakeSession, decrypt, make_browser
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    clock = {"now": datetime(2026, 12, 5, 9, 10, tzinfo=KST)}          # 토요일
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
    ua, auth, sub = make_browser()
    c.post("/api/push/subscribe", json={"subscription": sub})
    app.state.scheduled_briefs()
    app.state.scheduled_briefs()
    assert len(session.calls) == 1                                     # 한 주에 한 번
    msg = json.loads(decrypt(session.calls[0][1], ua, auth))
    assert msg["title"] == "주간 복기" and msg["url"] == "/#journal"
