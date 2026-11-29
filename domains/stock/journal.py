"""매매 일지·주간 복기 (trade-journal 스킬, CLAUDE.md 12절의 '3개월 기록' 근거).

- 모의 주문 기록을 '거래'(보유 0주 → 매수 → … → 다시 0주) 단위로 묶는다.
- 손익은 모의 장부와 같은 평균단가·원화 방식 (비용 포함).
- 메모(청산 이유, 규칙 준수, 배운 점)는 사용자가 쓴 것만 저장한다.
- 표본이 적으면 결론을 유보한다고 표시한다.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta

from domains.stock.market import KST

MIN_SAMPLE = 10            # 주간·전체 통계에서 이보다 적으면 '표본 적음'
RECORD_GOAL_DAYS = 90      # CLAUDE.md 12절: 최소 3개월 기록
SIGNAL_LOOKBACK = timedelta(days=5)


def _d(iso: str) -> date:
    return datetime.fromisoformat(iso).astimezone(KST).date() if "T" in iso else date.fromisoformat(iso[:10])


def week_key(iso: str) -> str:
    y, w, _ = _d(iso).isocalendar()
    return f"{y}-W{w:02d}"


def week_range(key: str) -> tuple[str, str]:
    y, w = key.split("-W")
    mon = date.fromisocalendar(int(y), int(w), 1)
    return mon.isoformat(), (mon + timedelta(days=6)).isoformat()


def round_trips(orders: list[dict], events: list[dict] | None = None) -> list[dict]:
    """주문 목록(시간순) → 거래 목록. 아직 보유 중이면 status='open'."""
    events = sorted(events or [], key=lambda e: e.get("at", ""))
    open_: dict[tuple[str, str], dict] = {}
    done: list[dict] = []
    for o in orders:
        if o.get("voided"):
            continue
        key = (o["ticker"], o["market"])
        gross_krw = o["qty"] * o["price"] * o["fx"]
        cost_krw = o["cost_local"] * o["fx"]
        t = open_.get(key)
        if o["side"] == "buy":
            if t is None:
                t = open_[key] = {
                    "id": o["id"], "ticker": o["ticker"], "market": o["market"], "name": o["name"],
                    "opened_at": o["at"], "closed_at": None, "status": "open", "orders": [],
                    "qty_bought": 0, "qty_sold": 0, "qty_open": 0, "buy_local": 0.0, "sell_local": 0.0,
                    "buy_cost_krw": 0.0, "basis_krw": 0.0, "pnl_krw": 0.0, "costs_krw": 0.0,
                    "fx_entry": o["fx"], "stop": None, "target": None, "entry_memo": o.get("memo", ""),
                }
            if t["stop"] is None and o.get("stop"):
                t["stop"], t["target"] = o.get("stop"), o.get("target")
            t["qty_bought"] += o["qty"]
            t["qty_open"] += o["qty"]
            t["buy_local"] += o["qty"] * o["price"]
            t["buy_cost_krw"] += gross_krw + cost_krw
            t["basis_krw"] += gross_krw + cost_krw
        else:
            if t is None or o["qty"] > t["qty_open"]:
                continue                      # 장부 계산에서 이미 막히는 경우라 여기선 건너뜀
            basis = t["basis_krw"] * o["qty"] / t["qty_open"]
            t["basis_krw"] -= basis
            t["qty_open"] -= o["qty"]
            t["qty_sold"] += o["qty"]
            t["sell_local"] += o["qty"] * o["price"]
            t["pnl_krw"] += gross_krw - cost_krw - basis
        t["costs_krw"] += cost_krw
        t["orders"].append(o["id"])
        if t["qty_open"] == 0:
            t["status"], t["closed_at"] = "closed", o["at"]
            done.append(open_.pop(key))
    trades = done + list(open_.values())
    for t in trades:
        _finish(t, events)
    return sorted(trades, key=lambda t: t["opened_at"])


def _finish(t: dict, events: list[dict]) -> None:
    t["avg_buy"] = t["buy_local"] / t["qty_bought"] if t["qty_bought"] else None
    t["avg_sell"] = t["sell_local"] / t["qty_sold"] if t["qty_sold"] else None
    t["return_pct"] = (t["pnl_krw"] / t["buy_cost_krw"] * 100) if (t["status"] == "closed" and t["buy_cost_krw"]) else None
    end = _d(t["closed_at"]) if t["closed_at"] else None
    t["days"] = (end - _d(t["opened_at"])).days + 1 if end else None
    t["week"] = week_key(t["closed_at"]) if t["closed_at"] else None
    # 계획 대비: 손절폭 1R 기준
    risk = None
    if t["stop"] and t["avg_buy"] and t["stop"] < t["avg_buy"]:
        risk = (t["avg_buy"] - t["stop"]) * t["qty_bought"] * t["fx_entry"]
    t["planned_risk_krw"] = risk
    t["r_multiple"] = (t["pnl_krw"] / risk) if (risk and t["status"] == "closed") else None
    if t["status"] != "closed":
        t["vs_plan"] = "보유 중"
    elif not t["stop"] and not t["target"]:
        t["vs_plan"] = "계획 없음"
    elif t["target"] and t["avg_sell"] >= t["target"] * 0.995:
        t["vs_plan"] = "목표가 도달"
    elif t["stop"] and t["avg_sell"] <= t["stop"] * 1.005:
        t["vs_plan"] = "손절가에서 청산" if t["avg_sell"] >= t["stop"] * 0.98 else "손절가보다 더 내려간 뒤 청산"
    else:
        t["vs_plan"] = "계획 중간에 청산"
    # 진입 전 5일 안에 같은 종목 조건 신호가 있었으면 연결
    opened = t["opened_at"][:19]
    since = (datetime.fromisoformat(t["opened_at"]) - SIGNAL_LOOKBACK).isoformat()[:19]
    sig = [e for e in events if e["ticker"] == t["ticker"] and e["market"] == t["market"]
           and since <= e.get("at", "")[:19] <= opened]
    t["signal"] = ({"rule_id": sig[-1].get("rule_id"), "rule": sig[-1].get("rule"), "at": sig[-1].get("at")}
                   if sig else None)


def stats(trades: list[dict], notes: dict | None = None) -> dict:
    """완료 거래 통계 (비용 차감 후)."""
    notes = notes or {}
    closed = [t for t in trades if t["status"] == "closed"]
    n = len(closed)
    wins = [t for t in closed if t["pnl_krw"] > 0]
    losses = [t for t in closed if t["pnl_krw"] <= 0]
    avg_w = sum(t["return_pct"] for t in wins) / len(wins) if wins else None
    avg_l = sum(t["return_pct"] for t in losses) / len(losses) if losses else None
    rs = [t["r_multiple"] for t in closed if t["r_multiple"] is not None]
    judged = [notes[t["id"]]["followed"] for t in closed
              if t["id"] in notes and notes[t["id"]].get("followed") in ("yes", "no")]
    return {
        "trades": n, "wins": len(wins), "losses": len(losses),
        "win_rate_pct": len(wins) / n * 100 if n else None,
        "avg_win_pct": avg_w, "avg_loss_pct": avg_l,
        "payoff": (avg_w / -avg_l) if (avg_w is not None and avg_l) else None,
        "expectancy_krw": sum(t["pnl_krw"] for t in closed) / n if n else None,
        "total_pnl_krw": sum(t["pnl_krw"] for t in closed),
        "costs_krw": sum(t["costs_krw"] for t in closed),
        "avg_r": sum(rs) / len(rs) if rs else None, "r_count": len(rs),
        "best_pct": max((t["return_pct"] for t in closed), default=None),
        "worst_pct": min((t["return_pct"] for t in closed), default=None),
        "rules_followed_pct": (judged.count("yes") / len(judged) * 100) if judged else None,
        "rules_judged": len(judged),
        "no_plan": sum(1 for t in closed if t["vs_plan"] == "계획 없음"),
        "small_sample": n < MIN_SAMPLE,
    }


def weekly(trades: list[dict], notes: dict, week_notes: dict) -> list[dict]:
    weeks: dict[str, list[dict]] = {}
    for t in trades:
        if t["status"] == "closed":
            weeks.setdefault(t["week"], []).append(t)
    for k in week_notes:
        weeks.setdefault(k, [])
    out = []
    for k in sorted(weeks, reverse=True):
        a, b = week_range(k)
        out.append({"week": k, "from": a, "to": b, **stats(weeks[k], notes),
                    "trade_ids": [t["id"] for t in weeks[k]], "memo": (week_notes.get(k) or {}).get("text", "")})
    return out


def progress(orders: list[dict], today: date) -> dict:
    live = [o for o in orders if not o.get("voided")]
    if not live:
        return {"first": None, "days": 0, "goal_days": RECORD_GOAL_DAYS, "pct": 0.0}
    first = min(_d(o["at"]) for o in live)
    days = (today - first).days + 1
    return {"first": first.isoformat(), "days": days, "goal_days": RECORD_GOAL_DAYS,
            "pct": min(100.0, days / RECORD_GOAL_DAYS * 100)}


def compare_backtests(trades: list[dict], reports: list[dict]) -> list[dict]:
    """같은 종목·같은 조건 문구의 최근 백테스트와 실제(모의) 결과 비교."""
    groups: dict[tuple, list[dict]] = {}
    for t in trades:
        if t["status"] == "closed" and t["signal"]:
            groups.setdefault((t["ticker"], t["market"], t["signal"]["rule"]), []).append(t)
    rows = []
    for (ticker, market, rule), ts in groups.items():
        rep = next((r for r in reports if r["ticker"] == ticker and r["market"] == market
                    and r.get("rule_text") == rule), None)
        bt = None
        if rep:
            bts = rep.get("trades") or []
            f = rep["metrics"]["full"]
            bt = {"id": rep["id"], "trades": f.get("trades"), "win_rate_pct": f.get("win_rate_pct"),
                  "avg_trade_pct": (sum(x["return_pct"] for x in bts) / len(bts)) if bts else None,
                  "period": f"{f.get('start')}~{f.get('end')}"}
        s = stats(ts)
        rows.append({"ticker": ticker, "market": market, "name": ts[0]["name"], "rule": rule,
                     "actual": {"trades": s["trades"], "win_rate_pct": s["win_rate_pct"],
                                "avg_trade_pct": sum(t["return_pct"] for t in ts) / len(ts)},
                     "backtest": bt})
    return rows


def review_markdown(w: dict, trades: list[dict], notes: dict) -> str:
    """journal/reviews/YYYY-Www.md (스킬 형식)."""
    def p(v, d=1):
        return "확인 불가" if v is None else f"{v:+.{d}f}%"
    L = [f"# 주간 복기 {w['week']} ({w['from']} ~ {w['to']})", "",
         "| 항목 | 값 |", "|---|---|",
         f"| 완료 거래 | {w['trades']}건 (이익 {w['wins']} / 손실 {w['losses']}) |",
         f"| 승률 | {'확인 불가' if w['win_rate_pct'] is None else format(w['win_rate_pct'], '.0f') + '%'} |",
         f"| 평균 이익 / 평균 손실 | {p(w['avg_win_pct'])} / {p(w['avg_loss_pct'])} |",
         f"| 손익비 | {'확인 불가' if w['payoff'] is None else format(w['payoff'], '.2f')} |",
         f"| 거래당 기대값 (비용 차감 후) | {'확인 불가' if w['expectancy_krw'] is None else format(w['expectancy_krw'], '+,.0f') + '원'} |",
         f"| 합계 손익 / 비용 | {w['total_pnl_krw']:+,.0f}원 / {w['costs_krw']:,.0f}원 |",
         f"| 평균 R | {'확인 불가' if w['avg_r'] is None else format(w['avg_r'], '+.2f')} ({w['r_count']}건) |",
         f"| 규칙 준수 | {'확인 불가' if w['rules_followed_pct'] is None else format(w['rules_followed_pct'], '.0f') + '%'} ({w['rules_judged']}건 응답) |",
         f"| 계획(손절·목표) 없이 한 거래 | {w['no_plan']}건 |", ""]
    if w["small_sample"]:
        L += [f"> 거래 {w['trades']}건으로 표본이 적어 결론을 유보해요.", ""]
    L += ["## 거래", "| 종목 | 기간 | 손익 | 계획 대비 | 신호 | 규칙 | 메모 |", "|---|---|---|---|---|---|---|"]
    follow = {"yes": "지킴", "no": "안 지킴"}
    for t in trades:
        if t["id"] not in w["trade_ids"]:
            continue
        n = notes.get(t["id"], {})
        memo = " / ".join(x for x in (n.get("exit_reason"), n.get("lesson")) if x).replace("|", "/")
        L.append(f"| {t['name']} | {t['opened_at'][:10]}~{t['closed_at'][:10]} | {p(t['return_pct'])} "
                 f"({t['pnl_krw']:+,.0f}원) | {t['vs_plan']} | {(t['signal'] or {}).get('rule') or '-'} | "
                 f"{follow.get(n.get('followed'), '-')} | {memo or '-'} |")
    L += ["", "## 이번 주 메모", w["memo"] or "(없음)", "",
          "_모의 거래 기록이며 미래 성과를 보장하지 않아요._", ""]
    return "\n".join(L)
