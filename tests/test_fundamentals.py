"""재무·밸류 테스트 (보강 4번)."""
import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import card as card_mod
from domains.stock import fundamentals as fd
from domains.stock.routes import register
from tests.test_card import trend


def row(name, cur, prev, fs="CFS"):
    return {"account_nm": name, "fs_div": fs, "thstrm_amount": cur, "frmtrm_amount": prev}


ANNUAL = [row("매출액", "300,000", "250,000"), row("영업이익", "30,000", "20,000"),
          row("당기순이익", "20,000", "15,000"), row("자본총계", "200,000", "180,000"),
          row("부채총계", "100,000", "90,000"), row("매출액", "1", "1", fs="OFS")]
QUARTER = [row("매출액", "70,000", "80,000"), row("영업이익(손실)", "-1,000", "5,000")]


def test_parse_and_summarize_kr():
    a = fd.parse_dart(ANNUAL)
    assert a["fs"] == "연결" and a["cur"]["revenue"] == 300_000 and a["prev"]["op_income"] == 20_000
    s = fd.summarize_kr(a, fd.parse_dart(QUARTER), marcap=400_000)
    assert s["per"] == pytest.approx(20) and s["pbr"] == pytest.approx(2) and s["roe"] == pytest.approx(10)
    assert s["debt_ratio"] == pytest.approx(50) and s["revenue_yoy"] == pytest.approx(20)
    assert s["q_revenue_yoy"] == pytest.approx(-12.5) and s["q_op_yoy"] == pytest.approx(-120)   # 흑자→적자 전환
    a2 = fd.assess(s)
    assert any("분기 영업손실" in w for w in a2["warn"]) and any("매출" in w for w in a2["warn"])
    assert fd.summarize_kr(a, None, None)["per"] is None                            # 시가총액 없으면 PER 없음
    assert fd.parse_dart([row("매출액", "1", "1", fs="OFS")])["fs"] == "별도"


def test_summarize_us_and_assess():
    s = fd.summarize_us({"trailingPE": 30.5, "priceToBook": 45.0, "returnOnEquity": 1.5, "debtToEquity": 250,
                         "revenueGrowth": 0.05, "earningsGrowth": 0.3, "netIncomeToCommon": 1e11, "marketCap": 3e12})
    assert s["per"] == 30.5 and s["roe"] == pytest.approx(150) and s["q_op_yoy"] == pytest.approx(30)
    a = fd.assess(s)
    assert any("부채/자본" in w for w in a["warn"]) and a["good"]
    assert "PER 30.5" in fd.describe(s, a)


def test_card_fundamentals():
    warn = {"ok": True, "assess": {"warn": ["최근 연간 순손실 (적자)"], "good": []}}
    c = card_mod.build(trend(), "KRW", "swing", fundamentals=warn)
    assert c["decision"] == "후보" and any("적자" in x for x in c["data_limits"])
    c2 = card_mod.build(trend(), "KRW", "swing", fundamentals={"ok": False, "text": "재무 확인 불가 (DART_API_KEY 없음)"})
    assert any("DART_API_KEY" in x for x in c2["data_limits"])


class Fake:
    calls = 0

    def bars(self, t, m, days=270):
        return trend()

    def name(self, t, m):
        return t

    def fundamentals(self, t, m):
        Fake.calls += 1
        if m == "KR":
            raise KeyError("DART_API_KEY 없음 (.env에 넣으면 켜져요)")
        return {"summary": fd.summarize_us({"trailingPE": 25.0, "netIncomeToCommon": -5.0}),
                "period": "최근 12개월", "source": fd.SOURCE["US"]}


def test_api_detail(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    for t in ("005930", "AAPL"):
        assert c.post("/api/watchlist", json={"ticker": t}).status_code == 200
    k = c.get("/api/stocks/KR/005930").json()["fundamentals"]
    assert not k["ok"] and k["missing_key"]
    d = c.get("/api/stocks/US/AAPL").json()
    u = d["fundamentals"]
    assert u["ok"] and u["summary"]["per"] == 25.0 and "적자" in u["text"]
    assert any("재무 주의" in x for x in d["cards"]["swing"]["data_limits"])
    n = Fake.calls
    c.get("/api/stocks/US/AAPL")
    assert Fake.calls == n                                              # 하루 캐시
