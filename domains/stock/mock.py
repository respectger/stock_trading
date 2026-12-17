"""모의 주문 기록과 계산 (3단계). 실제 주문은 보내지 않는다.

- 계좌 통화는 원화(KRW). 미국 주식은 주문 시점 환율(USD/KRW, 데이터 출처 값)로 환산해 기록한다.
- 평균단가 방식. 매도하면 실현손익, 보유분은 현재가로 평가손익.
- 수수료·세율은 사용자가 설정에 넣은 값만 쓴다 (기본 0 = 비용 미반영). 기억으로 채우지 않는다.
- 공매도·미수 없음: 보유보다 많이 팔거나 현금보다 많이 살 수 없다.
- 리스크 한도(CLAUDE.md 3절)는 v1에서 '경고'만 한다.
"""
from __future__ import annotations

import secrets
import threading
from datetime import datetime

from core.store import Store
from domains.stock.market import KST, MARKETS

LIMIT_POSITION_PCT = 10.0   # 종목당 최대 비중
LIMIT_HOLDINGS = 8          # 동시 보유 종목 수
LIMIT_CASH_MIN_PCT = 20.0   # 현금 최소 비중
MAX_ORDERS = 5000


class OrderError(ValueError):
    pass


def costs(market: str, side: str, notional_local: float, rates: dict) -> float:
    """현지 통화 기준 비용 (수수료 + 국내 매도 세금)."""
    if market == "KR":
        fee = notional_local * rates.get("fee_pct_kr", 0.0) / 100
        tax = notional_local * rates.get("tax_pct_kr_sell", 0.0) / 100 if side == "sell" else 0.0
        return fee + tax
    return notional_local * rates.get("fee_pct_us", 0.0) / 100


def ledger(orders: list[dict], capital_krw: float) -> dict:
    """기록된 주문(취소 제외)을 순서대로 반영해 현금·보유·실현손익을 계산한다."""
    cash = float(capital_krw)
    pos: dict[tuple[str, str], dict] = {}
    realized = 0.0
    realized_events: list[tuple[str, float]] = []   # (주문 시각, 실현손익) - 일일·월간 손실 점검용
    total_costs = 0.0
    for o in orders:
        if o.get("voided"):
            continue
        key = (o["ticker"], o["market"])
        p = pos.setdefault(key, {"ticker": o["ticker"], "market": o["market"], "name": o["name"],
                                 "qty": 0, "cost_krw": 0.0, "cost_local": 0.0})
        gross_krw = o["qty"] * o["price"] * o["fx"]
        cost_krw = o["cost_local"] * o["fx"]
        total_costs += cost_krw
        if o["side"] == "buy":
            cash -= gross_krw + cost_krw
            p["qty"] += o["qty"]
            p["cost_krw"] += gross_krw + cost_krw
            p["cost_local"] += o["qty"] * o["price"] + o["cost_local"]
        else:
            if o["qty"] > p["qty"]:
                raise OrderError(f"{o['name']} 보유 수량({p['qty']}주)보다 많이 팔 수 없어요.")
            ratio = o["qty"] / p["qty"]
            basis_krw = p["cost_krw"] * ratio
            p["cost_krw"] -= basis_krw
            p["cost_local"] -= p["cost_local"] * ratio
            p["qty"] -= o["qty"]
            cash += gross_krw - cost_krw
            realized += gross_krw - cost_krw - basis_krw
            realized_events.append((o.get("at", ""), gross_krw - cost_krw - basis_krw))
        if cash < -1e-6:
            raise OrderError("모의 현금이 부족해요 (미수·신용은 쓰지 않아요).")
    holdings = {k: v for k, v in pos.items() if v["qty"] > 0}
    return {"cash_krw": cash, "positions": holdings, "realized_krw": realized, "costs_krw": total_costs,
            "realized_events": realized_events}


class MockBook:
    def __init__(self, store: Store, audit: Store, now=None):
        self.store = store
        self.audit = audit
        self.now = now  # 시계 주입 (테스트·화면과 같은 기준 시각). None이면 실제 시각
        self._lock = threading.Lock()

    def settings(self) -> dict:
        s = self.store.read("app_settings", {}) or {}
        return {
            "mock_capital_krw": float(s.get("mock_capital_krw", 10_000_000)),
            "fee_pct_kr": float(s.get("fee_pct_kr", 0.0)),
            "tax_pct_kr_sell": float(s.get("tax_pct_kr_sell", 0.0)),
            "fee_pct_us": float(s.get("fee_pct_us", 0.0)),
        }

    def _stamp(self) -> str:
        return self.now().astimezone(KST).isoformat(timespec="seconds") if self.now else _now()

    def orders(self) -> list[dict]:
        return self.store.read("mock_orders", []) or []

    def build(self, ticker, market, name, side, qty, price, fx, fx_source=None, fx_at=None,
              price_source=None, price_at=None, memo="") -> dict:
        if side not in ("buy", "sell"):
            raise OrderError("매수 또는 매도를 고르세요.")
        if not isinstance(qty, int) or qty <= 0 or qty > 1_000_000:
            raise OrderError("수량은 1 이상의 정수로 입력하세요.")
        if price is None or price <= 0:
            raise OrderError("가격은 0보다 커야 해요.")
        if fx is None or fx <= 0:
            raise OrderError("환율을 가져오지 못해 미국 주식 모의 주문을 기록할 수 없어요.")
        cost_local = costs(market, side, qty * price, self.settings())
        return {
            "id": secrets.token_hex(4), "at": self._stamp(), "ticker": ticker, "market": market, "name": name,
            "side": side, "qty": qty, "price": float(price), "currency": MARKETS[market]["currency"],
            "fx": float(fx), "fx_source": fx_source, "fx_at": fx_at,
            "price_source": price_source, "price_at": price_at,
            "cost_local": cost_local, "memo": (memo or "").strip()[:100], "voided": False, "mock": True,
        }

    def warnings(self, order: dict, marks: dict, fx_now: float | None) -> list[str]:
        """주문을 반영한 뒤의 상태로 리스크 한도 경고를 만든다 (차단하지 않음)."""
        after = ledger(self.orders() + [order], self.settings()["mock_capital_krw"])
        snap = snapshot(after, marks, fx_now)
        out = []
        if order["side"] == "buy":
            key = (order["ticker"], order["market"])
            row = next((r for r in snap["rows"] if (r["ticker"], r["market"]) == key), None)
            if row and row["weight_pct"] is not None and row["weight_pct"] > LIMIT_POSITION_PCT:
                out.append(f"종목 비중 {row['weight_pct']:.1f}%로 한도 {LIMIT_POSITION_PCT:g}%를 넘어요.")
            if len(after["positions"]) > LIMIT_HOLDINGS:
                out.append(f"보유 종목이 {len(after['positions'])}개로 한도 {LIMIT_HOLDINGS}개를 넘어요.")
            if snap["cash_pct"] is not None and snap["cash_pct"] < LIMIT_CASH_MIN_PCT:
                out.append(f"현금 비중 {snap['cash_pct']:.1f}%로 최소 {LIMIT_CASH_MIN_PCT:g}%보다 낮아요.")
        if snap["unpriced"]:
            out.append("현재가나 환율이 없는 종목이 있어 비중 계산이 정확하지 않아요.")
        return out

    def add(self, order: dict) -> dict:
        with self._lock:
            orders = self.orders()
            if len(orders) >= MAX_ORDERS:
                raise OrderError("모의 주문 기록이 너무 많아요.")
            ledger(orders + [order], self.settings()["mock_capital_krw"])  # 보유·현금 확인
            orders.append(order)
            self.store.write("mock_orders", orders)
            self.audit.append_jsonl(order["at"][:10], {"event": "mock_order_recorded", **order})
        return order

    def void(self, order_id: str) -> dict:
        with self._lock:
            orders = self.orders()
            target = next((o for o in orders if o["id"] == order_id), None)
            if not target:
                raise KeyError(order_id)
            if target["voided"]:
                return target
            target["voided"] = True
            target["voided_at"] = self._stamp()
            ledger(orders, self.settings()["mock_capital_krw"])  # 취소하면 앞뒤가 안 맞는 경우 막음
            self.store.write("mock_orders", orders)
            self.audit.append_jsonl(target["voided_at"][:10],
                                    {"event": "mock_order_voided", "id": order_id, "at": target["voided_at"]})
            return target


def snapshot(book: dict, marks: dict, fx_now: float | None) -> dict:
    """현재가로 평가. marks[(ticker, market)] = 현지 통화 현재가 (없으면 평가 불가)."""
    rows, mv_total, unpriced = [], 0.0, []
    for key, p in book["positions"].items():
        price = marks.get(key)
        fx = 1.0 if p["market"] == "KR" else fx_now
        mv = p["qty"] * price * fx if (price and fx) else None
        if mv is None:
            unpriced.append(p["ticker"])
        else:
            mv_total += mv
        rows.append({**p, "price": price, "avg_local": p["cost_local"] / p["qty"],
                     "currency": MARKETS[p["market"]]["currency"],
                     "mv_krw": mv, "pnl_krw": (mv - p["cost_krw"]) if mv is not None else None,
                     "pnl_pct": ((mv / p["cost_krw"] - 1) * 100) if (mv is not None and p["cost_krw"]) else None})
    equity = book["cash_krw"] + mv_total if not unpriced else None
    for r in rows:
        r["weight_pct"] = (r["mv_krw"] / equity * 100) if (equity and r["mv_krw"] is not None) else None
    return {
        "rows": rows, "cash_krw": book["cash_krw"], "mv_krw": mv_total, "equity_krw": equity,
        "cash_pct": (book["cash_krw"] / equity * 100) if equity else None,
        "realized_krw": book["realized_krw"], "costs_krw": book["costs_krw"], "unpriced": unpriced,
    }


def start_equity(orders: list[dict], capital_krw: float, cutoff: str, close_before, fx_now: float | None) -> float | None:
    """cutoff(YYYY-MM-DD) 직전 장 마감 기준 평가 총액 (그날 전 주문만 반영, 보유는 그 전 마지막 종가로 평가).

    close_before(ticker, market, cutoff) → 그 전 마지막 종가 (모르면 None → 평가 불가 None).
    미국 종목은 지금 환율로 환산한다 (환율 변동분은 손실에 넣지 않음).
    """
    led = ledger([o for o in orders if (o.get("at") or "")[:10] < cutoff], capital_krw)
    marks = {}
    for k in led["positions"]:
        try:
            marks[k] = close_before(k[0], k[1], cutoff)
        except Exception:
            marks[k] = None
    return snapshot(led, marks, fx_now)["equity_krw"]


def _now() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")
