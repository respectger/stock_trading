"""스윙 전략 규칙 확정용 walk-forward + 아웃오브샘플(OOS) 검증 (CLAUDE.md 7절, 12절 0단계 게이트).

2026-11-30 사용자 확정
- 후보는 미리 고정한 2개(STRATEGIES)뿐. 종목마다 파라미터를 따로 맞추지 않는다.
- 구간(날짜 기준): 마지막 OOS_YEARS년 = OOS, 그 앞 FOLDS년 = walk-forward 시험 구간.
  각 회차는 직전 TRAIN_YEARS년(학습)에서만 손절·목표 주변값(backtest.GRID 3×3) 중 하나를 고르고,
  다음 1년(시험)에 그대로 적용한다. OOS도 직전 3년 학습으로 고른 값을 쓴다.
  고를 때 R:R(목표/손절)이 1.5 미만인 조합은 뺀다 (3절).
- 신호·진입·청산·비용 규칙은 backtest.simulate 와 같다 (다음 날 시가 진입, 같은 날 손절·목표면 손절).
- 수익 = 종목별 수익을 같은 비중으로 평균 (종목당 가진 돈 전부, 자금 배분은 가정하지 않음).
결과는 과거 성과이며 미래를 보장하지 않는다. 게이트를 통과해도 추천이 아니라 1단계(모의) 후보다.
"""
from __future__ import annotations

from bisect import bisect_left
from datetime import date

from domains.stock import backtest as bt
from domains.stock import conditions as cond

STRATEGIES: list[dict] = [
    {"key": "A", "label": "추세 속 재돌파", "style": "스윙",
     "rule": {"conds": [{"type": "ma_above", "value": None, "n": 60},
                        {"type": "ma_cross_up", "value": None, "n": 20}]},
     "stop_pct": 6.0, "target_pct": 12.0, "max_days": 30},
    {"key": "B", "label": "추세 속 눌림 반등", "style": "스윙",
     "rule": {"conds": [{"type": "ma_above", "value": None, "n": 120},
                        {"type": "rsi_below", "value": 35.0, "n": None}]},
     "stop_pct": 5.0, "target_pct": 9.0, "max_days": 15},
]
TRAIN_YEARS, FOLDS, OOS_YEARS = 3, 5, 2
MIN_RR = 1.5
MIN_TRAIN_TRADES = 30   # 학습 구간 거래가 이보다 적으면 주변값을 고르지 않고 기본값을 쓴다 (적은 거래로 고르면 우연에 맞춤)
# 0단계 게이트 (2026-11-30 사용자가 추천값으로 확정)
GATE = {"wf_folds_positive": 3, "min_trades": 30, "positive_stock_ratio": 0.5}


def _shift(d: date, years: int) -> date:
    try:
        return d.replace(year=d.year + years)
    except ValueError:                      # 2월 29일
        return d.replace(year=d.year + years, day=28)


def windows(end: str) -> dict:
    """마지막 날짜 → 회차별 (학습 시작, 시험 시작, 시험 끝) ISO 날짜. 끝 날짜는 포함하지 않는다."""
    e = date.fromisoformat(end)
    oos_start = _shift(e, -OOS_YEARS)
    wf_start = _shift(oos_start, -FOLDS)
    folds = []
    for k in range(FOLDS):
        test0 = _shift(wf_start, k)
        folds.append({"train": (_shift(test0, -TRAIN_YEARS).isoformat(), test0.isoformat()),
                      "test": (test0.isoformat(), _shift(test0, 1).isoformat())})
    # end 날짜 봉까지 포함하려고 하루 뒤를 끝으로 둔다
    oos = {"train": (_shift(oos_start, -TRAIN_YEARS).isoformat(), oos_start.isoformat()),
           "test": (oos_start.isoformat(), date.fromordinal(e.toordinal() + 1).isoformat())}
    return {"folds": folds, "oos": oos, "data_start_needed": folds[0]["train"][0]}


def grid(strategy: dict) -> list[tuple[float, float]]:
    """주변값 후보 (손절 %, 목표 %). R:R 1.5 미만은 뺀다."""
    s, t = strategy["stop_pct"], strategy["target_pct"]
    out = [(round(s * a, 2), round(t * b, 2)) for a in bt.GRID for b in bt.GRID]
    return [(x, y) for x, y in out if y / x >= MIN_RR]


def regime_allow(index_bars: list[dict], n: int = 200, mode: str = "up"):
    """시장 국면 필터. 그날 종가 기준 지수가 n일 이동평균 위(up)/아래(down)인 날짜만 신호를 받는다.

    신호는 그날 종가에 나고 진입은 다음 날 시가라, 그날 지수 종가를 써도 룩어헤드가 아니다.
    지수 데이터가 없는 날(이동평균 계산 전 포함)은 신호를 받지 않는다 (모르면 매매 안 함).
    """
    ok, window, total = set(), [], 0.0
    for b in index_bars:
        c = b.get("close")
        if not c:
            continue
        window.append(c)
        total += c
        if len(window) > n:
            total -= window.pop(0)
        if len(window) == n and ((c > total / n) if mode == "up" else (c < total / n)):
            ok.add(b["date"])
    return ok.__contains__


def prepare(strategy: dict, series: list[dict], allow=None) -> list[dict]:
    """series: [{"ticker","name","bars","currency"}] → 신호를 한 번만 계산해 둔다 (i번째 신호는 i번째 봉까지만 봄).
    allow(date) 가 있으면 그 날짜에 난 신호만 남긴다 (시장 국면 필터)."""
    out = []
    for s in series:
        bars = s["bars"]
        if not bars:
            continue
        sig = bt.entry_signals(bt.statuses(strategy["rule"], bars, s.get("currency", "KRW")))
        if allow is not None:
            sig = [x and allow(b["date"]) for x, b in zip(sig, bars)]
        out.append({**s, "signals": sig, "dates": [b["date"] for b in bars]})
    return out


def run_window(prepped: list[dict], span: tuple[str, str], *, stop_pct: float, target_pct: float,
               max_days: int, costs: dict) -> dict:
    """한 구간 [span[0], span[1]) 에서 종목별로 거래하고 모은다."""
    per, trades = [], []
    for s in prepped:
        i0, i1 = bisect_left(s["dates"], span[0]), bisect_left(s["dates"], span[1])
        if i1 - i0 < 2:
            continue
        sim = bt.simulate(s["bars"], s["signals"], i0, i1, stop_pct=stop_pct, target_pct=target_pct,
                          max_days=max_days, **costs)
        m = bt.metrics(sim)
        bh = bt.metrics(bt.buy_and_hold(s["bars"], i0, i1, **costs))
        per.append({"ticker": s["ticker"], "name": s.get("name"), "total_return_pct": m.get("total_return_pct"),
                    "mdd_pct": m.get("mdd_pct"), "sharpe": m.get("sharpe"), "cagr_pct": m.get("cagr_pct"),
                    "trades": m.get("trades", 0), "buy_hold_pct": bh.get("total_return_pct"),
                    "buy_hold_mdd_pct": bh.get("mdd_pct"), "in_market_pct": sim["in_market_days"] / (i1 - i0) * 100})
        trades += sim["trades"]
    return aggregate(per, trades, span)


def _avg(xs):
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def aggregate(per: list[dict], trades: list[dict], span: tuple[str, str]) -> dict:
    rets = [t["return_pct"] for t in trades]
    wins, losses = [x for x in rets if x > 0], [x for x in rets if x <= 0]
    avg_w, avg_l = _avg(wins), _avg(losses)
    return {
        "start": span[0], "end": span[1], "stocks": len(per), "trades": len(trades),
        "avg_return_pct": _avg([p["total_return_pct"] for p in per]),      # 종목 같은 비중 평균
        "avg_buy_hold_pct": _avg([p["buy_hold_pct"] for p in per]),
        "avg_buy_hold_mdd_pct": _avg([p.get("buy_hold_mdd_pct") for p in per]),
        "avg_in_market_pct": _avg([p.get("in_market_pct") for p in per]),
        "avg_cagr_pct": _avg([p["cagr_pct"] for p in per]),
        "avg_mdd_pct": _avg([p["mdd_pct"] for p in per]),
        "avg_sharpe": _avg([p["sharpe"] for p in per]),
        "positive_stocks": sum(1 for p in per if (p["total_return_pct"] or 0) > 0),
        "traded_stocks": sum(1 for p in per if p["trades"]),          # 거래 없는 종목은 비율 계산에서 뺀다
        "win_rate_pct": len(wins) / len(trades) * 100 if trades else None,
        "avg_trade_pct": _avg(rets),
        "payoff": avg_w / -avg_l if (avg_w is not None and avg_l) else None,
        "profit_factor": sum(wins) / -sum(losses) if losses and sum(losses) < 0 else None,
        "avg_days": _avg([t["days"] for t in trades]),
        "per_stock": per,
    }


def choose(prepped: list[dict], strategy: dict, span: tuple[str, str], costs: dict) -> dict:
    """학습 구간에서 거래 1건당 평균 수익이 가장 높은 주변값. 거래가 MIN_TRAIN_TRADES 미만이면 기본값."""
    best = None
    for stop, target in grid(strategy):
        r = run_window(prepped, span, stop_pct=stop, target_pct=target, max_days=strategy["max_days"], costs=costs)
        score = r["avg_trade_pct"]
        if score is not None and r["trades"] >= MIN_TRAIN_TRADES and (best is None or score > best["score"]):
            best = {"stop_pct": stop, "target_pct": target, "score": score, "trades": r["trades"]}
    return best or {"stop_pct": strategy["stop_pct"], "target_pct": strategy["target_pct"], "score": None, "trades": 0}


def validate(strategy: dict, series: list[dict], costs: dict, end: str | None = None, allow=None) -> dict:
    """한 전략 전체 검증. costs: fee_pct, sell_tax_pct, slip_pct. allow: 시장 국면 필터 (regime_allow)."""
    prepped = prepare(strategy, series, allow)
    if not prepped:
        raise ValueError("검증할 종목 데이터가 없어요.")
    end = end or max(s["dates"][-1] for s in prepped)
    win = windows(end)
    folds = []
    for f in win["folds"] + [win["oos"]]:
        pick = choose(prepped, strategy, f["train"], costs)
        test = run_window(prepped, f["test"], stop_pct=pick["stop_pct"], target_pct=pick["target_pct"],
                          max_days=strategy["max_days"], costs=costs)
        folds.append({"train": f["train"], "test": f["test"], "chosen": pick, "result": test})
    oos = folds.pop()
    wf_total = 1.0
    for f in folds:
        wf_total *= 1 + (f["result"]["avg_return_pct"] or 0) / 100
    wf_trades = sum(f["result"]["trades"] for f in folds)
    checks = gate_checks(folds, (wf_total - 1) * 100, wf_trades, oos["result"])
    return {"key": strategy["key"], "label": strategy["label"], "style": strategy["style"],
            "rule_text": cond.describe(strategy["rule"], series[0].get("currency", "KRW")),
            "base": {k: strategy[k] for k in ("stop_pct", "target_pct", "max_days")},
            "folds": folds, "oos": oos, "wf_total_pct": (wf_total - 1) * 100, "wf_trades": wf_trades,
            "combos_tested": len(grid(strategy)) * (FOLDS + 1),
            "checks": checks, "passed": all(c["ok"] for c in checks)}


def gate_checks(folds: list[dict], wf_total_pct: float, wf_trades: int, oos: dict) -> list[dict]:
    pos_folds = sum(1 for f in folds if (f["result"]["avg_return_pct"] or 0) > 0)
    traded = oos.get("traded_stocks", oos["stocks"])
    ratio = oos["positive_stocks"] / traded if traded else 0
    g = GATE
    return [
        {"name": "walk-forward 시험 구간 합산 수익 (비용 후)", "value": f"{wf_total_pct:+.2f}%", "need": "> 0",
         "ok": wf_total_pct > 0},
        {"name": "walk-forward 플러스 회차", "value": f"{pos_folds}/{len(folds)}",
         "need": f"{g['wf_folds_positive']}회 이상", "ok": pos_folds >= g["wf_folds_positive"]},
        {"name": "OOS 수익 (비용 후)", "value": f"{oos['avg_return_pct'] or 0:+.2f}%", "need": "> 0",
         "ok": (oos["avg_return_pct"] or 0) > 0},
        {"name": "walk-forward 거래 수", "value": f"{wf_trades}건", "need": f"{g['min_trades']}건 이상",
         "ok": wf_trades >= g["min_trades"]},
        {"name": "OOS 거래 수", "value": f"{oos['trades']}건", "need": f"{g['min_trades']}건 이상",
         "ok": oos["trades"] >= g["min_trades"]},
        {"name": "OOS 플러스 종목 비율 (거래 있던 종목 중)", "value": f"{oos['positive_stocks']}/{traded}",
         "need": f"{g['positive_stock_ratio']:.0%} 이상", "ok": ratio >= g["positive_stock_ratio"]},
    ]


def decide(results: list[dict]) -> dict:
    """게이트 통과 전략 중 walk-forward 합산이 가장 높은 1개를 확정 후보로. OOS는 고르는 데 쓰지 않는다."""
    ok = sorted([r for r in results if r["passed"]], key=lambda r: -r["wf_total_pct"])
    if not ok:
        return {"selected": None, "title": "게이트 통과 전략 없음 — 기본값은 '매매 안 함'"}
    r = ok[0]
    return {"selected": r["key"], "title": f"후보 {r['key']} ({r['label']})가 0단계 게이트를 통과했어요",
            "params": {"stop_pct": r["oos"]["chosen"]["stop_pct"], "target_pct": r["oos"]["chosen"]["target_pct"],
                       "max_days": r["base"]["max_days"]}}


def _f(v, fmt="{:+.2f}%"):
    return "확인 불가" if v is None else fmt.format(v)


def markdown(report: dict) -> str:
    """리포트 → 사람이 읽는 표 (reports/strategy/ 에 저장)."""
    d, meta = report["decision"], report["meta"]
    lines = [f"# 스윙 전략 0단계 게이트 검증 ({meta['created_at']})", "", f"**결론: {d['title']}**", ""]
    if d["selected"]:
        p = d["params"]
        lines += [f"확정 규칙 후보: 손절 -{p['stop_pct']}% / 목표 +{p['target_pct']}% / 최대 {p['max_days']}거래일 "
                  "(마지막 학습 3년에서 고른 값). 지금 자동매매 화면은 조건 1개 전략만 받아서, "
                  "이 묶음 규칙을 등록하려면 등록 기능 추가가 먼저 필요해요.", ""]
    lines += ["## 데이터와 비용", "| 항목 | 값 |", "|---|---|",
              f"| 종목 | {meta['universe']} ({meta['stocks']}개 받음, {meta['failed']}개 실패) |",
              f"| 시세 출처 | {meta['source']} (받은 시각 {meta['created_at']}) |",
              f"| 기간 | {meta['data_start']} ~ {meta['data_end']} |",
              f"| 비용 | 수수료 {meta['costs']['fee_pct']}% (사고팔 때), 매도세 {meta['costs']['sell_tax_pct']}%, "
              f"슬리피지 {meta['costs']['slip_pct']}% · {meta['costs_source']} |", ""]
    for r in report["results"]:
        lines += [f"## 후보 {r['key']}. {r['label']} — {'게이트 통과' if r['passed'] else '게이트 미통과'}",
                  f"규칙: {r['rule_text']} → 다음 날 시가 진입. 기본 손절 -{r['base']['stop_pct']}% / "
                  f"목표 +{r['base']['target_pct']}% / 최대 {r['base']['max_days']}거래일. "
                  f"시험한 주변값 조합 {r['combos_tested']}개.", "",
                  "| 구간 | 시험 기간 (끝 날짜 제외) | 고른 손절/목표 | 거래 | 평균 수익 | 그냥 보유 | 평균 MDD | 평균 Sharpe | 승률 | 손익비 |",
                  "|---|---|---|---|---|---|---|---|---|---|"]
        for i, f in enumerate(r["folds"] + [r["oos"]]):
            x, c = f["result"], f["chosen"]
            name = "OOS" if i == len(r["folds"]) else f"WF {i + 1}"
            lines.append(f"| {name} | {f['test'][0]}~{f['test'][1]} | -{c['stop_pct']}/+{c['target_pct']} | "
                         f"{x['trades']} | {_f(x['avg_return_pct'])} | {_f(x['avg_buy_hold_pct'])} | "
                         f"{_f(x['avg_mdd_pct'])} | {_f(x['avg_sharpe'], '{:.2f}')} | "
                         f"{_f(x['win_rate_pct'], '{:.1f}%')} | {_f(x['payoff'], '{:.2f}')} |")
        lines += ["", "| 게이트 조건 | 값 | 기준 | 판정 |", "|---|---|---|---|"]
        lines += [f"| {c['name']} | {c['value']} | {c['need']} | {'통과' if c['ok'] else '미달'} |" for c in r["checks"]]
        lines.append("")
    lines += ["## 한계", *[f"- {n}" for n in report["notes"]], "",
              "과거 성과이며 미래를 보장하지 않음. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있음."]
    return "\n".join(lines) + "\n"


NOTES = [
    "종목은 오늘 기준 시가총액 상위라 그동안 상장폐지·순위 밖으로 밀려난 종목이 빠져 있고, 결과적으로 많이 오른 종목을 미리 알고 고른 셈이에요 "
    "(생존편향·종목 선택의 룩어헤드). 실제보다 좋게 나올 수 있으니 '그냥 보유' 열과 꼭 비교하세요.",
    "수익은 종목마다 가진 돈 전부로 복리 계산한 값을 같은 비중으로 평균했어요 (거래 없는 종목은 0%로 포함). 실제 자금 배분·동시 보유 8종목 한도는 반영하지 않았어요.",
    "같은 날 손절가와 목표가를 모두 지나면 손절로 봤어요 (보수적). 체결은 그 가격에 된다고 가정했어요.",
    "후보 2개 × 주변값 조합을 시험했으므로 우연히 좋아 보일 가능성이 남아 있어요. 1단계 모의 기록(3개월·30건)으로 다시 확인해야 해요.",
]


# ---------- 후보 B vs 그냥 보유, 시장 국면 필터 비교 (2026-11-30 사용자 요청) ----------
REGIME_N = 200
REGIME_VARIANTS = [
    {"key": "B", "label": "필터 없음", "mode": None},
    {"key": "B-up", "label": f"코스피 {REGIME_N}일선 위에서만 진입", "mode": "up"},
    {"key": "B-down", "label": f"코스피 {REGIME_N}일선 아래에서만 진입", "mode": "down"},
]


def index_buy_hold(index_bars: list[dict], span: tuple[str, str], costs: dict) -> dict:
    dates = [b["date"] for b in index_bars]
    i0, i1 = bisect_left(dates, span[0]), bisect_left(dates, span[1])
    if i1 - i0 < 2:
        return {}
    m = bt.metrics(bt.buy_and_hold(index_bars, i0, i1, **costs))
    return {"total_return_pct": m.get("total_return_pct"), "mdd_pct": m.get("mdd_pct")}


def compare_regimes(series: list[dict], index_bars: list[dict], costs: dict, end: str | None = None) -> dict:
    """후보 B를 국면 필터 3가지로 같은 walk-forward·OOS 방식으로 검증하고, 같은 기간 그냥 보유·지수 보유와 비교한다.
    OOS는 비교에만 쓰고 고르는 데는 WF 합산만 쓴다 (validate·decide 와 같은 원칙)."""
    base = next(s for s in STRATEGIES if s["key"] == "B")
    end = end or max(s["bars"][-1]["date"] for s in series if s["bars"])
    rows = []
    for v in REGIME_VARIANTS:
        allow = regime_allow(index_bars, REGIME_N, v["mode"]) if v["mode"] else None
        r = validate({**base, "key": v["key"], "label": v["label"]}, series, costs, end=end, allow=allow)
        parts = [f["result"] for f in r["folds"]]
        r["summary"] = {
            "wf_total_pct": r["wf_total_pct"], "wf_trades": r["wf_trades"],
            "oos_pct": r["oos"]["result"]["avg_return_pct"], "oos_trades": r["oos"]["result"]["trades"],
            "wf_buy_hold_pct": _compound([p.get("avg_buy_hold_pct") for p in parts]),
            "oos_buy_hold_pct": r["oos"]["result"].get("avg_buy_hold_pct"),
            "in_market_pct": _avg([p.get("avg_in_market_pct") for p in parts + [r["oos"]["result"]]]),
            "mdd_pct": _avg([p.get("avg_mdd_pct") for p in parts + [r["oos"]["result"]]]),
            "buy_hold_mdd_pct": _avg([p.get("avg_buy_hold_mdd_pct") for p in parts + [r["oos"]["result"]]]),
            "sharpe": _avg([p.get("avg_sharpe") for p in parts + [r["oos"]["result"]]]),
        }
        rows.append(r)
    spans = [f["test"] for f in rows[0]["folds"]] + [rows[0]["oos"]["test"]]
    idx = [index_buy_hold(index_bars, sp, costs) for sp in spans]
    index = {"per_span": [{"span": sp, **x} for sp, x in zip(spans, idx)],
             "wf_total_pct": _compound([x.get("total_return_pct") for x in idx[:-1]]),
             "oos_pct": idx[-1].get("total_return_pct")}
    ok = sorted([r for r in rows if r["passed"]], key=lambda r: -r["wf_total_pct"])
    best = ok[0] if ok else None
    if best is None:
        title = "세 가지 모두 0단계 게이트를 통과하지 못했어요 — 기본값은 '매매 안 함'"
    elif best["key"] == "B":
        title = "필터를 넣어도 나아지지 않았어요 — 지금 B(필터 없음)를 유지"
    else:
        title = f"{best['label']} 필터가 walk-forward 합산이 가장 높아요 (OOS는 확인용)"
    return {"variants": rows, "index": index, "selected": best["key"] if best else None, "title": title}


def _compound(xs):
    xs = [x for x in xs if x is not None]
    if not xs:
        return None
    t = 1.0
    for x in xs:
        t *= 1 + x / 100
    return (t - 1) * 100


def regime_markdown(report: dict) -> str:
    meta, cmp_ = report["meta"], report["compare"]
    L = [f"# 후보 B vs 그냥 보유 · 시장 국면 필터 비교 ({meta['created_at']})", "", f"**결론: {cmp_['title']}**", "",
         "## 요약 (walk-forward 5회 합산 · OOS 2년)", "",
         "| 변형 | 게이트 | WF 합산 | WF 거래 | OOS | OOS 거래 | 종목 그냥 보유 WF / OOS | 시장 노출 | 평균 MDD (보유 MDD) | 평균 Sharpe |",
         "|---|---|---|---|---|---|---|---|---|---|"]
    for r in cmp_["variants"]:
        s = r["summary"]
        L.append(f"| {r['key']} {r['label']} | {'통과' if r['passed'] else '미달'} | {_f(s['wf_total_pct'])} | {s['wf_trades']} | "
                 f"{_f(s['oos_pct'])} | {s['oos_trades']} | {_f(s['wf_buy_hold_pct'])} / {_f(s['oos_buy_hold_pct'])} | "
                 f"{_f(s['in_market_pct'], '{:.0f}%')} | {_f(s['mdd_pct'])} ({_f(s['buy_hold_mdd_pct'])}) | "
                 f"{_f(s['sharpe'], '{:.2f}')} |")
    ix = cmp_["index"]
    L += ["", f"같은 기간 코스피 보유: WF 합산 {_f(ix['wf_total_pct'])}, OOS {_f(ix['oos_pct'])} (지수, 비용 반영).", "",
          "## 구간별", "", "| 구간 | 기간 | " + " | ".join(r["key"] for r in cmp_["variants"]) + " | 종목 보유 | 코스피 |",
          "|---|---|" + "---|" * (len(cmp_["variants"]) + 2)]
    v0 = cmp_["variants"][0]
    for i, f in enumerate(v0["folds"] + [v0["oos"]]):
        name = "OOS" if i == len(v0["folds"]) else f"WF {i + 1}"
        cells = []
        for r in cmp_["variants"]:
            x = (r["folds"] + [r["oos"]])[i]["result"]
            cells.append(f"{_f(x['avg_return_pct'])} ({x['trades']}건)")
        L.append(f"| {name} | {f['test'][0]}~{f['test'][1]} | " + " | ".join(cells)
                 + f" | {_f(f['result']['avg_buy_hold_pct'])} | {_f(ix['per_span'][i].get('total_return_pct'))} |")
    L += ["", "## 읽는 법", "",
          "- 시장 노출: 기간 중 주식을 들고 있던 날 비율 (종목 평균). 노출이 낮으면 수익이 보유보다 작아도 위험(MDD)이 작을 수 있어요.",
          f"- 국면 필터: 신호가 난 날 코스피 종가가 {REGIME_N}일 이동평균 위/아래인지로 거르고, 다음 날 시가에 진입해요 (룩어헤드 없음).",
          "- 고르는 기준은 게이트 통과 + WF 합산이고, OOS는 확인용이에요. 변형 3개를 시험했으니 우연히 좋아 보일 가능성이 있어요.",
          "- 지금 자동매매에 등록된 묶음은 바뀌지 않아요. 필터 변형을 쓰려면 등록 기능을 따로 추가해야 해요.", "",
          "## 데이터와 비용", "",
          f"- 종목: {meta['universe']} ({meta['stocks']}개, 실패 {meta['failed']}) · 지수: {meta['index_source']}",
          f"- 기간: {meta['data_start']} ~ {meta['data_end']} · 시세 출처: {meta['source']}",
          f"- 비용: 수수료 {meta['costs']['fee_pct']}%, 매도세 {meta['costs']['sell_tax_pct']}%, 슬리피지 {meta['costs']['slip_pct']}% ({meta['costs_source']})",
          "", "## 한계", *[f"- {n}" for n in NOTES], "",
          "과거 성과이며 미래를 보장하지 않음. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있음."]
    return "\n".join(L) + "\n"
