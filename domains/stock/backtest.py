"""조건 백테스트 (CLAUDE.md 7절).

규칙
- 신호: 사용자가 만든 조건이 '미충족 → 충족'으로 바뀐 날(종가 기준). 앱의 신호 기록과 같은 규칙.
- 진입: 신호가 난 **다음 거래일 시가** (신호 시점 이후 데이터는 쓰지 않음 = 룩어헤드 금지).
- 청산: 손절가·목표가(진입가 대비 %), 최대 보유일(시간 손절). 한 종목에 한 번에 한 포지션.
  · 시가가 이미 손절가 아래(목표가 위)면 시가에 청산 (갭).
  · 같은 날 손절가와 목표가를 모두 지나면 순서를 알 수 없으므로 **손절로 본다** (보수적).
- 비용: 수수료(사고팔 때), 매도 세금(국내), 슬리피지(사고팔 때 불리한 쪽으로).
- 자금: 매 거래에 가진 돈 전부 (복리). 포지션 크기 규칙은 3절 수량 계산에서 따로 본다.
- 결과는 과거 성과이며 미래를 보장하지 않는다.
"""
from __future__ import annotations

import math
from datetime import date

from domains.stock import conditions as cond

MIN_TRADES = 30          # 이보다 적으면 통계 신뢰도 낮음
SPLIT = 0.7              # 앞 70% = 검증 구간, 뒤 30% = 확인 구간(아웃오브샘플)
GRID = (0.7, 1.0, 1.3)   # 손절·목표 주변 값 점검 배율


# ---------- 신호 계산 ----------
def statuses(rule: dict, bars: list[dict], currency: str) -> list[str]:
    """각 봉의 종가 시점 판정 (met/not_met/no_data). i번째 값은 bars[:i+1] 만 보고 정한다.
    묶음(conds)은 앱 판정과 같이 하나라도 데이터 부족이면 데이터 부족, 모두 충족이면 충족."""
    if rule.get("conds"):
        subs = [statuses(c, bars, currency) for c in rule["conds"]]
        return ["no_data" if "no_data" in col else "met" if all(x == "met" for x in col) else "not_met"
                for col in zip(*subs)]
    t, v, n = rule["type"], rule.get("value"), rule.get("n")
    closes = [b["close"] for b in bars]
    out: list[str] = []
    if t in ("rsi_below", "rsi_above"):
        p = 14
        avg_g = avg_l = None
        g_sum = l_sum = 0.0
        for i, c in enumerate(closes):
            if i == 0:
                out.append("no_data")
                continue
            d = c - closes[i - 1]
            g, l = max(d, 0.0), max(-d, 0.0)
            if i <= p:
                g_sum += g
                l_sum += l
                if i < p:
                    out.append("no_data")
                    continue
                avg_g, avg_l = g_sum / p, l_sum / p
            else:
                avg_g = (avg_g * (p - 1) + g) / p
                avg_l = (avg_l * (p - 1) + l) / p
            r = (100.0 if avg_g > 0 else 50.0) if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
            out.append("met" if (r <= v if t == "rsi_below" else r >= v) else "not_met")
        return out
    if t in ("ma_cross_up", "ma_cross_down", "ma_above"):
        run = 0.0
        ma: list[float | None] = []
        for i, c in enumerate(closes):
            run += c
            if i >= n:
                run -= closes[i - n]
            ma.append(run / n if i >= n - 1 else None)
        if t == "ma_above":
            return ["no_data" if m is None else "met" if c > m else "not_met" for c, m in zip(closes, ma)]
        for i, c in enumerate(closes):
            if i == 0 or ma[i] is None or ma[i - 1] is None:
                out.append("no_data")
                continue
            prev = closes[i - 1]
            met = (prev <= ma[i - 1] and c > ma[i]) if t == "ma_cross_up" else (prev >= ma[i - 1] and c < ma[i])
            out.append("met" if met else "not_met")
        return out
    if t == "volume_spike":
        vols = [b.get("volume") for b in bars]
        for i in range(len(bars)):
            past = vols[max(0, i - n):i]
            if i < n or any(x is None for x in past) or vols[i] is None:
                out.append("no_data")
                continue
            avg = sum(past) / n
            out.append("no_data" if avg <= 0 else ("met" if vols[i] / avg >= v else "not_met"))
        return out
    # 가격·등락률은 계산이 가벼워 판정 함수를 그대로 쓴다 (앱과 완전히 같은 결과)
    return [cond.evaluate(rule, bars[max(0, i - 1):i + 1], currency)["status"] for i in range(len(bars))]


def entry_signals(st: list[str]) -> list[bool]:
    """'충족'으로 새로 바뀐 날만 True. 전날이 데이터 부족이어도 새로 바뀐 것으로 본다."""
    return [s == "met" and (i == 0 or st[i - 1] != "met") for i, s in enumerate(st)]


# ---------- 거래 시뮬레이션 ----------
def simulate(bars: list[dict], signals: list[bool], start: int, end: int, *, stop_pct: float,
             target_pct: float, max_days: int, fee_pct: float, sell_tax_pct: float, slip_pct: float) -> dict:
    """bars[start:end] 구간에서만 거래한다 (지표는 그 전 데이터로 미리 계산돼 있어도 됨)."""
    fee, tax, slip = fee_pct / 100, sell_tax_pct / 100, slip_pct / 100
    equity = 1.0
    curve: list[tuple[str, float]] = []
    trades: list[dict] = []
    pos = None
    for i in range(start, end):
        b = bars[i]
        # 1) 어제 종가 신호 → 오늘 시가 진입
        if pos is None and i > start and signals[i - 1] and b.get("open"):
            px = b["open"] * (1 + slip)
            pos = {"i": i, "date": b["date"], "px": px, "shares": equity / (px * (1 + fee)),
                   "stop": b["open"] * (1 - stop_pct / 100), "target": b["open"] * (1 + target_pct / 100)}
        # 2) 청산 확인 (진입한 날도 장중 손절·목표 확인)
        if pos is not None:
            o, h, l, c = b.get("open"), b.get("high"), b.get("low"), b["close"]
            exit_px = reason = None
            if i > pos["i"] and o is not None and o <= pos["stop"]:
                exit_px, reason = o, "손절(갭)"
            elif i > pos["i"] and o is not None and o >= pos["target"]:
                exit_px, reason = o, "목표(갭)"
            elif l is not None and l <= pos["stop"]:
                exit_px, reason = pos["stop"], "손절"
            elif h is not None and h >= pos["target"]:
                exit_px, reason = pos["target"], "목표"
            elif i - pos["i"] + 1 >= max_days:
                exit_px, reason = c, "보유기간 만료"
            elif i == end - 1:
                exit_px, reason = c, "기간 끝 (보유 중)"
            if exit_px is not None:
                sell = exit_px * (1 - slip)
                new_eq = pos["shares"] * sell * (1 - fee - tax)
                trades.append({"entry_date": pos["date"], "exit_date": b["date"], "entry": round(pos["px"], 4),
                               "exit": round(sell, 4), "days": i - pos["i"] + 1, "reason": reason,
                               "return_pct": (new_eq / equity - 1) * 100})
                equity = new_eq
                pos = None
                curve.append((b["date"], equity))
                continue
            curve.append((b["date"], pos["shares"] * c * (1 - slip) * (1 - fee - tax)))
        else:
            curve.append((b["date"], equity))
    return {"trades": trades, "curve": curve, "in_market_days": sum(t["days"] for t in trades)}


def buy_and_hold(bars: list[dict], start: int, end: int, *, fee_pct: float, sell_tax_pct: float,
                 slip_pct: float) -> dict:
    fee, tax, slip = fee_pct / 100, sell_tax_pct / 100, slip_pct / 100
    first = bars[start].get("open") or bars[start]["close"]
    shares = 1.0 / (first * (1 + slip) * (1 + fee))
    curve = [(b["date"], shares * b["close"] * (1 - slip) * (1 - fee - tax)) for b in bars[start:end]]
    return {"trades": [], "curve": curve, "in_market_days": end - start}


# ---------- 지표 ----------
def metrics(sim: dict) -> dict:
    curve, trades = sim["curve"], sim["trades"]
    if len(curve) < 2:
        return {"days": len(curve), "trades": 0}
    eq = [v for _, v in curve]
    d0, d1 = date.fromisoformat(curve[0][0]), date.fromisoformat(curve[-1][0])
    years = max((d1 - d0).days / 365.25, 1 / 365.25)
    total = eq[-1] - 1
    cagr = (eq[-1] ** (1 / years) - 1) if eq[-1] > 0 else -1.0
    peak, mdd = eq[0], 0.0
    for v in eq:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    rets = [eq[i] / eq[i - 1] - 1 for i in range(1, len(eq)) if eq[i - 1] > 0]
    mean = sum(rets) / len(rets) if rets else 0.0
    sd = math.sqrt(sum((r - mean) ** 2 for r in rets) / (len(rets) - 1)) if len(rets) > 1 else 0.0
    wins = [t["return_pct"] for t in trades if t["return_pct"] > 0]
    losses = [t["return_pct"] for t in trades if t["return_pct"] <= 0]
    avg_w = sum(wins) / len(wins) if wins else None
    avg_l = sum(losses) / len(losses) if losses else None
    gross_w = sum(wins)
    gross_l = -sum(losses)
    return {
        "start": curve[0][0], "end": curve[-1][0], "days": len(curve),
        "total_return_pct": total * 100, "cagr_pct": cagr * 100, "mdd_pct": mdd * 100,
        "sharpe": (mean / sd * math.sqrt(252)) if sd > 0 else None,
        "trades": len(trades), "win_rate_pct": (len(wins) / len(trades) * 100) if trades else None,
        "avg_win_pct": avg_w, "avg_loss_pct": avg_l,
        "payoff": (avg_w / -avg_l) if (avg_w is not None and avg_l) else None,
        "profit_factor": (gross_w / gross_l) if gross_l > 0 else None,
        "avg_days": (sum(t["days"] for t in trades) / len(trades)) if trades else None,
        "exposure_pct": sim["in_market_days"] / len(curve) * 100,
    }


# ---------- 전체 실행 ----------
def run(rule: dict, bars: list[dict], currency: str, *, stop_pct: float, target_pct: float, max_days: int,
        fee_pct: float, sell_tax_pct: float, slip_pct: float, warmup: int = 0) -> dict:
    """warmup: 앞쪽 몇 봉은 지표 준비용으로만 쓰고 거래하지 않는다."""
    if len(bars) - warmup < 60:
        raise ValueError(f"과거 데이터가 너무 짧아요 ({len(bars)}일). 기간을 늘리거나 다른 종목을 고르세요.")
    st = statuses(rule, bars, currency)
    sig = entry_signals(st)
    costs = {"fee_pct": fee_pct, "sell_tax_pct": sell_tax_pct, "slip_pct": slip_pct}
    exits = {"stop_pct": stop_pct, "target_pct": target_pct, "max_days": max_days}
    n = len(bars)
    cut = warmup + int((n - warmup) * SPLIT)
    full = simulate(bars, sig, warmup, n, **exits, **costs)
    parts = {
        "full": metrics(full),
        "in_sample": metrics(simulate(bars, sig, warmup, cut, **exits, **costs)),
        "out_sample": metrics(simulate(bars, sig, cut, n, **exits, **costs)),
        "buy_hold": metrics(buy_and_hold(bars, warmup, n, **costs)),
    }
    grid = []
    for sm in GRID:
        for tm in GRID:
            m = metrics(simulate(bars, sig, warmup, n, stop_pct=round(stop_pct * sm, 2),
                                 target_pct=round(target_pct * tm, 2), max_days=max_days, **costs))
            grid.append({"stop_pct": round(stop_pct * sm, 2), "target_pct": round(target_pct * tm, 2),
                         "total_return_pct": m.get("total_return_pct"), "trades": m.get("trades")})
    step = max(1, len(full["curve"]) // 300)       # 그래프용으로 줄임
    curve = full["curve"][::step]
    if curve[-1] != full["curve"][-1]:
        curve.append(full["curve"][-1])
    bh = buy_and_hold(bars, warmup, n, **costs)["curve"]
    bh_map = dict(bh)
    return {
        "metrics": parts, "grid": grid, "trades": full["trades"],
        "curve": [{"date": d, "strategy": round(v, 5), "buy_hold": round(bh_map[d], 5) if d in bh_map else None}
                  for d, v in curve],
        "signals": sum(sig[warmup:]), "verdict": verdict(parts, grid),
    }


def verdict(parts: dict, grid: list[dict]) -> dict:
    """결론 문구. 근거가 약하면 '매매 안 함'이 기본값 (CLAUDE.md 2절 9)."""
    f, o, bh = parts["full"], parts["out_sample"], parts["buy_hold"]
    reasons = []
    if f.get("trades", 0) < MIN_TRADES:
        reasons.append(f"거래 {f.get('trades', 0)}건으로 {MIN_TRADES}건 미만이라 우연일 수 있어요.")
    if (f.get("total_return_pct") or 0) <= 0:
        reasons.append("비용을 뺀 전체 수익이 0 이하예요.")
    if o.get("trades", 0) and (o.get("total_return_pct") or 0) <= 0:
        reasons.append("뒤 30% 확인 구간에서 수익이 0 이하예요.")
    if not o.get("trades"):
        reasons.append("뒤 30% 확인 구간에 거래가 없어 검증이 안 됐어요.")
    pos = sum(1 for g in grid if (g["total_return_pct"] or 0) > 0)
    if pos < 6:
        reasons.append(f"손절·목표를 조금 바꾸면 9개 중 {pos}개만 플러스라 설정에 민감해요.")
    if f.get("mdd_pct") is not None and bh.get("mdd_pct") is not None and f["mdd_pct"] < bh["mdd_pct"]:
        reasons.append("최대 낙폭이 그냥 보유했을 때보다 커요.")
    if reasons:
        return {"level": "weak", "title": "근거 부족 — 기본값은 '매매 안 함'", "reasons": reasons}
    return {"level": "ok", "title": "과거 데이터에서는 비용 뒤에도 플러스였어요",
            "reasons": ["모의 주문으로 3개월 이상 실제 기록을 쌓아 비교해 보세요. 과거 성과는 미래를 보장하지 않아요."]}


# ---------- 여러 종목 묶음 ----------
MIN_STOCKS = 3           # 이보다 적으면 '여러 종목' 비교 의미가 약함
BREADTH = 2 / 3          # 이 비율 이상 종목에서 플러스여야 '넓게 통함'으로 봄


def combine(rows: list[dict]) -> dict:
    """종목별 백테스트 결과를 한데 모은 요약과 결론.

    rows: [{"ticker","market","name","report": run() 결과 또는 None, "error": str|None}]
    거래는 종목마다 따로 복리로 계산된 것을 그대로 모은다 (자금 배분은 가정하지 않음).
    """
    done = [r for r in rows if r.get("report")]
    trades = [t for r in done for t in r["report"].get("trades", [])]
    rets = [t["return_pct"] for t in trades]
    wins = [x for x in rets if x > 0]
    losses = [x for x in rets if x <= 0]

    def full(r):
        return r["report"]["metrics"]["full"]

    def total(m):
        return m.get("total_return_pct")

    positive = sum(1 for r in done if (total(full(r)) or 0) > 0)
    oos = [r["report"]["metrics"]["out_sample"] for r in done]
    oos_tested = [m for m in oos if m.get("trades")]
    oos_positive = sum(1 for m in oos_tested if (total(m) or 0) > 0)
    beat = sum(1 for r in done if total(full(r)) is not None and total(r["report"]["metrics"]["buy_hold"]) is not None
               and total(full(r)) > total(r["report"]["metrics"]["buy_hold"]))
    ok_verdicts = sum(1 for r in done if r["report"]["verdict"]["level"] == "ok")

    def avg(xs):
        xs = [x for x in xs if x is not None]
        return sum(xs) / len(xs) if xs else None

    srt = sorted(rets)
    median = None
    if srt:
        m = len(srt) // 2
        median = srt[m] if len(srt) % 2 else (srt[m - 1] + srt[m]) / 2
    summary = {
        "stocks": len(rows), "tested": len(done), "failed": len(rows) - len(done),
        "trades": len(trades), "win_rate_pct": (len(wins) / len(trades) * 100) if trades else None,
        "avg_trade_pct": avg(rets), "median_trade_pct": median,
        "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None,
        "avg_days": avg([t["days"] for t in trades]),
        "positive_stocks": positive, "oos_tested": len(oos_tested), "oos_positive": oos_positive,
        "beat_buy_hold": beat, "ok_verdicts": ok_verdicts,
        "avg_total_return_pct": avg([total(full(r)) for r in done]),
        "avg_buy_hold_pct": avg([total(r["report"]["metrics"]["buy_hold"]) for r in done]),
        "avg_mdd_pct": avg([full(r).get("mdd_pct") for r in done]),
    }
    return {"summary": summary, "verdict": combined_verdict(summary)}


def combined_verdict(s: dict) -> dict:
    reasons = []
    if s["tested"] < MIN_STOCKS:
        reasons.append(f"계산된 종목이 {s['tested']}개라 '여러 종목에서 통하는지' 보기엔 적어요 ({MIN_STOCKS}개 이상 권장).")
    if s["trades"] < MIN_TRADES:
        reasons.append(f"모든 종목을 합쳐도 거래 {s['trades']}건으로 {MIN_TRADES}건 미만이에요.")
    if (s["avg_trade_pct"] or 0) <= 0:
        reasons.append("비용을 뺀 거래 1건당 평균 수익이 0 이하예요.")
    if s["tested"] and s["positive_stocks"] < s["tested"] * BREADTH:
        reasons.append(f"{s['tested']}개 종목 중 {s['positive_stocks']}개만 플러스라 일부 종목에서만 통했어요.")
    if s["oos_tested"] and s["oos_positive"] < s["oos_tested"] / 2:
        reasons.append(f"뒤 30% 확인 구간에서 {s['oos_tested']}개 중 {s['oos_positive']}개만 플러스예요.")
    if s["tested"] and s["beat_buy_hold"] < s["tested"] / 2:
        reasons.append(f"그냥 보유한 것보다 나은 종목이 {s['tested']}개 중 {s['beat_buy_hold']}개예요.")
    if reasons:
        return {"level": "weak", "title": "근거 부족 — 기본값은 '매매 안 함'", "reasons": reasons}
    return {"level": "ok", "title": "여러 종목에서 비용 뒤에도 플러스였어요",
            "reasons": ["관심 종목은 직접 고른 종목이라 선택 편향이 있을 수 있어요. 모의 주문으로 3개월 이상 기록을 쌓아 비교해 보세요.",
                        "과거 성과는 미래를 보장하지 않아요."]}
