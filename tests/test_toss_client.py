"""토스 조회 전용 클라이언트 테스트. 실제 토스에는 접속하지 않고 가짜 응답을 쓴다."""
import inspect

import pytest

from domains.stock import toss_client as tc


class Resp:
    def __init__(self, status, body, headers=None):
        self.status_code, self._body, self.headers = status, body, headers or {}

    def json(self):
        return self._body


class FakeSession:
    def __init__(self, script=None):
        self.calls = []
        self.script = list(script or [])
        self.tokens = 0

    def request(self, method, url, params=None, data=None, headers=None, timeout=None):
        self.calls.append({"method": method, "url": url, "params": params, "data": data, "headers": headers})
        if url.endswith("/oauth2/token"):
            self.tokens += 1
            return Resp(200, {"access_token": f"tok{self.tokens}", "token_type": "Bearer", "expires_in": 86400})
        if self.script:
            return self.script.pop(0)
        return Resp(200, {"result": [{"symbol": "005930", "lastPrice": "70000", "currency": "KRW"}]})


class Clock:
    def __init__(self):
        self.t = 1000.0
        self.slept = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.slept.append(s)
        self.t += s


def client(session, clock=None):
    clock = clock or Clock()
    return tc.TossReadClient("id-123", "secret-456", session=session, clock=clock.now, sleep=clock.sleep)


def test_token_request_and_reuse():
    s = FakeSession()
    c = client(s)
    assert c.prices(["005930", "aapl"])[0]["symbol"] == "005930"
    c.prices(["005930"])
    assert s.tokens == 1                                       # 토큰 재사용
    tok = s.calls[0]
    assert tok["method"] == "POST" and tok["data"]["grant_type"] == "client_credentials"
    get = s.calls[1]
    assert get["method"] == "GET" and get["url"].endswith("/api/v1/prices")
    assert get["params"] == {"symbols": "005930,AAPL"} and get["headers"]["Authorization"] == "Bearer tok1"


def test_only_get_and_single_post_path():
    s = FakeSession()
    c = client(s)
    c.candles("005930", count=5)
    c.exchange_rate()
    c.holdings("12345")
    methods = {(x["method"], x["url"].split("tossinvest.com")[1]) for x in s.calls}
    assert all(m == "GET" for m, p in methods if p != "/oauth2/token")
    assert {p for m, p in methods if m == "POST"} == {"/oauth2/token"}
    assert s.calls[-1]["headers"]["X-Tossinvest-Account"] == "12345"


@pytest.mark.parametrize("path", ["/api/v1/orders", "/api/v1/conditional-orders", "/api/v1/ORDERS/1",
                                  "/api/v1/order-history", "/api/v1/unknown", "/oauth2/token"])
def test_blocked_paths(path):
    s = FakeSession()
    with pytest.raises(tc.BlockedRequest):
        client(s)._get(path)
    assert s.calls == []                                       # 아무것도 보내지 않음


def test_no_order_methods_or_other_http_verbs_in_source():
    src = inspect.getsource(tc)
    public = [n for n in dir(tc.TossReadClient) if not n.startswith("_")]
    assert not any("order" in n.lower() for n in public)
    for verb in ('"PUT"', '"DELETE"', '"PATCH"', ".post(", ".put(", ".delete("):
        assert verb not in src
    assert src.count('"POST"') == 1                            # 토큰 발급 한 곳


def test_secrets_not_exposed():
    c = client(FakeSession())
    assert "secret-456" not in repr(c) and "id-123" not in repr(c)
    with pytest.raises(ValueError):
        tc.TossReadClient("", "", session=FakeSession())


def test_rate_limit_waits_within_group():
    clock = Clock()
    s = FakeSession()
    c = client(s, clock)
    for _ in range(5):
        c.stocks(["005930"])                                   # STOCK 5/s × 0.8 = 4/s
    assert clock.slept and clock.t > 1000.9


def test_429_retry_after_then_success():
    clock = Clock()
    s = FakeSession([Resp(429, {}, {"Retry-After": "2"}), Resp(200, {"result": {"rate": 1400}})])
    assert client(s, clock).exchange_rate()["rate"] == 1400
    assert 2.0 in clock.slept


def test_401_reissues_token_once():
    s = FakeSession([Resp(401, {"error": {"code": "token-revoked", "message": "x"}}), Resp(200, {"result": []})])
    assert client(s).accounts() == []
    assert s.tokens == 2


def test_error_shapes():
    s = FakeSession([Resp(400, {"error": {"code": "invalid-request", "message": "symbols 개수"}})])
    with pytest.raises(tc.TossError) as e:
        client(s).prices(["005930"])
    assert e.value.status == 400 and e.value.code == "invalid-request"


def test_token_403_hint_about_ip():
    class Deny(FakeSession):
        def request(self, method, url, **kw):
            return Resp(403, {"error": "access_denied", "error_description": "IP address not allowed"})
    with pytest.raises(tc.TossError) as e:
        client(Deny()).prices(["005930"])
    assert e.value.status == 403 and "IP" in str(e.value)


def test_input_validation():
    c = client(FakeSession())
    for bad in (lambda: c.prices([]), lambda: c.prices(["A" * 3] * 201), lambda: c.prices(["005930;DROP"]),
                lambda: c.candles("005930", interval="5m"), lambda: c.candles("005930", count=500),
                lambda: c.stocks_all("KRX"), lambda: c.market_calendar("JP")):
        with pytest.raises(ValueError):
            bad()
