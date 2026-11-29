"""조건 저장, 판정, 신호 기록 (2단계).

- 조건이 '미충족 → 충족'으로 바뀔 때 신호 1건을 기록한다.
- 같은 조건은 같은 날짜 봉에서 한 번만 기록한다 (장중에 값이 오르내려도 중복 기록 안 함).
- 기록은 앱 화면용(data/app/signal_events.json, 최근 500건)과
  사후 검증용(journal/signals/YYYY-MM-DD.jsonl, 지우지 않음) 두 곳에 남긴다.
"""
from __future__ import annotations

import secrets
import threading
from datetime import datetime

from core.store import Store
from domains.stock import conditions as cond
from domains.stock.market import KST, MARKETS

MAX_RULES = 100
MAX_EVENTS = 500


class SignalService:
    def __init__(self, store: Store, journal: Store, prices, on_events=None, card_fn=None):
        self.store = store
        self.card_fn = card_fn          # 충족된 조건에 신호 카드(손절·목표·R:R·반증)를 붙인다
        self.journal = journal
        self.prices = prices
        self.on_events = on_events      # 새 기록이 생기면 부른다 (휴대폰 알림 등)
        self._lock = threading.Lock()

    # ---- 조건 ----
    def rules(self) -> list[dict]:
        return self.store.read("signal_rules", []) or []

    def add_rule(self, ticker: str, market: str, rule_type: str, value, n, note: str = "",
                 conds: list[dict] | None = None, style: str = "swing") -> dict:
        if style not in ("swing", "short"):
            raise ValueError("스타일은 스윙 또는 단기만 돼요.")
        if conds:
            conds, rule_type, value, n = cond.validate_group(conds), "all", None, None
        else:
            value, n = cond.validate(rule_type, value, n)
        with self._lock:
            rules = self.rules()
            if len(rules) >= MAX_RULES:
                raise ValueError(f"조건은 최대 {MAX_RULES}개까지예요.")
            rule = {
                "id": secrets.token_hex(4), "ticker": ticker, "market": market,
                "type": rule_type, "value": value, "n": n, "note": note.strip()[:60],
                "conds": conds or None, "style": style,
                "enabled": True, "created_at": _now(),
                "last_status": None, "last_logged_bar": None,
            }
            rules.append(rule)
            self.store.write("signal_rules", rules)
        return rule

    def update_rule(self, rule_id: str, enabled: bool) -> dict:
        with self._lock:
            rules = self.rules()
            for r in rules:
                if r["id"] == rule_id:
                    r["enabled"] = enabled
                    r["last_status"] = None  # 다시 켜면 현재 상태부터 새로 본다
                    self.store.write("signal_rules", rules)
                    return r
        raise KeyError(rule_id)

    def delete_rule(self, rule_id: str) -> None:
        with self._lock:
            rules = self.rules()
            left = [r for r in rules if r["id"] != rule_id]
            if len(left) == len(rules):
                raise KeyError(rule_id)
            self.store.write("signal_rules", left)

    def delete_for_stock(self, ticker: str, market: str) -> int:
        with self._lock:
            rules = self.rules()
            left = [r for r in rules if not (r["ticker"] == ticker and r["market"] == market)]
            self.store.write("signal_rules", left)
            return len(rules) - len(left)

    # ---- 판정 ----
    def evaluate_all(self, names: dict[tuple[str, str], str] | None = None) -> list[dict]:
        """켜진 조건을 모두 판정하고, 새로 충족된 것은 기록한다. 판정 결과 목록을 돌려준다."""
        names = names or {}
        with self._lock:
            rules = self.rules()
            needed = {(r["ticker"], r["market"]) for r in rules if r["enabled"]}
            quotes = self.prices.get_many(sorted(needed)) if needed else {}
            views, new_events = [], []
            for r in rules:
                currency = MARKETS[r["market"]]["currency"]
                view = {**r, "name": names.get((r["ticker"], r["market"]), r["ticker"]),
                        "text": cond.describe(r, currency), "currency": currency}
                if not r["enabled"]:
                    views.append({**view, "status": "off", "detail": "꺼짐", "bar_date": None})
                    continue
                q = quotes.get((r["ticker"], r["market"]))
                if not q or not q["ok"]:
                    res = {"status": "no_data", "bar_date": None,
                           "detail": f"가격을 못 가져왔어요: {(q or {}).get('error', '')}"}
                else:
                    bars = self.prices.bars(r["ticker"], r["market"])
                    res = cond.evaluate(r, bars, currency)
                    res["source"], res["fetched_at"], res["stale"] = q["source"], q["fetched_at"], q["stale"]
                    if res["status"] == "met" and self.card_fn is not None:
                        try:
                            res["card"] = self.card_fn(r, bars, q)
                        except Exception as exc:     # 카드 실패가 신호 기록을 막지 않게
                            res["card"] = {"ok": False, "decision": "확인 불가", "reasons": [str(exc)[:160]]}
                if (res["status"] == "met" and r.get("last_status") != "met"
                        and r.get("last_logged_bar") != res["bar_date"]):
                    new_events.append(self._event(view, res))
                    r["last_logged_bar"] = res["bar_date"]
                if res["status"] != "no_data":
                    r["last_status"] = res["status"]
                views.append({**view, **res, "last_status": r["last_status"],
                              "last_logged_bar": r["last_logged_bar"]})
            self.store.write("signal_rules", rules)
            if new_events:
                events = (self.store.read("signal_events", []) or []) + new_events
                self.store.write("signal_events", events[-MAX_EVENTS:])
                for e in new_events:
                    self.journal.append_jsonl(e["at"][:10], e)
        if new_events and self.on_events:
            try:
                self.on_events(new_events)
            except Exception:
                pass                    # 알림 실패가 신호 기록을 막지 않게
        return views

    def events(self, limit: int = 100) -> list[dict]:
        return list(reversed((self.store.read("signal_events", []) or [])[-limit:]))

    @staticmethod
    def _event(view: dict, res: dict) -> dict:
        return {
            "kind": "condition_signal",
            "at": _now(),
            "rule_id": view["id"], "ticker": view["ticker"], "market": view["market"],
            "name": view["name"], "rule": view["text"], "detail": res["detail"],
            "bar_date": res["bar_date"], "source": res.get("source"), "fetched_at": res.get("fetched_at"),
            "stale": res.get("stale", False), "style": view.get("style", "swing"), "card": res.get("card"),
            "note": "사용자 조건 충족 기록이며 매수·매도 추천이 아님",
        }


def _now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")
