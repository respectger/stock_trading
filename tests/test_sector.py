"""섹터 분류·섹터 30% 한도·상대강도 테스트 (보강 6번)."""
from fastapi.testclient import TestClient

from core.config import load_settings
from core.store import Store
from core.web import create_app
from domains.stock import risk
from domains.stock.routes import register
from domains.stock.sector import SectorService
from tests.test_card import trend
from tests.test_risk import acc


def test_sector_limit_caps_qty():
    # 섹터 한도 300만원 - 이미 280만원 → 20만원 / 1만원 = 20주. 종목 비중(100주)보다 빡빡
    r = risk.size(acc(sector="반도체", sector_krw=2_800_000), entry=10_000, stop=9_900, target=10_500)
    q = {c["name"]: c["max_qty"] for c in r["checks"]}
    assert q["섹터 비중"] == 20 and r["qty"] == 20 and r["binding"] == "섹터 비중"
    assert "반도체" in r["sector"] and "28.0%" in r["sector"]
    full = risk.size(acc(sector="반도체", sector_krw=3_100_000), entry=10_000, stop=9_900, target=10_500)
    assert full["qty"] == 0 and not full["ok"]


def test_sector_unknown_is_not_guessed():
    r = risk.size(acc(), entry=10_000, stop=9_900, target=10_500)
    assert "확인 불가" in r["sector"] and "섹터 비중" not in {c["name"] for c in r["checks"]}


class Prov:
    def sectors(self, market):
        return {"005930": {"sector": "통신 및 방송 장비 제조업", "industry": "휴대폰"},
                "000660": {"sector": "반도체 제조업", "industry": None}} if market == "KR" else {}

    calls = 0

    def sector_one(self, t, m):
        Prov.calls += 1
        if t == "035720":
            return {"sector": "양방향미디어와서비스", "industry": None, "source": "네이버 금융 업종"}
        return {"sector": "Technology", "industry": "Software"} if t == "XYZ" else None


def test_sector_service_priority(tmp_path):
    svc = SectorService(Store(tmp_path), Prov())
    assert svc.get("005930", "KR")["sector"].startswith("통신") and svc.get("005930", "KR")["user"] is False
    assert svc.set_override("005930", "KR", "반도체")["user"] is True
    assert svc.name("005930", "KR") == "반도체"
    assert svc.set_override("005930", "KR", "")["user"] is False          # 해제 → 자동 분류
    assert svc.get("999999", "KR") is None
    assert svc.get("XYZ", "US")["source"].startswith("yfinance")
    assert svc.get("NOPE", "US") is None
    # 표에 없는 국내 종목 → 네이버 업종, 한 번 찾으면 저장해 다시 묻지 않음
    n = Prov.calls
    assert svc.get("035720", "KR")["sector"] == "양방향미디어와서비스"
    assert SectorService(Store(tmp_path), Prov()).get("035720", "KR")["source"] == "네이버 금융 업종"
    assert Prov.calls == n + 1
    assert svc.known("KR")["035720"] == "양방향미디어와서비스" and "005930" in svc.known("KR")


class Fake(Prov):
    def bars(self, t, m, days=270):
        return trend(step=0.001 if m == "IDX" else 0.004)

    def name(self, t, m):
        return t


def test_api_sector_and_strength_and_risk(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    for t in ("005930", "000660"):
        assert c.post("/api/watchlist", json={"ticker": t}).status_code == 200
    d = c.get("/api/stocks/KR/005930").json()
    assert d["sector"]["sector"].startswith("통신") and d["strength"]["rs60"] > 0
    assert d["strength"]["index"] == "코스피"
    # 직접 지정: 두 종목을 같은 섹터로 묶으면 섹터 한도에 같이 잡힌다
    for t in ("005930", "000660"):
        assert c.put(f"/api/sectors/KR/{t}", json={"sector": "반도체"}).json()["sector"]["user"] is True
    r = c.post("/api/risk/size", json={"ticker": "005930", "market": "KR", "stop": 100, "target": 200}).json()
    assert r["sector"].startswith("반도체") and any(x["name"] == "섹터 비중" for x in r["checks"])
    assert c.put("/api/sectors/KR/123456", json={"sector": "x"}).status_code == 404


def test_naver_industry_code_fallback(monkeypatch):
    from domains.stock import prices as pr
    assert pr._find_key({"a": [{"industryCode": 278}]}, "industrycode") == "278"
    monkeypatch.setattr(pr, "_naver_industry_name", lambda code: None)

    class R:
        ok = True

        def json(self):
            return {"industryCode": "278", "industryCompareInfo": [{"itemCode": "000660"}]}

    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: R())
    r = pr._naver_sector("005930")
    assert r["sector"] == "네이버 업종 278" and r["industry_code"] == "278"   # 이름 없으면 번호로 묶음
