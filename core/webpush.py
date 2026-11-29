"""웹 푸시 (RFC 8030 전송, RFC 8291 암호화 aes128gcm, RFC 8292 VAPID).

외부 라이브러리 없이 cryptography 만으로 구현했다 (pywebpush 는 Windows에서 빌드 문제가 있어서).
- VAPID 키는 처음 실행 때 data/app/vapid_private.pem 에 만들어 둔다 (GitHub·백업 제외).
- 알림 내용은 휴대폰 브라우저만 풀 수 있게 암호화되어 푸시 서비스(Apple/Google 등)를 거쳐 간다.
- SSRF 방지를 위해 알려진 푸시 서비스 주소로만 보낸다.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import time
from pathlib import Path
from urllib.parse import urlparse

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

# 알림을 보낼 수 있는 푸시 서비스 (브라우저가 정해 주는 주소)
PUSH_HOST_SUFFIXES = ("fcm.googleapis.com", "push.apple.com", "push.services.mozilla.com",
                      "notify.windows.com", "updates.push.services.mozilla.com")
VAPID_SUB = "mailto:noreply@example.com"   # 개인 연락처를 넣지 않는다


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _point(pub: ec.EllipticCurvePublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def load_or_create_key(path: Path) -> ec.EllipticCurvePrivateKey:
    path = Path(path)
    if path.exists():
        return serialization.load_pem_private_key(path.read_bytes(), password=None)
    key = ec.generate_private_key(ec.SECP256R1())
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                       serialization.NoEncryption()))
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return key


def public_key_b64(key: ec.EllipticCurvePrivateKey) -> str:
    """브라우저 pushManager.subscribe 의 applicationServerKey."""
    return b64u(_point(key.public_key()))


def allowed_endpoint(endpoint: str) -> bool:
    u = urlparse(endpoint or "")
    host = (u.hostname or "").lower()
    return u.scheme == "https" and any(host == s or host.endswith("." + s) for s in PUSH_HOST_SUFFIXES)


def vapid_header(endpoint: str, key: ec.EllipticCurvePrivateKey, now: float | None = None) -> str:
    u = urlparse(endpoint)
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": int((now or time.time()) + 12 * 3600), "sub": VAPID_SUB}
    signing_input = (b64u(json.dumps({"typ": "JWT", "alg": "ES256"}, separators=(",", ":")).encode()) + "." +
                     b64u(json.dumps(claims, separators=(",", ":")).encode()))
    r, s = decode_dss_signature(key.sign(signing_input.encode(), ec.ECDSA(hashes.SHA256())))
    jwt = signing_input + "." + b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={jwt}, k={public_key_b64(key)}"


def _hkdf_extract(salt: bytes, ikm: bytes) -> bytes:
    return hmac.new(salt, ikm, hashlib.sha256).digest()


def _hkdf_expand(prk: bytes, info: bytes, length: int) -> bytes:
    return hmac.new(prk, info + b"\x01", hashlib.sha256).digest()[:length]


def encrypt(payload: bytes, p256dh: str, auth: str, salt: bytes | None = None,
            server_key: ec.EllipticCurvePrivateKey | None = None) -> bytes:
    """RFC 8291 aes128gcm 본문 (헤더 + 암호문, 레코드 1개)."""
    if len(payload) > 3000:
        raise ValueError("알림 내용이 너무 길어요.")
    ua_public = unb64u(p256dh)
    auth_secret = unb64u(auth)
    ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    as_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _point(as_key.public_key())
    ecdh = as_key.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf_expand(_hkdf_extract(auth_secret, ecdh), b"WebPush: info\x00" + ua_public + as_public, 32)
    salt = salt or os.urandom(16)
    prk = _hkdf_extract(salt, ikm)
    cek = _hkdf_expand(prk, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf_expand(prk, b"Content-Encoding: nonce\x00", 12)
    ciphertext = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    return salt + struct.pack(">I", 4096) + bytes([len(as_public)]) + as_public + ciphertext


def send(subscription: dict, data: dict, key: ec.EllipticCurvePrivateKey, session=None, ttl: int = 3600) -> int:
    """알림 1건 전송. HTTP 상태 코드를 돌려준다 (404·410 이면 구독이 끝난 것)."""
    endpoint = subscription["endpoint"]
    if not allowed_endpoint(endpoint):
        raise ValueError("알려진 푸시 서비스 주소가 아니에요.")
    body = encrypt(json.dumps(data, ensure_ascii=False).encode(), subscription["keys"]["p256dh"],
                   subscription["keys"]["auth"])
    if session is None:
        import requests
        session = requests
    r = session.post(endpoint, data=body, timeout=10, headers={
        "Authorization": vapid_header(endpoint, key), "Content-Encoding": "aes128gcm",
        "Content-Type": "application/octet-stream", "TTL": str(ttl), "Urgency": "high"})
    return r.status_code
