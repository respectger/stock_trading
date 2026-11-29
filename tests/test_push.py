"""휴대폰 알림(웹 푸시) 테스트. 실제 푸시 서비스로는 보내지 않는다 (가짜 세션)."""
import io
import json
import struct
import zipfile

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import encode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi.testclient import TestClient

from core import webpush
from core.config import load_settings
from core.web import create_app
from domains.stock.routes import register

ENDPOINT = "https://fcm.googleapis.com/fcm/send/abc123"


def make_browser():
    """브라우저 쪽 키 (테스트에서 암호문을 직접 풀어 보기 위해)."""
    ua = ec.generate_private_key(ec.SECP256R1())
    auth = b"0123456789abcdef"
    sub = {"endpoint": ENDPOINT, "keys": {"p256dh": webpush.b64u(webpush._point(ua.public_key())),
                                          "auth": webpush.b64u(auth)}}
    return ua, auth, sub


def decrypt(body: bytes, ua, auth: bytes) -> bytes:
    """RFC 8291 브라우저 쪽 복호화 (서버 구현과 따로 짠 검증용)."""
    salt, rs, idlen = body[:16], struct.unpack(">I", body[16:20])[0], body[20]
    as_public = body[21:21 + idlen]
    assert rs == 4096 and idlen == 65
    ua_public = webpush._point(ua.public_key())
    ecdh = ua.exchange(ec.ECDH(), ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), as_public))
    ikm = webpush._hkdf_expand(webpush._hkdf_extract(auth, ecdh), b"WebPush: info\x00" + ua_public + as_public, 32)
    prk = webpush._hkdf_extract(salt, ikm)
    cek = webpush._hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = webpush._hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    plain = AESGCM(cek).decrypt(nonce, body[21 + idlen:], None)
    assert plain.endswith(b"\x02")
    return plain[:-1]


def test_rfc8291_example_vector():
    # RFC 8291 부록 A 의 예시 값으로 결과가 똑같이 나오는지 확인
    ua_priv = int.from_bytes(webpush.unb64u("q1dXpw3UpT5VOmu_cf_v6ih07Aems3njxI-JWgLcM94"), "big")
    as_priv = int.from_bytes(webpush.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big")
    as_key = ec.derive_private_key(as_priv, ec.SECP256R1())
    ua_key = ec.derive_private_key(ua_priv, ec.SECP256R1())
    body = webpush.encrypt(b"When I grow up, I want to be a watermelon",
                           webpush.b64u(webpush._point(ua_key.public_key())), "BTBZMqHH6r4Tts7J_aSIgg",
                           salt=webpush.unb64u("DGv6ra1nlYgDCS1FRnbzlw"), server_key=as_key)
    assert webpush.b64u(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmYWAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQexSgSxsj_Qulcy4a-fN")


def test_round_trip_and_vapid():
    ua, auth, sub = make_browser()
    key = ec.generate_private_key(ec.SECP256R1())
    assert decrypt(webpush.encrypt("한글 알림".encode(), sub["keys"]["p256dh"], sub["keys"]["auth"]), ua, auth) \
        == "한글 알림".encode()
    header = webpush.vapid_header(ENDPOINT, key, now=1_800_000_000)
    t, k = header.removeprefix("vapid t=").split(", k=")
    assert k == webpush.public_key_b64(key)
    head, claims, sig = t.split(".")
    assert json.loads(webpush.unb64u(claims)) == {"aud": "https://fcm.googleapis.com",
                                                   "exp": 1_800_043_200, "sub": webpush.VAPID_SUB}
    raw = webpush.unb64u(sig)
    key.public_key().verify(encode_dss_signature(int.from_bytes(raw[:32], "big"), int.from_bytes(raw[32:], "big")),
                            f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))


def test_endpoint_allowlist():
    assert webpush.allowed_endpoint("https://web.push.apple.com/QG9x")
    assert webpush.allowed_endpoint("https://updates.push.services.mozilla.com/wpush/v2/x")
    for bad in ["http://fcm.googleapis.com/x", "https://evil.com/fcm.googleapis.com",
                "https://fcm.googleapis.com.evil.com/x", "https://127.0.0.1/x", "", "file:///etc/passwd"]:
        assert not webpush.allowed_endpoint(bad)


class FakeSession:
    def __init__(self, code=201):
        self.code, self.calls = code, []

    def post(self, url, data, timeout, headers):
        self.calls.append((url, data, headers))
        return type("R", (), {"status_code": self.code})()


class Fake:
    def bars(self, t, m):
        c = 50_000.0
        return [{"date": "2026-11-26", "open": c, "high": c, "low": c, "close": c, "volume": 1.0},
                {"date": "2026-11-27", "open": c, "high": c, "low": c, "close": c, "volume": 1.0}]

    def name(self, t, m):
        return "삼성전자"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    session = FakeSession()
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders",
                                                    push_session=session)])
    push = app.state.push
    monkeypatch.setattr(push, "send_async", push.send_all)     # 테스트에선 바로 보냄
    c = TestClient(app)
    return c, session, app, tmp_path


def test_push_api_requires_login(env):
    c, *_ = env
    assert c.get("/api/push/key").status_code == 401
    assert c.post("/api/push/test").status_code == 401


def test_subscribe_test_and_signal_notification(env):
    c, session, app, tmp_path = env
    c.post("/api/login", json={"pin": "2468"})
    key = c.get("/api/push/key").json()
    assert len(webpush.unb64u(key["public_key"])) == 65 and key["count"] == 0
    assert (tmp_path / "app" / "vapid_private.pem").exists()
    assert c.post("/api/push/test").status_code == 400                 # 구독 없음

    ua, auth, sub = make_browser()
    bad = {**sub, "endpoint": "https://evil.example.com/x"}
    assert c.post("/api/push/subscribe", json={"subscription": bad}).status_code == 400
    assert c.post("/api/push/subscribe", json={"subscription": sub, "label": "iPhone"}).json() == {"count": 1}
    assert c.post("/api/push/subscribe", json={"subscription": sub}).json() == {"count": 1}   # 같은 기기 중복 없음

    assert c.post("/api/push/test").json() == {"sent": 1, "removed": 0, "failed": 0}
    url, body, headers = session.calls[-1]
    assert url == ENDPOINT and headers["Content-Encoding"] == "aes128gcm" and headers["Authorization"].startswith("vapid t=")
    assert json.loads(decrypt(body, ua, auth))["title"] == "테스트 알림"

    # 조건이 새로 충족되면 알림 1건, 같은 봉에서 다시 확인해도 또 보내지 않음
    c.post("/api/watchlist", json={"ticker": "005930"})
    c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "price_above", "value": 1})
    n = len(session.calls)
    c.get("/api/signals")
    assert len(session.calls) == n + 1
    msg = json.loads(decrypt(session.calls[-1][1], ua, auth))
    assert msg["title"] == "삼성전자 조건 충족" and "추천 아님" in msg["body"] and msg["url"] == "/#signals"
    c.get("/api/signals")
    assert len(session.calls) == n + 1

    # 백업에는 알림 키·구독 정보가 들어가지 않음
    names = zipfile.ZipFile(io.BytesIO(c.get("/api/backup.zip").content)).namelist()
    assert not any("vapid" in x or "push_subscriptions" in x for x in names)

    # 휴대폰에서 구독이 끝나면(410) 자동 정리
    session.code = 410
    assert c.post("/api/push/test").json()["removed"] == 1
    assert c.get("/api/push/key").json()["count"] == 0


def test_unsubscribe_and_failure_does_not_block_signals(env):
    c, session, app, _ = env
    c.post("/api/login", json={"pin": "2468"})
    _, _, sub = make_browser()
    c.post("/api/push/subscribe", json={"subscription": sub})
    assert c.post("/api/push/unsubscribe", json={"endpoint": ENDPOINT}).json() == {"count": 0}

    c.post("/api/push/subscribe", json={"subscription": sub})
    session.post = lambda *a, **k: (_ for _ in ()).throw(ConnectionError("down"))
    c.post("/api/watchlist", json={"ticker": "005930"})
    c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "price_above", "value": 1})
    r = c.get("/api/signals")
    assert r.status_code == 200 and len(app.state.signals.events()) == 1   # 알림 실패해도 기록은 남음
