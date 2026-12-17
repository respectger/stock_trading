"""주간 성과 리포트: 모의 자동매매 실제 결과 vs 백테스트 기대치 (CLAUDE.md v0.4 12절 1단계 게이트).

12절 1단계 → 2단계 게이트의 "백테스트 대비 크게 나빠지지 않음"을 판단할 근거를 만든다.
- 실제: 자동매매 청산 거래(auto_positions, 비용 차감 후)
- 기대: 전략을 등록할 때 쓴 백테스트 (종목 전략 = 백테스트 리포트 전체 구간, 묶음 = walk-forward 시험 구간 + OOS 합산)
- 비교: 거래당 평균 수익, 승률, 평균 보유일, 거래 속도(기간 대비 건수)

괴리 판단 기준 (추천값 [확인 필요]):
- 누적 청산 거래 MIN_TRADES(10)건 미만이면 '판단 보류' (표본이 너무 작음)
- 거래당 평균 수익이 백테스트보다 GAP_AVG_PP(2.0)%p 넘게 낮거나, 승률이 GAP_WIN_PP(20)%p 넘게 낮으면 '큰 괴리'
'큰 괴리'는 알림과 리포트 경고만 한다. 자동 강등은 하지 않는다 (12절 자동 강등은 실계좌 단계의 괴리 기준).
과거·모의 성과이며 미래 수익을 보장하지 않는다.
"""
from __future__ import annotations

from datetime import date

from domains.stock import journal as jr

MIN_TRADES = 10
GAP_AVG_PP = 2.0
GAP_WIN_PP = 20.0


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _years(start: str | None, end: str | None) -> float | None:
    if not start or not end:
        return None
    d = (date.fromisoformat(end[:10]) - date.fromisoformat(start[:10])).days
    return d / 365.25 if d > 0 else None


def expect_single(report: dict | None) -> dict | None:
    """종목 전략: 등록 때 저장한 백테스트 리포트(전체 구간)."""
    if not report:
        return None
    full = (report.get("metrics") or {}).get("full") or {}
    trades = report.get("trades") or []
    yrs = _years(full.get("start"), full.get("end"))
    return {"source": f"백테스트 {report.get('id')} ({full.get('start')}~{full.get('end')})",
            "trades": full.get("trades"), "win_rate_pct": full.get("win_rate_pct"),
            "avg_trade_pct": _avg([t.get("return_pct") for t in trades]), "avg_days": full.get("avg_days"),
            "trades_per_year": (full.get("trades") or 0) / yrs if yrs else None}


def expect_basket(check: dict | None, report_name: str | None = None) -> dict | None:
    """묶음 전략: 검증 리포트의 walk-forward 시험 구간 5개 + OOS 를 거래 수로 가중 합산."""
    if not check:
        return None
    parts = [f["result"] for f in check.get("folds") or []] + [(check.get("oos") or {}).get("result") or {}]
    parts = [p for p in parts if p.get("trades")]
    n = sum(p["trades"] for p in parts)
    if not n:
        return None

    def w(key):
        xs = [(p.get(key), p["trades"]) for p in parts if p.get(key) is not None]
        tot = sum(t for _, t in xs)
        return sum(v * t for v, t in xs) / tot if tot else None

    start = min((p.get("start") for p in parts if p.get("start")), default=None)
    end = max((p.get("end") for p in parts if p.get("end")), default=None)
    yrs = _years(start, end)
    return {"source": f"검증 리포트 {report_name or ''} (WF 시험+OOS {start}~{end})".replace("  ", " "),
            "trades": n, "win_rate_pct": w("win_rate_pct"), "avg_trade_pct": w("avg_trade_pct"),
            "avg_days": w("avg_days"), "trades_per_year": n / yrs if yrs else None,
            "note": "백테스트는 보유 종목 수·하루 매수 횟수 제한 없이 모든 신호를 거래해요. 실제 속도는 더 느릴 수 있어요."}


def _actual(closed: list[dict]) -> dict:
    n = len(closed)
    wins = [p for p in closed if (p.get("pnl_krw") or 0) > 0]
    return {"trades": n, "win_rate_pct": len(wins) / n * 100 if n else None,
            "avg_trade_pct": _avg([p.get("return_pct") for p in closed]),
            "avg_days": _avg([p.get("days") for p in closed]),
            "pnl_krw": sum(p.get("pnl_krw") or 0.0 for p in closed)}


def judge(actual: dict, exp: dict | None) -> dict:
    if exp is None:
        return {"level": "unknown", "text": "백테스트 기대치를 확인할 수 없어요 (확인 불가)."}
    if actual["trades"] < MIN_TRADES:
        return {"level": "wait", "text": f"누적 청산 {actual['trades']}건으로 {MIN_TRADES}건 미만이라 판단 보류."}
    gaps = []
    if exp.get("avg_trade_pct") is not None and actual["avg_trade_pct"] is not None:
        d = actual["avg_trade_pct"] - exp["avg_trade_pct"]
        if d < -GAP_AVG_PP:
            gaps.append(f"거래당 평균 {d:+.2f}%p")
    if exp.get("win_rate_pct") is not None and actual["win_rate_pct"] is not None:
        d = actual["win_rate_pct"] - exp["win_rate_pct"]
        if d < -GAP_WIN_PP:
            gaps.append(f"승률 {d:+.1f}%p")
    if gaps:
        return {"level": "gap", "text": "백테스트보다 크게 나빠요: " + ", ".join(gaps) + ". 전략 점검이 필요해요."}
    return {"level": "ok", "text": "백테스트 기대치에서 크게 벗어나지 않아요."}


def weekly(positions: list[dict], strategies: list[dict], expectations: dict, week: str, today: date) -> dict:
    """week(YYYY-Www) 주간 리포트. expectations[strategy_id] = expect_* 결과 (없으면 None)."""
    start, end = jr.week_range(week)
    rows = []
    for st in strategies:
        mine = [p for p in positions if p["strategy_id"] == st["id"]]
        closed = [p for p in mine if p["status"] == "closed" and p.get("exit_at")]
        week_closed = [p for p in closed if start <= p["exit_at"][:10] <= end]
        first = min((p["opened_at"][:10] for p in mine if p.get("opened_at")), default=None)
        days = (today - date.fromisoformat(first)).days + 1 if first else 0
        exp = expectations.get(st["id"])
        cum = _actual(closed)
        pace = None
        if exp and exp.get("trades_per_year") and days:
            pace = {"expected": exp["trades_per_year"] * days / 365.25, "actual": cum["trades"], "days": days}
        rows.append({"strategy_id": st["id"], "name": st["name"], "kind": st.get("kind", "single"),
                     "enabled": st.get("enabled"), "week": _actual(week_closed), "cumulative": cum,
                     "open": sum(1 for p in mine if p["status"] == "open"), "expected": exp, "pace": pace,
                     "verdict": judge(cum, exp),
                     "week_trades": [{k: p.get(k) for k in ("ticker", "name", "entry_date", "exit_at", "exit_reason",
                                                            "return_pct", "pnl_krw", "days")} for p in week_closed]})
    total_week = _actual([p for p in positions if p["status"] == "closed" and p.get("exit_at")
                          and start <= p["exit_at"][:10] <= end])
    return {"week": week, "from": start, "to": end, "rows": rows, "total_week": total_week,
            "gaps": [r["name"] for r in rows if r["verdict"]["level"] == "gap"],
            "criteria": {"min_trades": MIN_TRADES, "gap_avg_pp": GAP_AVG_PP, "gap_win_pp": GAP_WIN_PP,
                         "note": "괴리 기준은 추천값 [확인 필요]. 큰 괴리는 알림만 하고 자동 강등은 하지 않아요."},
            "note": "모의 자동매매 결과와 과거 백테스트 비교예요. 과거·모의 성과는 미래를 보장하지 않아요."}


def _p(v, fmt="{:+.2f}%"):
    return "확인 불가" if v is None else fmt.format(v)


def markdown(rep: dict, created_at: str) -> str:
    out = [f"# 자동매매 주간 성과 {rep['week']} ({rep['from']}~{rep['to']})", "",
           f"작성: {created_at} · 출처: 모의 자동매매 기록(journal/auto), 백테스트·검증 리포트", "",
           f"이번 주 청산 {rep['total_week']['trades']}건 · 손익 {rep['total_week']['pnl_krw']:+,.0f}원 (비용 차감 후)", ""]
    if rep["gaps"]:
        out += [f"**경고: 백테스트보다 크게 나쁜 전략 — {', '.join(rep['gaps'])}**", ""]
    for r in rep["rows"]:
        e, c, w = r["expected"] or {}, r["cumulative"], r["week"]
        out += [f"## {r['name']}", "", f"판단: {r['verdict']['text']}", "",
                "| 항목 | 이번 주 | 누적(모의) | 백테스트 기대 |", "|---|---|---|---|",
                f"| 청산 거래 | {w['trades']}건 | {c['trades']}건 | {e.get('trades', '확인 불가')}건 |",
                f"| 승률 | {_p(w['win_rate_pct'], '{:.1f}%')} | {_p(c['win_rate_pct'], '{:.1f}%')} | "
                f"{_p(e.get('win_rate_pct'), '{:.1f}%')} |",
                f"| 거래당 평균 | {_p(w['avg_trade_pct'])} | {_p(c['avg_trade_pct'])} | {_p(e.get('avg_trade_pct'))} |",
                f"| 평균 보유일 | {_p(w['avg_days'], '{:.1f}일')} | {_p(c['avg_days'], '{:.1f}일')} | "
                f"{_p(e.get('avg_days'), '{:.1f}일')} |",
                f"| 손익 | {w['pnl_krw']:+,.0f}원 | {c['pnl_krw']:+,.0f}원 | - |", ""]
        if r["pace"]:
            out.append(f"거래 속도: {r['pace']['days']}일 동안 {r['pace']['actual']}건 (백테스트 속도면 약 "
                       f"{r['pace']['expected']:.1f}건). 보유 중 {r['open']}건.")
        if e.get("source"):
            out.append(f"기대치 출처: {e['source']}" + (f" — {e['note']}" if e.get("note") else ""))
        if r["week_trades"]:
            out += ["", "| 종목 | 진입 | 청산 | 사유 | 수익률 | 손익 |", "|---|---|---|---|---|---|"]
            for t in r["week_trades"]:
                out.append(f"| {t['name']} | {t['entry_date']} | {(t['exit_at'] or '')[:10]} | {t['exit_reason']} | "
                           f"{_p(t['return_pct'])} | {(t['pnl_krw'] or 0):+,.0f}원 |")
        out.append("")
    cr = rep["criteria"]
    out += [f"괴리 기준: 누적 {cr['min_trades']}건 이상에서 거래당 평균 {cr['gap_avg_pp']:g}%p 또는 승률 "
            f"{cr['gap_win_pp']:g}%p 넘게 낮으면 '큰 괴리' [확인 필요]. 자동 강등은 하지 않아요.", "",
            "과거·모의 성과이며 미래를 보장하지 않음. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있음.", ""]
    return "\n".join(out)
