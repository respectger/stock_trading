"""리스크 점검과 수량 계산 (CLAUDE.md 3절 기본 프로필, 2026-11-29 확정).

진입가·손절가·목표가를 받아
- 1회 매매 최대 손실(계좌의 1%)로 수량을 역산하고
- R:R(최소 1.5), 종목 비중(10%), 보유 종목 수(8), 현금 최소(20%),
  일일(2%)·월간(6%) 손실 한도를 점검한다.
손실 한도는 실현 손실과 평가손실을 함께 본다: 그날(그달) 시작 평가 총액 대비 지금 평가 총액이 줄어든 만큼과
실현 손실 중 큰 값 (2026-11-30 사용자 결정). 시작 평가액을 모르면 실현 손실만 본다.
섹터 비중(30%)은 섹터를 아는 종목만 계산한다 (sector.py: KRX 업종·S&P 500 GICS·사용자 지정).
모르면 '확인 불가'로 표시하고 추정하지 않는다.
매수(롱)만 다룬다. 공매도·레버리지는 다루지 않는다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass

LIMITS = {
    "risk_per_trade_pct": 1.0,
    "position_pct": 10.0,
    "holdings": 8,
    "sector_pct": 30.0,
    "daily_loss_pct": 2.0,
    "monthly_loss_pct": 6.0,
    "min_rr": 1.5,
    "cash_min_pct": 20.0,
}


@dataclass
class Account:
    equity_krw: float            # 평가 총액 (현금 + 보유 평가액)
    cash_krw: float
    position_krw: float          # 이 종목 현재 보유 평가액
    holdings: int                # 현재 보유 종목 수
    holds_this: bool             # 이 종목을 이미 보유 중인지
    realized_today_krw: float    # 오늘 실현손익
    realized_month_krw: float    # 이번 달 실현손익
    sector: str | None = None    # 이 종목 섹터 (모르면 None → 섹터 한도 '확인 불가')
    sector_krw: float = 0.0      # 같은 섹터 보유 평가액 (이 종목 포함)
    sector_unknown: int = 0      # 섹터를 모르는 보유 종목 수 (같은 섹터일 수 있어 경고)
    day_start_equity_krw: float | None = None    # 오늘 시작(전일 종가 기준) 평가 총액
    month_start_equity_krw: float | None = None  # 이번 달 시작(전월 말 종가 기준) 평가 총액


def losses(acc: "Account") -> dict:
    """일일·월간 손실(양수 = 손실)과 한도 기준 금액. 실현 손실과 평가 총액 감소분 중 큰 값."""
    eq = acc.equity_krw or 0.0
    out = {}
    for key, realized, start, pct in (("day", acc.realized_today_krw, acc.day_start_equity_krw, "daily_loss_pct"),
                                      ("month", acc.realized_month_krw, acc.month_start_equity_krw, "monthly_loss_pct")):
        real = -min(0.0, realized)
        drop = max(0.0, start - eq) if start else 0.0
        base = start or eq
        out[key] = {"loss_krw": max(real, drop), "realized_loss_krw": real, "equity_drop_krw": drop,
                    "start_equity_krw": start, "limit_krw": base * LIMITS[pct] / 100,
                    "basis": "실현+평가" if start else "실현만 (시작 평가액 확인 불가)"}
    return out


def size(acc: Account, entry: float, stop: float, target: float, fx: float = 1.0,
         buy_cost_pct: float = 0.0, sell_cost_pct: float = 0.0) -> dict:
    """제안 수량과 점검 결과. 비용은 % 단위 (매수 수수료, 매도 수수료+세금)."""
    if not (entry > 0 and stop > 0 and target > 0 and fx > 0):
        raise ValueError("진입가·손절가·목표가는 0보다 커야 해요.")
    if stop >= entry:
        raise ValueError("손절가는 진입가보다 낮아야 해요 (매수 기준).")
    if target <= entry:
        raise ValueError("목표가는 진입가보다 높아야 해요.")
    if acc.equity_krw is None or acc.equity_krw <= 0:
        raise ValueError("모의 계좌 평가 총액을 알 수 없어 계산할 수 없어요.")

    eq = acc.equity_krw
    b, s = buy_cost_pct / 100, sell_cost_pct / 100
    # 1주당 손실(원화): 손절 시 가격 차이 + 매수 비용 + 매도 비용
    loss_per_share = ((entry - stop) + entry * b + stop * s) * fx
    gain_per_share = ((target - entry) - entry * b - target * s) * fx
    rr = gain_per_share / loss_per_share if loss_per_share > 0 else 0.0
    cost_per_share = entry * (1 + b) * fx

    checks: list[dict] = []

    def cap(name: str, limit_text: str, qty: float, detail: str) -> int:
        q = max(0, math.floor(qty + 1e-9))
        checks.append({"name": name, "limit": limit_text, "max_qty": q, "detail": detail})
        return q

    max_loss = eq * LIMITS["risk_per_trade_pct"] / 100
    cap("1회 최대 손실", "계좌의 1%", max_loss / loss_per_share,
                 f"허용 손실 {max_loss:,.0f}원 ÷ 1주당 손실 {loss_per_share:,.0f}원")
    room_pos = eq * LIMITS["position_pct"] / 100 - acc.position_krw
    cap("종목 비중", "10%", room_pos / cost_per_share,
                f"한도 {eq * LIMITS['position_pct'] / 100:,.0f}원 - 보유 {acc.position_krw:,.0f}원")
    room_cash = acc.cash_krw - eq * LIMITS["cash_min_pct"] / 100
    cap("현금 최소 비중", "20% 남기기", room_cash / cost_per_share,
                 f"현금 {acc.cash_krw:,.0f}원 - 최소 {eq * LIMITS['cash_min_pct'] / 100:,.0f}원")
    if acc.sector:
        room_sec = eq * LIMITS["sector_pct"] / 100 - acc.sector_krw
        cap("섹터 비중", "30%", room_sec / cost_per_share,
            f"'{acc.sector}' 한도 {eq * LIMITS['sector_pct'] / 100:,.0f}원 - 보유 {acc.sector_krw:,.0f}원")
        sector_text = (f"{acc.sector}: 보유 {acc.sector_krw / eq * 100:.1f}% (한도 30%)"
                       + (f" · 섹터 모르는 보유 {acc.sector_unknown}개는 계산에서 빠짐" if acc.sector_unknown else ""))
    else:
        sector_text = "확인 불가 (이 종목 섹터를 몰라요. 종목 화면에서 직접 지정할 수 있어요)"
    blocked: list[str] = []
    if not acc.holds_this and acc.holdings >= LIMITS["holdings"]:
        blocked.append(f"보유 종목이 이미 {acc.holdings}개라 새 종목을 더할 수 없어요 (한도 8개).")
    if rr < LIMITS["min_rr"]:
        blocked.append(f"손익비(R:R) {rr:.2f}로 최소 1.5보다 낮아요 → 신호 폐기.")
    ls = losses(acc)
    day_loss, month_loss = ls["day"]["loss_krw"], ls["month"]["loss_krw"]
    if day_loss >= ls["day"]["limit_krw"]:
        blocked.append(f"오늘 손실 {day_loss:,.0f}원({ls['day']['basis']})이 일일 한도 2%에 도달 → 당일 신규 매수 중단.")
    if month_loss >= ls["month"]["limit_krw"]:
        blocked.append(f"이번 달 손실 {month_loss:,.0f}원({ls['month']['basis']})이 월간 한도 6%에 도달 → 전략 점검 모드.")

    qty = 0 if blocked else min(c["max_qty"] for c in checks)
    binding = None if blocked or not checks else min(checks, key=lambda c: c["max_qty"])["name"]
    if not blocked and qty == 0:
        blocked.append("한도 안에서 살 수 있는 수량이 0주예요 → 한도 초과.")
    return {
        "qty": qty,
        "ok": not blocked,
        "blocked": blocked,
        "binding": binding,
        "rr": rr,
        "loss_per_share_krw": loss_per_share,
        "expected_loss_krw": qty * loss_per_share,
        "expected_gain_krw": qty * gain_per_share,
        "position_after_pct": (acc.position_krw + qty * cost_per_share) / eq * 100,
        "checks": checks,
        "daily_loss_krw": day_loss,
        "monthly_loss_krw": month_loss,
        "loss_detail": ls,
        "sector": sector_text,
        "note": "과거·현재 데이터 기반 계산이며 손익을 보장하지 않음. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있음.",
    }


def check_qty(result: dict, qty: int) -> list[str]:
    """사용자가 입력한 수량이 제안 수량을 넘는지."""
    if result["blocked"]:
        return list(result["blocked"])
    if qty > result["qty"]:
        return [f"입력 수량 {qty}주가 한도 기준 최대 {result['qty']}주보다 많아요 (가장 빡빡한 기준: {result['binding']})."]
    return []
