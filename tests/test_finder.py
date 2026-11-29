"""게이트 통과 전략 찾기 테스트."""
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import finder, risk
from domains.stock.routes import register
from tests.test_backtest import Fake as BtFake

M = lambda ins, oos, trades=40: {"in_sample": {"trades": 10, "total_return_pct": ins},  # noqa: E731
                                 "out_sample": {"trades": 5, "total_return_pct": oos},
                                 "full": {"trades": trades, "total_return_pct": ins + oos}, "buy_hold": {}}
GRID_OK = [{"total_return_pct": 1}] * 9


def test_classify_levels():
    assert finder.classify(M(5, 2), {"level": "ok"}, GRID_OK)["level"] == "strong"
    weak = finder.classify(M(5, 2), {"level": "weak", "reasons": ["주변값"]}, GRID_OK)
    assert weak["level"] == "pass" and weak["reasons"] == ["주변값"]
    assert finder.classify(M(5, -1), {"level": "ok"}, GRID_OK)["level"] == "fail"
    assert finder.classify({"in_sample": {}, "out_sample": {}}, {"level": "ok"}, [])["gate"] is False


def test_summarize_orders_strong_first_and_counts():
    rows = [
        {"ticker": "A", "market": "KR", "name": "A", "preset": "rsi30", "result": finder.classify(M(1, 1), {"level": "weak"}, [])},
        {"ticker": "B", "market": "KR", "name": "B", "preset": "trend20", "result": finder.classify(M(1, 1), {"level": "ok"}, GRID_OK)},
        {"ticker": "C", "market": "KR", "name": "C", "preset": "trend20", "result": finder.classify(M(1, -1), {"level": "ok"}, GRID_OK)},
        {"ticker": "D", "market": "KR", "name": "D", "preset": "vol2", "result": None, "error": "데이터 없음"},
    ]
    s = finder.summarize(rows)
    assert s["tested"] == 3 and s["passed"] == 2 and s["strong"] == 1
    assert s["candidates"][0]["ticker"] == "B" and len(s["errors"]) == 1
    t20 = next(b for b in s["by_preset"] if b["key"] == "trend20")
    assert (t20["tested"], t20["passed"]) == (2, 1)
    assert "3개 조합" in s["notes"][0]


def test_presets_pass_min_rr():
    """기본 전략의 목표/손절 비율이 리스크 점검 R:R 1.5 이상이어야 등록 후 실제로 매수할 수 있다."""
    for p in finder.PRESETS:
        r = risk.size(risk.Account(10_000_000, 10_000_000, 0, 0, False, 0, 0), 100.0,
                      100 * (1 - p["stop_pct"] / 100), 100 * (1 + p["target_pct"] / 100),
                      buy_cost_pct=0.015, sell_cost_pct=0.2)
        assert r["rr"] >= 1.5, p["key"]


def test_finder_api(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=BtFake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    assert c.get("/api/auto/finder").json()["tested"] == 0
    assert c.post("/api/auto/finder", json={}).status_code == 400
    c.post("/api/watchlist", json={"ticker": "005930"})
    r = c.post("/api/auto/finder", json={"years": 3})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["tested"] == len(finder.PRESETS) and len(d["by_preset"]) == len(finder.PRESETS)
    assert all(x["result"]["gate"] for x in d["candidates"])
    assert c.get("/api/auto/finder").json()["created_at"] == d["created_at"]
    assert list((tmp_path / "journal" / "auto").glob("*.jsonl"))
