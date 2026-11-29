"""알림 구독 저장과 전송 (공통 틀). 도메인은 send_all 만 부르면 된다."""
from __future__ import annotations

import threading
from datetime import datetime
from pathlib import Path

from core import webpush
from core.store import Store

MAX_SUBS = 10


class PushService:
    def __init__(self, store: Store, key_path: Path, session=None):
        self.store = store
        self.key = webpush.load_or_create_key(key_path)
        self.session = session
        self._lock = threading.Lock()

    @property
    def public_key(self) -> str:
        return webpush.public_key_b64(self.key)

    def subs(self) -> list[dict]:
        return self.store.read("push_subscriptions", []) or []

    def subscribe(self, sub: dict, label: str = "") -> int:
        endpoint = sub.get("endpoint", "")
        keys = sub.get("keys") or {}
        if not webpush.allowed_endpoint(endpoint) or not keys.get("p256dh") or not keys.get("auth"):
            raise ValueError("알림 구독 정보가 올바르지 않아요.")
        with self._lock:
            subs = [s for s in self.subs() if s["endpoint"] != endpoint]
            subs.append({"endpoint": endpoint, "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
                         "label": label[:40], "created_at": datetime.now().isoformat(timespec="seconds")})
            self.store.write("push_subscriptions", subs[-MAX_SUBS:])
            return len(subs[-MAX_SUBS:])

    def unsubscribe(self, endpoint: str) -> None:
        with self._lock:
            self.store.write("push_subscriptions", [s for s in self.subs() if s["endpoint"] != endpoint])

    def send_all(self, title: str, body: str, url: str = "/") -> dict:
        sent, removed, failed = 0, 0, 0
        for s in self.subs():
            try:
                code = webpush.send(s, {"title": title, "body": body, "url": url}, self.key, self.session)
            except Exception:
                failed += 1
                continue
            if code in (404, 410):          # 브라우저에서 구독이 끝남 → 정리
                self.unsubscribe(s["endpoint"])
                removed += 1
            elif 200 <= code < 300:
                sent += 1
            else:
                failed += 1
        return {"sent": sent, "removed": removed, "failed": failed}

    def send_async(self, title: str, body: str, url: str = "/") -> None:
        threading.Thread(target=self.send_all, args=(title, body, url), daemon=True).start()
