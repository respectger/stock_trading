"""여러 종목 한 번에 백테스트: 묶음 요약·결론, 실패 종목 처리, API."""
import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import backtest as bt
from domains.stock.routes import register
from tests.test_backtest import rand_bars


def fake_report(rets, total, oos, bh, level="weak", oos_trades=1):
    return {"trades": [{"return_pct": r, "days": 3} for r in rets],
            "metrics": {"full": {"total_return_pct": total, "mdd_pct": -10.0, "trades": len(rets)},
                        "out_sample": {"total_return_pct": oos, "trades": oos_trades},
                        "buy_hold": {"total_return_pct": bh}},
            "verdict": {"level": level}}


def test_combine_pools_trades_and_counts_breadth():
    rows = [
        {"ticker": "A", "market": "US", "name": "A", "report": fake_report([10, -5, 4], 9.0, 2.0, 5.0)},
        {"ticker": "B", "market": "US", "name": "B", "report": fake_report([-2, -3], -5.0, -1.0, 20.0)},
        {"ticker": "C", "market": "US", "name": "C", "report": None, "error": "x"},
    ]
    c = bt.combine(rows)
    s = c["summary"]
    assert (s["stocks"], s["tested"], s["failed"], s["trades"]) == (3, 2, 1, 5)
    assert s["win_rate_pct"] == pytest.approx(40.0)
    assert s["avg_trade_pct"] == pytest.approx(0.8)
    assert s["median_trade_pct"] == -2
    assert s["profit_factor"] == pytest.approx(14 / 10)
    assert (s["positive_stocks"], s["oos_positive"], s["beat_buy_hold"]) == (1, 1, 1)
    assert s["avg_total_return_pct"] == pytest.approx(2.0)
    v = c["verdict"]
    assert v["level"] == "weak" and v["title"].startswith("근거 부족")
    text = " ".join(v["reasons"])
    assert "2개라" in text and "30건 미만" in text and "2개 종목 중 1개만" in text


def test_combine_ok_only_when_broad_and_enough():
    rows = [{"ticker": str(i), "market": "US", "name": str(i),
             "report": fake_report([2.0] * 8 + [-1.0] * 4, 12.0, 3.0, 5.0)} for i in range(4)]
    c = bt.combine(rows)
    assert c["summary"]["trades"] == 48 and c["verdict"]["level"] == "ok"
    assert any("선택 편향" in r for r in c["verdict"]["reasons"])
    # 한 종목만 마이너스여도 3/4 = 2/3 이상이라 통과, 둘이면 실패
    rows[0]["report"] = fake_report([-1.0] * 12, -12.0, -3.0, 5.0)
    rows[1]["report"] = fake_report([-1.0] * 12, -12.0, -3.0, 5.0)
    assert bt.combine(rows)["verdict"]["level"] == "weak"
    assert bt.combine([])["verdict"]["level"] == "weak"


class Fake:
    def bars(self, t, m, days=270):
        if t == "035720" and days > 1000:          # 현재가는 되지만 긴 과거 데이터는 실패
            raise ValueError("데이터 없음")
        return rand_bars(min(days, 1200), seed=sum(map(ord, t)), start=50_000 if m == "KR" else 150)

    def name(self, t, m):
        return {"005930": "삼성전자", "000660": "SK하이닉스", "AAPL": "Apple"}.get(t, t)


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
    assert c.post("/api/backtest/batch", json={"type": "rsi_below", "value": 30}).status_code == 401
    c.post("/api/login", json={"pin": "2468"})
    return c, tmp_path


BODY = {"type": "rsi_below", "value": 35, "stop_pct": 5, "target_pct": 10, "max_days": 15, "years": 3}


def test_batch_uses_watchlist_and_reports_failures(client):
    c, tmp = client
    assert c.post("/api/backtest/batch", json=BODY).status_code == 400          # 관심 종목 없음
    for t in ("005930", "000660", "AAPL", "035720"):
        r = c.post("/api/watchlist", json={"ticker": t})
        assert r.status_code == 200, r.text
    r = c.post("/api/backtest/batch", json=BODY)
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["id"].startswith("batch_") and d["rule_text"] == "RSI(14) ≤ 35"
    ok = [x for x in d["rows"] if not x.get("error")]
    assert {x["ticker"] for x in ok} == {"005930", "000660", "AAPL"}
    assert d["rows"][-1]["error"]
    assert d["summary"]["failed"] == 1 and [x["ticker"] for x in d["rows"]][-1] == "035720"
    assert d["summary"]["tested"] == 3 and d["summary"]["trades"] == sum(x["trades"] for x in ok)
    vals = [x["total_return_pct"] for x in ok]
    assert vals == sorted(vals, reverse=True)                                   # 수익률 높은 순
    assert all(x["source"] and x["fetched_at"] and x["period"] for x in ok)     # 출처·기준 시점
    assert any("선택 편향" in x for x in d["limits"]) and any("섞여" in x for x in d["limits"])
    assert "미래를 보장하지 않아요" in d["disclaimer"]
    assert d["verdict"]["level"] in ("weak", "ok")
    # 저장·목록·상세, 종목별 상세 리포트도 열림
    assert (tmp / "reports" / f"{d['id']}.json").exists()
    lst = c.get("/api/backtest/batches").json()["batches"]
    assert lst[0]["id"] == d["id"] and "members" not in lst[0]
    assert c.get(f"/api/backtest/batches/{d['id']}").json()["summary"] == d["summary"]
    assert c.get(f"/api/backtests/{ok[0]['id']}").json()["ticker"] == ok[0]["ticker"]
    assert c.get("/api/backtest/batches/nope").status_code == 404
    # 단일 백테스트 목록은 묶음 결과로 채워지지 않음
    assert c.get("/api/backtests").json()["reports"] == []


def test_batch_items_filters_and_limits(client):
    c, _ = client
    r = c.post("/api/backtest/batch", json={**BODY, "items": [{"ticker": "AAPL"}, {"ticker": "005930"},
                                                               {"ticker": "AAPL"}], "markets": ["US"]})
    assert r.status_code == 200, r.text
    assert [x["ticker"] for x in r.json()["rows"]] == ["AAPL"]
    assert not any("섞여" in x for x in r.json()["limits"])
    assert c.post("/api/backtest/batch", json={**BODY, "type": "price_above", "value": 100,
                                               "items": [{"ticker": "AAPL"}]}).status_code == 400
    assert c.post("/api/backtest/batch", json={**BODY, "items": [{"ticker": "AAPL"}],
                                               "markets": ["JP"]}).status_code == 400
    many = [{"ticker": f"{i:06d}", "market": "KR"} for i in range(1, 22)]
    assert c.post("/api/backtest/batch", json={**BODY, "items": many}).status_code == 400
