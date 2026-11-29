"""승인 주문 모듈 (CLAUDE.md 2절 1번, 12절). 지금은 모의 모드만 있다.

흐름: 주문 요청 → 리스크 재계산(한도 초과면 차단) → 사용자가 웹 화면에서 PIN을 다시 입력해 승인
      → 승인 시점에 모든 안전장치를 다시 확인 → 모의 체결(모의 장부에 기록)

안전장치 (모두 필수)
- 승인은 웹 화면에서 PIN 재입력으로만. Agent·스케줄러는 PIN을 모르므로 승인할 수 없다.
- kill switch: 켜면 새 요청과 승인이 즉시 모두 막힌다. 끌 때도 PIN이 필요하다.
- 종목 화이트리스트: 목록에 있는 종목만 요청할 수 있다 (기본 비어 있음).
- 하루 주문 횟수 제한 (기본 3회, 승인·체결 기준).
- 요청은 5분 뒤 만료된다. 오래된 가격으로 승인되지 않게 한다.
- 매수는 손절가·목표가가 있어야 하고, 리스크 점검을 통과한 수량 이하만 된다 (경고가 아니라 차단).
- 일일·월간 손실 한도 도달 시 매수 차단 (risk 모듈).
- 모든 요청·승인·거절·차단·만료를 감사 로그(journal/orders/날짜.jsonl)에 남긴다.

자동 모드 (CLAUDE.md v0.4 12절 1단계, 모의 자동매매)
- 사용자가 PIN으로 켠 자동 모드에서 전략 엔진(autotrade.py, 규칙 코드)이 요청한 주문만 auto_fill 로 모의 체결한다.
- 주문 모듈이 직접 자동 모드가 켜져 있는지(auto_settings.enabled) 다시 확인한다. 꺼져 있으면 차단.
- kill switch·화이트리스트·자동 매수 하루 횟수·리스크 재계산을 똑같이 적용한다.
  청산(매도)은 위험을 줄이는 쪽이라 하루 횟수 제한에 넣지 않는다 (손절이 막히지 않게).
- 자동 모드도 모의 체결뿐이다. 실제 주문 API 호출 코드는 없다.

실계좌 모드는 구현하지 않았다. 도입하려면 12절 게이트 통과 후 사용자가 설정 파일에서 직접 켜야 한다.
"""
from __future__ import annotations

import secrets
import threading
from datetime import datetime, timedelta
from typing import Callable

from core.store import Store
from domains.stock import mock, risk
from domains.stock.market import KST

MODE = "mock"                 # 유일하게 지원하는 모드
AUTO_DEFAULT_MAX_BUYS = 4     # 자동 모의 매수 하루 횟수 기본값
REQUEST_TTL_SECONDS = 300
DEFAULTS = {"kill_switch": False, "whitelist": [], "max_orders_per_day": 3}


class OrderBlocked(Exception):
    """안전장치에 걸려 진행할 수 없음 (사용자에게 보여줄 문구)."""


class OrderService:
    def __init__(self, store: Store, audit: Store, book: mock.MockBook,
                 verify_pin: Callable[[str], bool], now: Callable[[], datetime] | None = None):
        self.store, self.audit, self.book = store, audit, book
        self.verify_pin = verify_pin
        self.now = now or (lambda: datetime.now(KST))
        self._lock = threading.Lock()

    # ---- 설정 ----
    def settings(self) -> dict:
        s = {**DEFAULTS, **(self.store.read("order_settings", {}) or {})}
        s["mode"] = MODE
        return s

    def update_settings(self, whitelist: list[str], max_orders_per_day: int) -> dict:
        if not 1 <= max_orders_per_day <= 20:
            raise OrderBlocked("하루 주문 횟수는 1~20회로 정하세요.")
        clean = sorted({w.strip().upper() for w in whitelist if w.strip()})
        for w in clean:
            if ":" not in w or w.split(":", 1)[0] not in ("KR", "US"):
                raise OrderBlocked(f"화이트리스트 형식은 KR:005930, US:AAPL 처럼 적어요 ({w}).")
        with self._lock:
            s = {**self.settings(), "whitelist": clean, "max_orders_per_day": max_orders_per_day}
            s.pop("mode", None)
            self.store.write("order_settings", s)
            self._log("order_settings_changed", {"whitelist": clean, "max_orders_per_day": max_orders_per_day})
        return self.settings()

    def set_kill_switch(self, on: bool, pin: str | None = None) -> dict:
        with self._lock:
            if not on and not self.verify_pin(pin or ""):
                raise OrderBlocked("kill switch를 끄려면 PIN이 필요해요.")
            s = self.settings()
            s["kill_switch"] = on
            s.pop("mode", None)
            self.store.write("order_settings", s)
            if on:  # 켜는 순간 대기 중인 요청도 모두 취소
                reqs = self._requests()
                for r in reqs:
                    if r["status"] == "pending":
                        r["status"], r["reason"] = "cancelled", "kill switch"
                self.store.write("order_requests", reqs)
            self._log("kill_switch_on" if on else "kill_switch_off", {})
        return self.settings()

    # ---- 요청 ----
    def _requests(self) -> list[dict]:
        return self.store.read("order_requests", []) or []

    def requests(self, limit: int = 50) -> list[dict]:
        with self._lock:
            reqs = self._expire(self._requests())
            return list(reversed(reqs))[:limit]

    def _expire(self, reqs: list[dict]) -> list[dict]:
        now = self.now()
        changed = False
        for r in reqs:
            if r["status"] == "pending" and now >= datetime.fromisoformat(r["expires_at"]):
                r["status"], r["reason"] = "expired", "5분 안에 승인되지 않음"
                self._log("order_request_expired", {"id": r["id"]})
                changed = True
        if changed:
            self.store.write("order_requests", reqs)
        return reqs

    def _orders_today(self) -> int:
        today = self.now().date().isoformat()
        return sum(1 for r in self._requests() if r["status"] == "filled_mock" and r.get("filled_at", "")[:10] == today)

    def _gate(self, ticker: str, market: str) -> None:
        s = self.settings()
        if s["kill_switch"]:
            raise OrderBlocked("kill switch가 켜져 있어 주문할 수 없어요.")
        if f"{market}:{ticker}" not in s["whitelist"]:
            raise OrderBlocked(f"{market}:{ticker} 는 화이트리스트에 없어요. 설정에서 먼저 추가하세요.")
        if self._orders_today() >= s["max_orders_per_day"]:
            raise OrderBlocked(f"오늘 주문 횟수 한도({s['max_orders_per_day']}회)에 도달했어요.")

    def create(self, order: dict, risk_result: dict | None) -> dict:
        """order: MockBook.build 결과 (가격·환율·비용 포함). risk_result: 매수일 때 리스크 점검 결과."""
        with self._lock:
            try:
                self._gate(order["ticker"], order["market"])
                self._check_risk(order, risk_result)
            except OrderBlocked as exc:
                self._log("order_request_blocked", {"order": _brief(order), "reason": str(exc)})
                raise
            now = self.now()
            req = {
                "id": secrets.token_hex(6), "mode": MODE, "status": "pending",
                "created_at": now.isoformat(timespec="seconds"),
                "expires_at": (now + timedelta(seconds=REQUEST_TTL_SECONDS)).isoformat(timespec="seconds"),
                "order": order, "risk": _risk_brief(risk_result),
            }
            reqs = self._expire(self._requests())
            reqs.append(req)
            self.store.write("order_requests", reqs[-500:])
            self._log("order_requested", {"id": req["id"], "order": _brief(order), "risk": req["risk"]})
            return req

    @staticmethod
    def _check_risk(order: dict, risk_result: dict | None) -> None:
        if order["side"] != "buy":
            return  # 매도는 위험을 줄이는 쪽이라 수량 한도 점검 대상이 아님 (보유 수량은 장부가 확인)
        if not order.get("stop") or not order.get("target") or risk_result is None:
            raise OrderBlocked("매수 요청에는 손절가와 목표가가 필요해요 (리스크 점검용).")
        problems = risk.check_qty(risk_result, order["qty"])
        if problems:
            raise OrderBlocked("한도 초과: " + " ".join(problems))

    def approve(self, req_id: str, pin: str, recheck: Callable[[dict], dict | None]) -> dict:
        """PIN 확인 후, 승인 시점에 안전장치와 리스크를 다시 확인하고 모의 체결한다."""
        with self._lock:
            reqs = self._expire(self._requests())
            req = next((r for r in reqs if r["id"] == req_id), None)
            if req is None:
                raise KeyError(req_id)
            if req["status"] != "pending":
                raise OrderBlocked(f"이 요청은 이미 '{_STATUS.get(req['status'], req['status'])}' 상태예요.")
            if not self.verify_pin(pin or ""):
                self._log("order_approve_failed_pin", {"id": req_id})
                raise OrderBlocked("PIN이 맞지 않아요.")
            order = req["order"]
            try:
                self._gate(order["ticker"], order["market"])
                self._check_risk(order, recheck(order) if order["side"] == "buy" else None)
                filled = self.book.add({**order, "id": secrets.token_hex(4), "at": self.now().isoformat(timespec="seconds"),
                                        "via": "approved_order", "request_id": req_id})
            except (OrderBlocked, mock.OrderError) as exc:
                req["status"], req["reason"] = "blocked", str(exc)
                self.store.write("order_requests", reqs)
                self._log("order_approval_blocked", {"id": req_id, "reason": str(exc)})
                raise OrderBlocked(str(exc))
            req["status"] = "filled_mock"
            req["approved_at"] = req["filled_at"] = self.now().isoformat(timespec="seconds")
            req["mock_order_id"] = filled["id"]
            self.store.write("order_requests", reqs)
            self._log("order_approved_filled_mock", {"id": req_id, "mock_order_id": filled["id"]})
            return req

    # ---- 자동 모드 (모의) ----
    def _auto_buys_today(self) -> int:
        today = self.now().date().isoformat()
        return sum(1 for o in self.book.orders() if o.get("via") == "auto_mock" and o["side"] == "buy"
                   and not o.get("voided") and o.get("at", "")[:10] == today)

    def auto_fill(self, order: dict, risk_result: dict | None, strategy_id: str, reason: str) -> dict:
        """전략 엔진의 요청을 모의 체결한다. 막히면 OrderBlocked (감사 로그에 사유)."""
        with self._lock:
            auto = self.store.read("auto_settings", {}) or {}
            try:
                if not auto.get("enabled"):
                    raise OrderBlocked("자동 모드가 꺼져 있어요.")
                s = self.settings()
                if s["kill_switch"]:
                    raise OrderBlocked("kill switch가 켜져 있어 자동 주문을 멈췄어요.")
                if f"{order['market']}:{order['ticker']}" not in s["whitelist"]:
                    raise OrderBlocked(f"{order['market']}:{order['ticker']} 는 화이트리스트에 없어요.")
                if order["side"] == "buy":
                    limit = int(auto.get("max_auto_buys_per_day", AUTO_DEFAULT_MAX_BUYS))
                    if self._auto_buys_today() >= limit:
                        raise OrderBlocked(f"오늘 자동 매수 횟수 한도({limit}회)에 도달했어요.")
                self._check_risk(order, risk_result)
                filled = self.book.add({**order, "id": secrets.token_hex(4),
                                        "at": self.now().isoformat(timespec="seconds"),
                                        "via": "auto_mock", "strategy_id": strategy_id, "auto_reason": reason})
            except (OrderBlocked, mock.OrderError) as exc:
                self._log("auto_order_blocked", {"strategy_id": strategy_id, "order": _brief(order),
                                                 "reason": str(exc)})
                raise OrderBlocked(str(exc))
            self._log("auto_filled_mock", {"strategy_id": strategy_id, "mock_order_id": filled["id"],
                                           "order": _brief(order), "risk": _risk_brief(risk_result),
                                           "reason": reason})
            return filled

    def reject(self, req_id: str) -> dict:
        with self._lock:
            reqs = self._expire(self._requests())
            req = next((r for r in reqs if r["id"] == req_id), None)
            if req is None:
                raise KeyError(req_id)
            if req["status"] == "pending":
                req["status"], req["reason"] = "rejected", "사용자가 거절"
                self.store.write("order_requests", reqs)
                self._log("order_rejected", {"id": req_id})
            return req

    def _log(self, event: str, data: dict) -> None:
        at = self.now().isoformat(timespec="seconds")
        self.audit.append_jsonl(at[:10], {"event": event, "at": at, "mode": MODE, **data})


_STATUS = {"pending": "승인 대기", "filled_mock": "모의 체결", "rejected": "거절", "expired": "만료",
           "blocked": "차단", "cancelled": "취소"}


def _brief(o: dict) -> dict:
    return {k: o.get(k) for k in ("ticker", "market", "name", "side", "qty", "price", "currency", "fx", "stop", "target")}


def _risk_brief(r: dict | None) -> dict | None:
    if not r:
        return None
    return {k: r.get(k) for k in ("qty", "rr", "binding", "expected_loss_krw", "equity_krw")}
