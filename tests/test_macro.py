"""매크로 지표·시장 환경 테스트 (보강 7번)."""
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import card as card_mod
from domains.stock import macro as mc
from domains.stock.routes import register
from tests.test_card import trend


def csv(vals, sid="X"):
    return "observation_date," + sid + "\n" + "\n".join(f"2026-10-{i + 1:02d},{v}" for i, v in enumerate(vals))


def test_parse_and_stat():
    obs = mc.parse_csv(csv([1, ".", 2, 3]))
    assert obs == [("2026-10-01", 1.0), ("2026-10-03", 2.0), ("2026-10-04", 3.0)]     # 빈 값 버림
    st = mc.stat(mc.parse_csv(csv(list(range(30)))))
    assert st["value"] == 29 and st["chg20"] == 20 and st["chg1"] == 1
    assert mc.stat([]) is None


def test_regime_rules():
    calm = mc.regime({"VIXCLS": {"value": 15}, "BAMLH0A0HYM2": {"value": 3, "chg20": 0.1}})
    assert calm["label"] == "보통" and not calm["missing"]
    assert mc.regime({"VIXCLS": {"value": 26}})["label"] == "주의"
    off = mc.regime({"VIXCLS": {"value": 20}, "BAMLH0A0HYM2": {"value": 5.5}, "T10Y2Y": {"value": -0.3}})
    assert off["label"] == "위험 회피" and any("역전" in w for w in off["why"])
    jump = mc.regime({"VIXCLS": {"value": 20}, "BAMLH0A0HYM2": {"value": 4, "chg20": 1.2}})
    assert jump["label"] == "주의"
    assert mc.regime({})["missing"]


def test_card_macro_effect():
    off = {"ok": True, "regime": mc.regime({"VIXCLS": {"value": 35}})}
    c = card_mod.build(trend(step=0.004), "KRW", "swing", conditions=2, macro=off)
    assert c["confidence"] == "낮음" and c["decision"] == "후보"          # 경고만, 막지 않음
    assert any("위험 회피" in x for x in c["data_limits"])
    c2 = card_mod.build(trend(), "KRW", "swing", macro={"ok": False})
    assert any("매크로" in x for x in c2["data_limits"])


class Fake:
    calls = 0

    def bars(self, t, m, days=270):
        return trend()

    def name(self, t, m):
        return t

    def macro_series(self, sid, days=120):
        Fake.calls += 1
        if sid == "DCOILWTICO":
            raise ConnectionError("끊김")
        return mc.parse_csv(csv([32.0] * 25 if sid == "VIXCLS" else [4.1] * 25, sid)), mc.SOURCE


def test_api_macro_and_brief(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports", briefs_dir=tmp_path / "briefs")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    d = c.get("/api/macro").json()
    assert d["ok"] and d["regime"]["label"] == "위험 회피" and any("DCOILWTICO" in x for x in d["errors"])
    n = Fake.calls
    c.get("/api/macro")
    assert Fake.calls == n                                              # 6시간 캐시
    assert c.post("/api/watchlist", json={"ticker": "005930"}).status_code == 200
    card = c.get("/api/stocks/KR/005930").json()["cards"]["swing"]
    assert any("위험 회피" in x for x in card["data_limits"])
    b = c.post("/api/briefs/KR").json()
    assert b["macro"]["ok"] and b["summary"][0].startswith("시장 환경 위험 회피")


def test_label_follows_source():
    assert mc.label("DTWEXBGS", mc.SOURCE) == "달러 지수 (광의)"
    assert "DXY" in mc.label("DTWEXBGS", "yfinance DX-Y.NYB (FRED 대신, 보조 출처)")
