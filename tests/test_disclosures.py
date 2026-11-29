"""공시·실적 일정 테스트 (보강 3번)."""
from datetime import date

from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import card as card_mod
from domains.stock import disclosures as ds
from domains.stock.routes import register
from tests.test_card import trend


def test_classify():
    assert ds.classify_kr("주요사항보고서(유상증자결정)") == ("위험", "warn")
    assert ds.classify_kr("매매거래정지및정지해제(중요내용공시)") == ("위험", "block")
    assert ds.classify_kr("연결재무제표기준영업(잠정)실적(공정공시)") == ("실적", "info")
    assert ds.classify_kr("주요사항보고서(자기주식취득결정)") == ("이벤트", "info")
    assert ds.classify_kr("임원ㆍ주요주주특정증권등소유상황보고서") == ("기타", "info")
    assert ds.classify_us("8-K", "2.02,9.01") == ("실적", "info")
    assert ds.classify_us("8-K", "3.01") == ("위험", "block")
    assert ds.classify_us("424B5") == ("위험", "warn") and ds.classify_us("10-Q") == ("실적", "info")
    assert ds.classify_us("4") == ("기타", "info")


def test_normalize_and_assess():
    kr = ds.normalize_kr([{"report_nm": "주요사항보고서(전환사채권발행결정)", "rcept_dt": "20261125", "rcept_no": "1"},
                          {"report_nm": "분기보고서 (2026.09)", "rcept_dt": "20261114", "rcept_no": "2"},
                          {"report_nm": "", "rcept_dt": "20261101"}])
    assert [x["date"] for x in kr] == ["2026-11-25", "2026-11-14"] and "rcpNo=1" in kr[0]["url"]
    a = ds.assess(kr, date(2026, 11, 29))
    assert a["warn"] and not a["block"] and "주의 공시" in ds.describe(a)
    sub = {"name": "Apple Inc.", "filings": {"recent": {
        "form": ["8-K", "4"], "filingDate": ["2026-11-20", "2026-11-01"], "accessionNumber": ["0000-26-1", "0000-26-2"],
        "primaryDocument": ["a.htm", "b.xml"], "items": ["2.02", ""]}}}
    us = ds.normalize_us(sub, "320193")
    assert us[0]["kind"] == "실적" and us[0]["url"].endswith("/320193/0000261/a.htm")
    e = ds.assess(us, date(2026, 11, 29), earnings_date="2027-01-29", style="swing")
    assert e["days_to_earnings"] == 61 and not e["notes"]                 # 보유 기간(40일) 밖
    e2 = ds.assess(us, date(2026, 11, 29), earnings_date="2026-12-03", style="short")
    assert "D-4" in e2["notes"][0]


def test_card_uses_disclosures():
    b = trend()
    block = {"ok": True, "assess": {"block": ["2026-11-28 매매거래정지"], "warn": [], "notes": []}}
    c = card_mod.build(b, "KRW", "swing", disclosure=block)
    assert c["decision"] == "매매 안 함" and "심각한 공시" in c["reasons"][0]
    warn = {"ok": True, "assess": {"block": [], "warn": ["2026-11-25 유상증자"], "notes": ["실적 발표 예정 D-3"]}}
    c2 = card_mod.build(trend(step=0.004), "KRW", "swing", conditions=2, disclosure=warn)
    assert c2["decision"] == "후보" and c2["confidence"] == "낮음"
    assert any("유상증자" in x for x in c2["data_limits"]) and any("D-3" in x for x in c2["data_limits"])
    c3 = card_mod.build(b, "KRW", "swing", disclosure={"ok": False, "text": "공시 확인 불가 (DART_API_KEY 없음)"})
    assert any("DART_API_KEY" in x for x in c3["data_limits"])


class Fake:
    calls = 0

    def bars(self, t, m, days=270):
        return trend()

    def name(self, t, m):
        return t

    def disclosures(self, t, m, days=90):
        Fake.calls += 1
        if m == "US":
            raise KeyError("SEC_CONTACT_EMAIL 없음 (.env에 넣으면 켜져요)")
        return {"source": ds.SOURCE["KR"], "items": ds.normalize_kr([
            {"report_nm": "매매거래정지및정지해제", "rcept_dt": date.today().strftime("%Y%m%d"), "rcept_no": "9"}])}


def test_api_detail_and_brief(tmp_path, monkeypatch):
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
    for t in ("005930", "AAPL"):
        assert c.post("/api/watchlist", json={"ticker": t}).status_code == 200
    d = c.get("/api/stocks/KR/005930").json()
    assert d["disclosures"]["ok"] and d["disclosures"]["assess"]["block"]
    assert d["cards"]["swing"]["decision"] == "매매 안 함"
    n = Fake.calls
    c.get("/api/stocks/KR/005930")
    assert Fake.calls == n                                              # 1시간 캐시
    u = c.get("/api/stocks/US/AAPL").json()["disclosures"]
    assert not u["ok"] and u["missing_key"] and "SEC_CONTACT_EMAIL" in u["text"]
    r = c.post("/api/briefs/KR")
    assert r.status_code == 200, r.text
    b = r.json()
    assert any(x["level"] == "block" for x in b["disclosures"]) and b["disclosures_missing"] == ["AAPL"]
    assert b["summary"][0].startswith("주의 공시")
