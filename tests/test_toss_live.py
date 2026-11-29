"""토스 조회 연결: 현재가 덧씌우기, 실패 시 공개 시세로 돌아가기, 내 실제 보유 읽기 (가짜 토스)."""
import json

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock import toss_live as tl
from domains.stock.prices import overlay_live
from domains.stock.routes import register
from tests.test_backtest import rand_bars
from domains.stock.toss_client import TossError


class FakeToss:
    """TossReadClient 와 같은 조회 메서드만 가진 가짜. 주문 메서드는 없다."""

    def __init__(self, fail=None):
        self.calls = []
        self.fail = fail

    def _go(self, name):
        self.calls.append(name)
        if self.fail:
            raise self.fail

    def prices(self, symbols):
        self._go(("prices", tuple(symbols)))
        out = {"005930": ("181000", "KRW"), "AAPL": ("360.10", "USD"), "BRK.B": ("500", "USD"), "MSFT": ("1", "KRW")}
        return [{"symbol": s, "timestamp": "2026-11-30T10:00:00.123+09:00", "lastPrice": out[s][0],
                 "currency": out[s][1]} for s in symbols if s in out]

    def accounts(self):
        self._go("accounts")
        return [{"accountSeq": 1, "accountNo": "123-45-678901", "accountType": "BROKERAGE"}]

    def holdings(self, seq):
        self._go(("holdings", seq))
        # 2026-11-29 사용자 PC에서 확인한 맨 위 필드 모양 (items 안 모양은 보유 0종목이라 미확인)
        return {"totalPurchaseAmount": {"krw": "2100000", "usd": "1575"},
                "marketValue": {"amount": {"krw": "2610000", "usd": "1957"},
                                "amountAfterCost": {"krw": "2600000", "usd": "1950"}},
                "profitLoss": {"amount": {"krw": "510000", "usd": "382"},
                               "amountAfterCost": {"krw": "500000", "usd": "375"}, "rate": "24.28", "rateAfterCost": "23.8"},
                "dailyProfitLoss": {"amount": {"krw": "-12000", "usd": "-9"}, "rate": "-0.46"},
                "items": [{"symbol": "005930", "name": "삼성전자", "quantity": "10", "averagePrice": "150000",
                           "currentPrice": "181000", "currency": "KRW"},
                          {"symbol": "AAPL", "name": "Apple", "quantity": "2", "averagePrice": "300",
                           "currency": "USD"}]}


class Clock:
    def __init__(self):
        self.t = 1_000_000.0

    def __call__(self):
        return self.t


def test_disabled_without_keys():
    def no_keys():
        raise ValueError("키 없음")
    live = tl.TossLive(no_keys)
    assert live.status()["configured"] is False
    live.prefetch([("005930", "KR")])
    assert live.price("005930", "KR") is None
    assert live.holdings()["ok"] is False and "키" in live.holdings()["error"]


def test_prefetch_batches_and_caches():
    fake, clock = FakeToss(), Clock()
    live = tl.TossLive(lambda: fake, clock)
    live.prefetch([("005930", "KR"), ("AAPL", "US"), ("BRK-B", "US")])
    assert fake.calls == [("prices", ("005930", "AAPL", "BRK.B"))]      # 한 번에, 토스 형식 코드
    assert live.price("005930", "KR")["price"] == 181000.0
    assert live.price("BRK-B", "US")["price"] == 500.0
    assert len(fake.calls) == 1                                           # 캐시 사용
    clock.t += tl.PRICE_TTL + 1
    live.price("005930", "KR")
    assert len(fake.calls) == 2
    assert live.price("MSFT", "US") is None                              # 통화가 다르면 쓰지 않음


def test_failure_cools_down():
    fake, clock = FakeToss(fail=TossError(403, "forbidden", "허용 IP 아님")), Clock()
    live = tl.TossLive(lambda: fake, clock)
    assert live.price("005930", "KR") is None
    assert live.price("005930", "KR") is None
    assert len(fake.calls) == 1                                           # 쉬는 동안 다시 묻지 않음
    st = live.status()
    assert st["configured"] and not st["ok"] and "403" in st["error"] and st["retry_in_sec"] > 0
    clock.t += tl.COOLDOWN + 1
    fake.fail = None
    assert live.price("005930", "KR")["price"] == 181000.0
    assert live.status()["ok"]


def test_overlay_prev_close():
    res = {"ok": True, "source": "x", "quote": {"price": 179500.0, "prev_close": 171500.0, "bar_date": "2026-11-27"}}
    hit = {"price": 181000.0, "at": "2026-11-30T10:00:00+09:00", "fetched_at": "t"}
    q = overlay_live(res, hit, "KR")["quote"]          # 오늘 봉이 아직 없음 → 마지막 종가가 전일 종가
    assert q["prev_close"] == 179500.0 and q["change"] == 1500.0
    res["quote"]["bar_date"] = "2026-11-30"            # 오늘 봉이 이미 있음 → 그 전 봉
    o = overlay_live(res, hit, "KR")
    assert o["quote"]["prev_close"] == 171500.0 and o["price_source"] == "토스증권 Open API"
    # 국내 가격제한폭(±30%)을 넘게 다르면 쓰지 않음
    assert "price_source" not in overlay_live(res, {"price": 300000.0, "at": "2026-11-30T10:00:00+09:00"}, "KR")
    # 미국: 한국시간 30일 10시 = 뉴욕 29일 → 29일 봉이 있으면 그 전 봉이 전일 종가
    res2 = {"ok": True, "source": "y", "quote": {"price": 350.0, "prev_close": 340.0, "bar_date": "2026-11-29"}}
    assert overlay_live(res2, {"price": 351.0, "at": "2026-11-30T10:00:00+09:00"}, "US")["quote"]["prev_close"] == 340.0


def test_normalize_holding_fills_from_parts():
    h = tl.normalize_holding({"symbol": "AAPL", "quantity": "2", "averagePrice": "300", "currentPrice": "330"})
    assert h["value"] == 660 and h["cost"] == 600 and h["pnl"] == 60 and h["pnl_pct"] == pytest.approx(10)
    assert h["market"] == "US"
    assert tl.normalize_holding({"symbol": "005930"})["pnl"] is None       # 모르면 비워 둠 (추정 안 함)
    # 금액 객체 {amount: {krw, usd}} 는 종목 통화로 읽음
    us = tl.normalize_holding({"symbol": "AAPL", "quantity": "1",
                               "marketValue": {"amount": {"krw": "480000", "usd": "359"}},
                               "totalPurchaseAmount": {"krw": "400000", "usd": "300"}})
    assert us["currency"] == "USD" and us["value"] == 359 and us["cost"] == 300 and us["pnl"] == 59
    assert tl.summary_of([]) is None and tl.summary_of({"items": []}) is None
    assert tl.mask("123-45-678901") == "••••8901"


class Fake:
    def bars(self, t, m, days=270):
        bars = rand_bars(min(days, 300), seed=5, start=50_000 if m == "KR" else 150)
        last = 180_000 if m == "KR" else 359.0            # 가짜 토스 현재가 근처로 맞춤
        k = last / bars[-1]["close"]
        return [{**b, **{f: b[f] * k for f in ("open", "high", "low", "close")}} for b in bars]

    def name(self, t, m):
        return {"005930": "삼성전자", "AAPL": "Apple"}.get(t, t)


@pytest.fixture
def app_client(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    fake = FakeToss()
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    reports_dir=tmp_path / "reports", toss_factory=lambda: fake)])
    c = TestClient(app)
    assert c.get("/api/toss/holdings").status_code == 401
    c.post("/api/login", json={"pin": "2468"})
    return c, fake, tmp_path


def test_watchlist_uses_toss_price(app_client):
    c, fake, _ = app_client
    for t in ("005930", "AAPL"):
        assert c.post("/api/watchlist", json={"ticker": t}).status_code == 200
    items = c.get("/api/watchlist").json()["items"]
    kr = next(i for i in items if i["ticker"] == "005930")
    assert kr["quote"]["price"] == 181000.0 and kr["price_source"] == "토스증권 Open API"
    assert kr["source"].startswith("FinanceDataReader")                    # 일봉 출처는 그대로 표기
    assert sum(1 for x in fake.calls if x[0] == "prices") == 2              # 추가할 때 1번씩, 목록은 캐시


def test_holdings_api_masks_account(app_client, tmp_path):
    c, fake, tmp = app_client
    r = c.get("/api/toss/holdings").json()
    assert r["ok"] and len(r["items"]) == 2 and r["accounts"][0]["label"] == "••••8901"
    assert "678901" not in json.dumps(r, ensure_ascii=False)
    assert r["totals"]["KRW"]["pnl"] == 310000.0 and r["totals"]["USD"]["missing"] == 1
    assert "주문은 나가지 않아요" in r["note"]
    sm = r["summaries"][0]
    assert sm["value"] == 2610000 and sm["pnl_after_cost"] == 500000 and sm["daily_pnl"] == -12000
    assert sm["pnl_pct"] == pytest.approx(510000 / 2100000 * 100) and sm["account"] == "••••8901"
    # 보유는 파일에 저장하지 않는다
    assert not any("678901" in p.read_text(encoding="utf-8", errors="ignore")
                   for p in tmp.rglob("*") if p.is_file())
    st = c.get("/api/toss/status").json()
    assert st["configured"] and st["ok"]
    assert c.post("/api/toss/retry").json()["checked"] is True


def test_toss_failure_falls_back(app_client):
    c, fake, _ = app_client
    fake.fail = TossError(403, "forbidden", "허용 IP 아님")
    assert c.post("/api/watchlist", json={"ticker": "005930"}).status_code == 200
    it = c.get("/api/watchlist").json()["items"][0]
    assert it["ok"] and "price_source" not in it                          # 공개 시세로 동작
    h = c.get("/api/toss/holdings").json()
    assert h["ok"] is False and "403" in h["error"]
