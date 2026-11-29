"""PIN 로그인. 로그인하면 서명된 쿠키를 주고, 5번 틀리면 5분간 잠근다."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import time
from pathlib import Path

COOKIE_NAME = "st_session"
SESSION_DAYS = 30
MAX_FAILS = 5
LOCK_SECONDS = 300


class PinAuth:
    def __init__(self, pin: str, secret_path: Path):
        self._pin = pin
        self._secret = self._load_secret(Path(secret_path))
        self._fails = 0
        self._locked_until = 0.0

    @staticmethod
    def _load_secret(path: Path) -> bytes:
        # 쿠키 서명용 무작위 값. data/app/ 에만 있고 GitHub에는 올라가지 않는다.
        if path.exists():
            return path.read_bytes()
        path.parent.mkdir(parents=True, exist_ok=True)
        value = secrets.token_bytes(32)
        path.write_bytes(value)
        return value

    def _sign(self, payload: str) -> str:
        # PIN이 바뀌면 기존 로그인은 모두 무효가 되도록 PIN도 서명에 섞는다.
        key = self._secret + self._pin.encode()
        return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()

    def locked_seconds(self) -> int:
        return max(0, int(self._locked_until - time.time()))

    def check_pin(self, pin: str) -> bool:
        if self.locked_seconds() > 0:
            return False
        if hmac.compare_digest(pin.encode(), self._pin.encode()):
            self._fails = 0
            return True
        self._fails += 1
        if self._fails >= MAX_FAILS:
            self._fails = 0
            self._locked_until = time.time() + LOCK_SECONDS
        return False

    def make_token(self) -> str:
        expires = str(int(time.time()) + SESSION_DAYS * 86400)
        raw = f"{expires}.{self._sign(expires)}"
        return base64.urlsafe_b64encode(raw.encode()).decode()

    def verify_token(self, token: str | None) -> bool:
        if not token:
            return False
        try:
            expires, sig = base64.urlsafe_b64decode(token.encode()).decode().split(".", 1)
        except Exception:
            return False
        if not hmac.compare_digest(sig, self._sign(expires)):
            return False
        return expires.isdigit() and int(expires) > time.time()
