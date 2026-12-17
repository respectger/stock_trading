"""모의 자동매매 엔진 (CLAUDE.md v0.4 12절 1단계).

사용자가 PIN으로 자동 모드를 켜면, 앱이 켜져 있는 동안 정해진 주기마다 전략을 확인하고
승인 없이 **모의 체결**까지 한다. 실제 주문은 보내지 않는다. 판단은 LLM이 아닌 아래 규칙 코드만 한다.

전략 = 사용자가 만든 조건 1개 + 손절 % + 목표 % + 최대 보유일 (백테스트와 같은 규칙)
- 등록할 때 백테스트에서 검증 구간·확인 구간 수익이 모두 플러스여야 받는다 (12절 0단계 게이트, routes 에서 확인).
- 진입: 어제(마지막 완성 일봉) 종가에 조건이 '미충족 → 충족'으로 바뀌었으면, 오늘 장 시작 후
  entry_window_min 분 안에 현재가로 모의 매수. 같은 신호 봉은 한 번만 쓴다. 수량은 리스크 점검(3절)으로 계산.
- 청산: 현재가가 손절가 이하 / 목표가 이상 / 보유 거래일 수가 최대 보유일에 도달하면 현재가로 모의 매도.
  (백테스트는 손절·목표가 그 가격에 체결된다고 보지만, 여기서는 확인한 시점의 현재가로 체결한다.)

안전장치
- kill switch 켜짐, 자동 모드 꺼짐, 화이트리스트 밖, 자동 매수 하루 횟수 초과 → 주문 모듈(order_service)이 차단.
- 일일 손실 2% 도달 → 리스크 점검이 신규 매수를 막는다. 청산은 계속한다.
- 월간 손실 6% 도달, 3회 연속 오류 → 자동 모드를 끄고(강등) 알린다. 월간 한도에 걸린 달에는 다시 켤 수 없다.
- 가격이 지연(stale)이거나 오늘 봉이 없거나 전일 종가 대비 max_gap_pct 이상 튀면 → 그 전략은 이번 주기 건너뜀.
- 모든 판단·체결·차단·건너뜀을 journal/auto/날짜.jsonl 에 남긴다.
결과는 과거·모의 성과이며 미래 수익을 보장하지 않는다.
"""
from __future__ import annotations

import secrets
import threading
from datetime import datetime
from typing import Callable

from core.store import Store
from domains.stock import backtest as bt
from domains.stock import conditions as cond
from domains.stock import risk
from domains.stock.market import KST, MARKETS
from domains.stock.order_service import OrderBlocked

DEFAULTS = {"enabled": False, "max_auto_buys_per_day": 4, "entry_window_min": 60, "max_gap_pct": 10.0,
            "strategies": [], "downgraded": None}
MAX_STRATEGIES = 10
ERROR_LIMIT = 3
GATE = {"days": 90, "trades": 30}   # 12절 1단계 게이트 추천값 [확인 필요]


class AutoTrader:
    def __init__(self, store: Store, audit: Store, prices, orders, *,
                 build_order: Callable[..., dict], risk_check: Callable[..., dict],
                 account: Callable[[], dict], session: Callable[[str, datetime], dict],
                 verify_pin: Callable[[str], bool], notify: Callable[[str, str], None] | None = None,
                 now: Callable[[], datetime] | None = None):
        self.store, self.audit, self.prices, self.orders = store, audit, prices, orders
        self.build_order, self.risk_check, self.account, self.session = build_order, risk_check, account, session
        self.verify_pin = verify_pin
        self.notify = notify or (lambda title, body: None)
        self.now = now or (lambda: datetime.now(KST))
        self._lock = threading.RLock()

    # ---------- 설정 ----------
    def settings(self) -> dict:
        s = {**DEFAULTS, "strategies": [], **(self.store.read("auto_settings", {}) or {})}
        s["strategies"] = [dict(x) for x in s["strategies"]]
        return s

    def _save(self, s: dict) -> None:
        self.store.write("auto_settings", s)

    def set_enabled(self, on: bool, pin: str = "") -> dict:
        with self._lock:
            s = self.settings()
            if on:
                if not self.verify_pin(pin or ""):
                    raise OrderBlocked("자동 모드를 켜려면 PIN이 필요해요.")
                if not any(x["enabled"] for x in s["strategies"]):
                    raise OrderBlocked("켜진 전략이 없어요. 전략을 먼저 등록하세요.")
                if self.orders.settings()["kill_switch"]:
                    raise OrderBlocked("kill switch가 켜져 있어요. 먼저 끄세요.")
                self._check_month_loss()
                s["downgraded"] = None
                self._state({"errors": 0})
            s["enabled"] = on
            self._save(s)
            self._log("auto_enabled" if on else "auto_disabled", {"by": "user"})
        return self.status()

    def _check_month_loss(self) -> None:
        """월간 손실 한도(6%)에 걸린 달에는 자동 모드를 다시 켤 수 없다 (전략 점검 모드). 확인 못 하면 막는다."""
        try:
            acc = self.account()
        except Exception as exc:
            raise OrderBlocked(f"계좌 손실 상태를 확인하지 못해 자동 모드를 켜지 않아요 ({_err(exc)}).")
        eq = acc.get("equity_krw")
        if not eq:
            raise OrderBlocked("계좌 평가액을 확인하지 못해 자동 모드를 켜지 않아요.")
        if acc.get("month_loss_krw", 0) >= eq * risk.LIMITS["monthly_loss_pct"] / 100:
            raise OrderBlocked(f"이번 달 손실 {acc['month_loss_krw']:,.0f}원이 월간 한도 6%에 도달해 "
                               "다음 달까지 자동 모드를 켤 수 없어요 (전략 점검 모드).")

    def update_settings(self, max_auto_buys_per_day: int, entry_window_min: int, max_gap_pct: float) -> dict:
        if not 1 <= max_auto_buys_per_day <= 20:
            raise OrderBlocked("자동 매수 하루 횟수는 1~20회로 정하세요.")
        if not 5 <= entry_window_min <= 390:
            raise OrderBlocked("진입 허용 시간은 장 시작 후 5~390분으로 정하세요.")
        if not 1 <= max_gap_pct <= 30:
            raise OrderBlocked("가격 이상치 기준은 1~30%로 정하세요.")
        with self._lock:
            s = self.settings()
            s.update(max_auto_buys_per_day=int(max_auto_buys_per_day), entry_window_min=int(entry_window_min),
                     max_gap_pct=float(max_gap_pct))
            self._save(s)
            self._log("auto_settings_changed", {"max_auto_buys_per_day": s["max_auto_buys_per_day"],
                                                "entry_window_min": s["entry_window_min"],
                                                "max_gap_pct": s["max_gap_pct"]})
        return self.status()

    # ---------- 전략 ----------
    def add_strategy(self, ticker: str, market: str, name: str, rule_type: str, value, n,
                     stop_pct: float, target_pct: float, max_days: int, backtest: dict) -> dict:
        """backtest: routes 가 돌린 백테스트 요약. 검증·확인 구간 수익이 모두 플러스여야 한다."""
        value, n = cond.validate(rule_type, value, n)
        ins, oos = backtest.get("in_sample") or {}, backtest.get("out_sample") or {}
        if not (ins.get("trades") and oos.get("trades")):
            raise OrderBlocked("백테스트에서 검증 구간과 확인 구간 모두 거래가 있어야 해요.")
        if not ((ins.get("total_return_pct") or 0) > 0 and (oos.get("total_return_pct") or 0) > 0):
            raise OrderBlocked(
                f"백테스트 검증 구간 {ins.get('total_return_pct', 0):+.1f}%, 확인 구간 {oos.get('total_return_pct', 0):+.1f}%라 "
                "둘 다 플러스가 아니에요. 12절 게이트에 따라 자동매매 전략으로 등록할 수 없어요.")
        cur = MARKETS[market]["currency"]
        rule = {"type": rule_type, "value": value, "n": n}
        with self._lock:
            s = self.settings()
            if len(s["strategies"]) >= MAX_STRATEGIES:
                raise OrderBlocked(f"전략은 최대 {MAX_STRATEGIES}개까지예요.")
            strat = {
                "id": secrets.token_hex(4), "ticker": ticker, "market": market, "name": name,
                "rule": rule, "rule_text": cond.describe(rule, cur),
                "stop_pct": float(stop_pct), "target_pct": float(target_pct), "max_days": int(max_days),
                "enabled": True, "created_at": self._ts(), "last_signal_bar": None,
                "backtest": {"in_sample_return_pct": ins.get("total_return_pct"),
                             "out_sample_return_pct": oos.get("total_return_pct"),
                             "trades": (backtest.get("full") or {}).get("trades"),
                             "report_id": backtest.get("id"), "data": backtest.get("data")},
            }
            s["strategies"].append(strat)
            self._save(s)
            self._log("auto_strategy_added", {"strategy": strat})
        return strat

    def add_basket(self, preset: dict, check: dict, tickers: list[dict], params: dict, report: str) -> dict:
        """검증된 전략 묶음 (2026-11-30 사용자 결정: 후보 B × 검증한 100종목).

        check: walkforward.validate 결과. 게이트(passed)를 통과한 것만 받는다.
        종목마다 따로 등록하지 않고 하나의 전략으로 두며, 하루 한 번 모든 종목의 어제 종가 신호를 훑는다.
        """
        if not check.get("passed"):
            raise OrderBlocked(f"검증 리포트에서 후보 {preset['key']}가 0단계 게이트를 통과하지 않아 등록할 수 없어요.")
        if not tickers:
            raise OrderBlocked("검증 리포트에 대상 종목이 없어요.")
        stop, target = float(params["stop_pct"]), float(params["target_pct"])
        if target / stop < risk.LIMITS["min_rr"]:
            raise OrderBlocked(f"목표/손절 비율 {target / stop:.2f}가 최소 R:R보다 작아요.")
        with self._lock:
            s = self.settings()
            if len(s["strategies"]) >= MAX_STRATEGIES:
                raise OrderBlocked(f"전략은 최대 {MAX_STRATEGIES}개까지예요.")
            if any(x.get("kind") == "basket" and x.get("preset") == preset["key"] for x in s["strategies"]):
                raise OrderBlocked(f"후보 {preset['key']} 묶음은 이미 등록돼 있어요.")
            strat = {
                "id": secrets.token_hex(4), "kind": "basket", "preset": preset["key"], "market": "KR",
                "ticker": f"{len(tickers)}종목", "name": f"후보 {preset['key']} 묶음 ({preset['label']})",
                "tickers": [{"ticker": t["ticker"], "name": t.get("name") or t["ticker"]} for t in tickers],
                "rule": preset["rule"], "rule_text": cond.describe(preset["rule"], "KRW"),
                "stop_pct": stop, "target_pct": target, "max_days": int(params["max_days"]),
                "enabled": True, "created_at": self._ts(), "last_signal_bars": {},
                "backtest": {"wf_total_pct": check.get("wf_total_pct"), "wf_trades": check.get("wf_trades"),
                             "out_sample_return_pct": (check.get("oos") or {}).get("result", {}).get("avg_return_pct"),
                             "trades": (check.get("oos") or {}).get("result", {}).get("trades"), "report": report},
            }
            s["strategies"].append(strat)
            self._save(s)
            self._log("auto_basket_added", {"strategy": {k: v for k, v in strat.items() if k != "tickers"},
                                            "tickers": [t["ticker"] for t in strat["tickers"]]})
        return strat

    def set_strategy(self, sid: str, enabled: bool) -> dict:
        with self._lock:
            s = self.settings()
            st = next((x for x in s["strategies"] if x["id"] == sid), None)
            if st is None:
                raise KeyError(sid)
            st["enabled"] = enabled
            self._save(s)
            self._log("auto_strategy_toggled", {"strategy_id": sid, "enabled": enabled})
            return st

    def delete_strategy(self, sid: str) -> None:
        with self._lock:
            if self._open_pos(sid):
                raise OrderBlocked("이 전략으로 보유 중인 모의 포지션이 있어요. 청산된 뒤 지울 수 있어요.")
            s = self.settings()
            left = [x for x in s["strategies"] if x["id"] != sid]
            if len(left) == len(s["strategies"]):
                raise KeyError(sid)
            s["strategies"] = left
            self._save(s)
            self._log("auto_strategy_deleted", {"strategy_id": sid})

    # ---------- 포지션·상태 ----------
    def positions(self) -> list[dict]:
        return self.store.read("auto_positions", []) or []

    def _open_pos(self, sid: str, ticker: str | None = None) -> dict | None:
        return next((p for p in self.positions() if p["strategy_id"] == sid and p["status"] == "open"
                     and (ticker is None or p["ticker"] == ticker)), None)

    def _state(self, update: dict | None = None) -> dict:
        st = self.store.read("auto_state", {}) or {}
        if update is not None:
            st.update(update)
            self.store.write("auto_state", st)
        return st

    def status(self) -> dict:
        s = self.settings()
        pos = self.positions()
        closed = [p for p in pos if p["status"] == "closed"]
        fills = [o for o in self.orders.book.orders() if o.get("via") == "auto_mock" and not o.get("voided")]
        first = min((o["at"] for o in fills), default=None)
        days = (self.now().date() - datetime.fromisoformat(first).date()).days + 1 if first else 0
        net = sum(p.get("pnl_krw") or 0.0 for p in closed)
        gate = {
            "days": days, "days_needed": GATE["days"], "trades": len(closed), "trades_needed": GATE["trades"],
            "net_pnl_krw": net,
            "checks": [
                {"name": "기록 기간", "ok": days >= GATE["days"], "detail": f"{days}일 / {GATE['days']}일"},
                {"name": "청산 거래 수", "ok": len(closed) >= GATE["trades"], "detail": f"{len(closed)}건 / {GATE['trades']}건"},
                {"name": "비용 차감 후 손익", "ok": bool(closed) and net > 0, "detail": f"{net:,.0f}원"},
            ],
            "note": "통과해도 실계좌 자동은 사용자가 설정 파일에서 직접 켜요 (12절). 수치는 추천값 [확인 필요].",
        }
        return {"settings": s, "kill_switch": self.orders.settings()["kill_switch"],
                "whitelist": self.orders.settings()["whitelist"],
                "open": [p for p in pos if p["status"] == "open"], "closed": list(reversed(closed))[:50],
                "gate": gate, "state": self._state(), "events": self.events(30), "mode": "mock",
                "note": "모의 자동매매예요. 실제 주문은 나가지 않아요. 과거·모의 성과는 미래를 보장하지 않아요."}

    def events(self, limit: int = 30) -> list[dict]:
        return list(reversed((self.store.read("auto_events", []) or [])[-limit:]))

    # ---------- 실행 ----------
    def run_once(self) -> dict:
        """한 주기 실행. 백그라운드 루프와 '지금 한 번 확인' 버튼이 부른다."""
        with self._lock:
            s = self.settings()
            if not s["enabled"]:
                return {"ran": False, "reason": "자동 모드 꺼짐"}
            if self.orders.settings()["kill_switch"]:
                return {"ran": False, "reason": "kill switch 켜짐"}
            now = self.now()
            results, errors = [], 0
            try:
                acc = self.account()
                eq = acc.get("equity_krw")
                if eq and acc.get("month_loss_krw", 0) >= eq * risk.LIMITS["monthly_loss_pct"] / 100:
                    self._downgrade(f"이번 달 손실 {acc['month_loss_krw']:,.0f}원({acc.get('loss_basis', '실현')})이 "
                                    "월간 한도 6%에 도달했어요.")
                    return {"ran": False, "reason": "월간 손실 한도 도달로 자동 모드 꺼짐"}
            except Exception as exc:
                errors += 1
                self._log("auto_error", {"where": "account", "error": _err(exc)})
            for st in [x for x in s["strategies"] if x["enabled"]]:
                try:
                    results.append(self._run_basket(st, now, s) if st.get("kind") == "basket"
                                   else self._run_strategy(st, now, s))
                except Exception as exc:
                    errors += 1
                    self._log("auto_error", {"strategy_id": st["id"], "error": _err(exc)})
                    results.append({"strategy_id": st["id"], "action": "error", "detail": _err(exc)})
            state = self._state()
            n = state.get("errors", 0) + 1 if errors else 0
            self._state({"errors": n, "last_run": now.isoformat(timespec="seconds")})
            if n >= ERROR_LIMIT:
                self._downgrade(f"{n}회 연속 오류가 나서 멈췄어요. 기록을 확인하세요.")
            return {"ran": True, "results": results}

    def _run_basket(self, st: dict, now: datetime, s: dict) -> dict:
        """묶음: 하루 한 번 모든 종목의 어제 종가 신호를 훑고(공개 시세 일봉만, 토스 호출 없음),
        이후 주기에는 보유 종목과 오늘 신호 난 종목만 종목 전략과 같은 규칙(_run_strategy)으로 처리한다."""
        sess = self.session("KR", now)
        if sess["state"] != "open":
            return {"strategy_id": st["id"], "action": "wait", "detail": sess["label"]}
        today = now.astimezone(MARKETS["KR"]["tz"]).date().isoformat()
        key = f"scan_{st['id']}"
        scan = self._state().get(key) or {}
        if scan.get("date") != today:
            scan = self._scan(st, today)
            self._state({key: scan})
        names = {t["ticker"]: t["name"] for t in st["tickers"]}
        held = [p["ticker"] for p in self.positions() if p["strategy_id"] == st["id"] and p["status"] == "open"]
        fresh = [t for t, bar in scan.get("hits", {}).items()
                 if t not in held and (st.get("last_signal_bars") or {}).get(t) != bar]
        out = []
        for t in held + fresh:
            sub = {**st, "ticker": t, "name": names.get(t, t),
                   "last_signal_bar": (st.get("last_signal_bars") or {}).get(t)}
            try:
                r = self._run_strategy(sub, now, s)
                if t in fresh and r["action"] == "none":      # 다시 계산해도 신호가 아니면 오늘은 다시 묻지 않음
                    self._mark_signal(sub, scan["hits"][t])
                out.append(r)
            except Exception as exc:
                self._log("auto_error", {"strategy_id": st["id"], "ticker": t, "error": _err(exc)})
                out.append({"strategy_id": st["id"], "ticker": t, "action": "error", "detail": _err(exc)})
        if any(r["action"] == "error" for r in out) and not any(r["action"] != "error" for r in out):
            raise RuntimeError("묶음 종목 처리가 모두 실패했어요: " + out[0]["detail"])
        detail = (f"{today} 신호 {len(scan.get('hits', {}))}종목 (훑음 {scan.get('scanned', 0)}/{len(st['tickers'])}) · "
                  f"보유 {len(held)}종목")
        return {"strategy_id": st["id"], "action": "basket", "detail": detail, "items": out}

    def _scan(self, st: dict, today: str) -> dict:
        hits, failed = {}, []
        for t in st["tickers"]:
            try:
                bars, _ = self.prices.public_bars(t["ticker"], "KR")
            except Exception:
                bars = []
            done = [b for b in bars if b["date"] < today]          # 오늘 진행 중인 봉은 쓰지 않음 (룩어헤드 금지)
            if len(done) < 2:
                failed.append(t["ticker"])
                continue
            sig = bt.entry_signals(bt.statuses(st["rule"], done, "KRW"))
            if sig[-1]:
                hits[t["ticker"]] = done[-1]["date"]
        scan = {"date": today, "hits": hits, "scanned": len(st["tickers"]) - len(failed), "failed": failed[:20]}
        self._log("auto_basket_scan", {"strategy_id": st["id"], **scan})
        if len(failed) > len(st["tickers"]) / 2:
            self._event(st, "skip", f"{today} 일봉을 {len(failed)}종목에서 못 받아 신호 일부를 확인하지 못했어요 (데이터 지연).")
        return scan

    def _run_strategy(self, st: dict, now: datetime, s: dict) -> dict:
        t, m = st["ticker"], st["market"]
        info = MARKETS[m]
        sess = self.session(m, now)
        if sess["state"] != "open":
            return {"strategy_id": st["id"], "action": "wait", "detail": sess["label"]}
        q = self.prices.get(t, m)
        if not q.get("ok") or q.get("stale"):
            return self._skip(st, "가격이 지연되거나 없어 이번 주기는 주문하지 않아요.")
        price = q["quote"]["price"]
        bars = self.prices.bars(t, m)
        local = now.astimezone(info["tz"])
        today = local.date().isoformat()
        if not bars or bars[-1]["date"] != today:
            return self._skip(st, "오늘 일봉이 아직 없어(데이터 지연) 이번 주기는 주문하지 않아요.")
        pos = self._open_pos(st["id"], st["ticker"] if st.get("kind") == "basket" else None)
        if pos:  # 청산은 가격 이상치 점검보다 먼저 (자본 보존: 손절이 막히지 않게)
            return self._maybe_exit(st, pos, price, q, bars)
        prev_close = bars[-2]["close"] if len(bars) >= 2 else None
        if prev_close and abs(price / prev_close - 1) * 100 > s["max_gap_pct"]:
            return self._skip(st, f"현재가가 전일 종가 대비 {(price / prev_close - 1) * 100:+.1f}%라 "
                                  f"이상치 기준 {s['max_gap_pct']:g}%를 넘어요. 데이터 확인 전까지 진입하지 않아요.")

        completed = bars[:-1]
        sig = bt.entry_signals(bt.statuses(st["rule"], completed, info["currency"])) if completed else []
        if not sig or not sig[-1]:
            return {"strategy_id": st["id"], "action": "none", "detail": "새 신호 없음"}
        sig_bar = completed[-1]["date"]
        if st.get("last_signal_bar") == sig_bar:
            return {"strategy_id": st["id"], "action": "none", "detail": f"{sig_bar} 신호는 이미 처리함"}
        self._mark_signal(st, sig_bar)
        opened = local.replace(hour=info["open"].hour, minute=info["open"].minute, second=0, microsecond=0)
        mins = (local - opened).total_seconds() / 60
        if mins > s["entry_window_min"]:
            return self._event(st, "skip_entry", f"{sig_bar} 신호지만 장 시작 후 {mins:.0f}분이 지나 "
                                                 f"진입 허용 시간({s['entry_window_min']}분)을 넘었어요. 진입하지 않아요.")
        stop = price * (1 - st["stop_pct"] / 100)
        target = price * (1 + st["target_pct"] / 100)
        res = self.risk_check(t, m, price, stop, target)
        if not res.get("ok") or not res.get("qty"):
            return self._event(st, "blocked", "리스크 점검 차단: " + " ".join(res.get("blocked") or ["수량 0주"]),
                               push=True)
        order = self.build_order(t, m, "buy", int(res["qty"]), price, q)
        order["stop"], order["target"] = stop, target
        reason = f"{sig_bar} 종가 신호 ({st['rule_text']})"
        try:
            filled = self.orders.auto_fill(order, res, st["id"], reason)
        except OrderBlocked as exc:
            return self._event(st, "blocked", f"주문 모듈 차단: {exc}", push=True)
        pos = {"id": secrets.token_hex(4), "strategy_id": st["id"], "ticker": t, "market": m, "name": st["name"],
               "status": "open", "qty": filled["qty"], "entry_price": filled["price"], "entry_fx": filled["fx"],
               "entry_cost_krw": filled["cost_local"] * filled["fx"], "entry_date": today,
               "opened_at": filled["at"], "stop": stop, "target": target, "max_days": st["max_days"],
               "signal_bar": sig_bar, "entry_order_id": filled["id"],
               "price_source": q.get("source"), "price_at": q.get("fetched_at")}
        self.store.write("auto_positions", (self.positions() + [pos])[-1000:])
        cur = info["currency"]
        return self._event(st, "buy", f"모의 매수 {filled['qty']}주 @ {cond.fmt_price(price, cur)} "
                                      f"(손절 {cond.fmt_price(stop, cur)}, 목표 {cond.fmt_price(target, cur)}, "
                                      f"R:R {res.get('rr', 0):.2f}, 가격 출처 {q.get('source')} {q.get('fetched_at')})",
                           push=True)

    def _maybe_exit(self, st: dict, pos: dict, price: float, q: dict, bars: list[dict]) -> dict:
        held = sum(1 for b in bars if b["date"] >= pos["entry_date"])
        reason = None
        if price <= pos["stop"]:
            reason = "손절"
        elif price >= pos["target"]:
            reason = "목표"
        elif held >= pos["max_days"]:
            reason = "보유기간 만료"
        if reason is None:
            return {"strategy_id": st["id"], "action": "hold", "detail": f"보유 {held}거래일째"}
        order = self.build_order(pos["ticker"], pos["market"], "sell", int(pos["qty"]), price, q)
        try:
            filled = self.orders.auto_fill(order, None, st["id"], reason)
        except OrderBlocked as exc:
            return self._event(st, "blocked", f"청산 차단: {exc}", push=True)
        positions = self.positions()
        for p in positions:
            if p["id"] == pos["id"]:
                proceeds = (filled["qty"] * filled["price"] - filled["cost_local"]) * filled["fx"]
                basis = p["qty"] * p["entry_price"] * p["entry_fx"] + p["entry_cost_krw"]
                p.update(status="closed", exit_price=filled["price"], exit_at=filled["at"], exit_reason=reason,
                         exit_order_id=filled["id"], pnl_krw=proceeds - basis,
                         return_pct=(proceeds / basis - 1) * 100 if basis else None, days=held)
                pos = p
        self.store.write("auto_positions", positions)
        cur = MARKETS[pos["market"]]["currency"]
        return self._event(st, "sell", f"모의 매도({reason}) {filled['qty']}주 @ {cond.fmt_price(price, cur)}, "
                                       f"손익 {pos['pnl_krw']:,.0f}원 ({pos['return_pct']:+.2f}%)", push=True)

    # ---------- 기록 ----------
    def _mark_signal(self, st: dict, bar: str) -> None:
        s = self.settings()
        for x in s["strategies"]:
            if x["id"] == st["id"]:
                if x.get("kind") == "basket":
                    x.setdefault("last_signal_bars", {})[st["ticker"]] = bar
                else:
                    x["last_signal_bar"] = bar
        self._save(s)

    def _skip(self, st: dict, detail: str) -> dict:
        """같은 사유가 계속되면 기록은 한 번만 남긴다."""
        state = self._state()
        last = state.get("last_skip", {})
        k = f"{st['id']}:{st['ticker']}"
        if last.get(k) != detail:
            last[k] = detail
            self._state({"last_skip": last})
            self._event(st, "skip", detail)
        return {"strategy_id": st["id"], "action": "skip", "detail": detail}

    def _event(self, st: dict, action: str, detail: str, push: bool = False) -> dict:
        e = {"at": self._ts(), "strategy_id": st["id"], "ticker": st["ticker"], "market": st["market"],
             "name": st["name"], "action": action, "detail": detail, "mode": "mock"}
        self.store.write("auto_events", ((self.store.read("auto_events", []) or []) + [e])[-500:])
        self._log("auto_" + action, e)
        if push:
            label = {"buy": "자동 모의 매수", "sell": "자동 모의 매도", "blocked": "자동매매 차단"}.get(action, "자동매매")
            self._push(f"{label} · {st['name']}", detail)
        return {"strategy_id": st["id"], "action": action, "detail": detail}

    def _downgrade(self, why: str) -> None:
        s = self.settings()
        s["enabled"] = False
        s["downgraded"] = {"at": self._ts(), "reason": why}
        self._save(s)
        self._log("auto_downgraded", {"reason": why})
        self.store.write("auto_events", ((self.store.read("auto_events", []) or []) +
                                         [{"at": self._ts(), "action": "downgraded", "detail": why,
                                           "name": "자동매매", "mode": "mock"}])[-500:])
        self._push("자동매매를 멈췄어요", why)

    def _push(self, title: str, body: str) -> None:
        try:
            self.notify(title, body[:180])
        except Exception:
            pass

    def _log(self, event: str, data: dict) -> None:
        at = self._ts()
        self.audit.append_jsonl(at[:10], {"event": event, "at": at, "mode": "mock", **data})

    def _ts(self) -> str:
        return self.now().isoformat(timespec="seconds")


def _err(exc: Exception) -> str:
    detail = getattr(exc, "detail", None) or str(exc)
    return f"{type(exc).__name__}: {str(detail)[:160]}"
