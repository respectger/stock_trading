"""게이트 통과 전략 찾기 (자동매매 1단계 준비).

관심종목 × 기본 전략 묶음(PRESETS)을 같은 규칙으로 백테스트하고,
12절 0단계 게이트(검증·확인 구간 모두 플러스)와 백테스트 결론(거래 30건, 주변값 안정성, 낙폭)을 함께 본다.

과최적화 경계 (CLAUDE.md 7절)
- 전략 묶음은 미리 정한 소수(8개)만 쓰고, 종목마다 파라미터를 따로 맞추지 않는다.
- 많이 시험할수록 우연히 좋아 보이는 조합이 생기므로, 시험한 조합 수를 항상 함께 보여 주고
  여러 종목에서 함께 통하는 전략(폭)을 우선한다.
결과는 과거 성과이며 미래를 보장하지 않는다. 추천이 아니라 후보 목록이다.
"""
from __future__ import annotations

PRESETS: list[dict] = [
    {"key": "trend20", "label": "추세: 20일선 상향 돌파", "style": "스윙",
     "type": "ma_cross_up", "value": None, "n": 20, "stop_pct": 5, "target_pct": 10, "max_days": 20},
    {"key": "trend60", "label": "추세: 60일선 상향 돌파", "style": "스윙",
     "type": "ma_cross_up", "value": None, "n": 60, "stop_pct": 7, "target_pct": 15, "max_days": 40},
    {"key": "rsi30", "label": "평균회귀: RSI 30 이하", "style": "스윙",
     "type": "rsi_below", "value": 30, "n": None, "stop_pct": 5, "target_pct": 9, "max_days": 10},
    {"key": "rsi35", "label": "평균회귀: RSI 35 이하 (짧게)", "style": "단기",
     "type": "rsi_below", "value": 35, "n": None, "stop_pct": 4, "target_pct": 7, "max_days": 7},
    {"key": "vol2", "label": "거래량 2배 급증", "style": "단기",
     "type": "volume_spike", "value": 2.0, "n": 20, "stop_pct": 5, "target_pct": 10, "max_days": 10},
    {"key": "vol3", "label": "거래량 3배 급증 (짧게)", "style": "단기",
     "type": "volume_spike", "value": 3.0, "n": 20, "stop_pct": 4, "target_pct": 8, "max_days": 5},
    {"key": "up3", "label": "모멘텀: 하루 +3% 이상", "style": "단기",
     "type": "change_above", "value": 3.0, "n": None, "stop_pct": 4, "target_pct": 8, "max_days": 5},
    {"key": "down4", "label": "급락 반등: 하루 -4% 이하", "style": "단기",
     "type": "change_below", "value": -4.0, "n": None, "stop_pct": 5, "target_pct": 9, "max_days": 7},
]


def classify(metrics: dict, verdict: dict, grid: list[dict]) -> dict:
    """한 종목·한 전략 결과 → 등급. pass = 게이트 통과, strong = 백테스트 결론까지 'ok'."""
    ins, oos, full = metrics.get("in_sample") or {}, metrics.get("out_sample") or {}, metrics.get("full") or {}
    gate = bool(ins.get("trades") and oos.get("trades")
                and (ins.get("total_return_pct") or 0) > 0 and (oos.get("total_return_pct") or 0) > 0)
    stable = sum(1 for g in grid if (g.get("total_return_pct") or 0) > 0)
    level = "strong" if gate and verdict.get("level") == "ok" else "pass" if gate else "fail"
    return {"level": level, "gate": gate, "grid_positive": stable,
            "in_sample_pct": ins.get("total_return_pct"), "out_sample_pct": oos.get("total_return_pct"),
            "full_pct": full.get("total_return_pct"), "trades": full.get("trades") or 0,
            "mdd_pct": full.get("mdd_pct"), "win_rate_pct": full.get("win_rate_pct"),
            "buy_hold_pct": (metrics.get("buy_hold") or {}).get("total_return_pct"),
            "reasons": verdict.get("reasons", []) if level != "strong" else []}


def summarize(rows: list[dict]) -> dict:
    """rows: [{"ticker","market","name","preset": key, "result": classify() | None, "error": str|None}]"""
    done = [r for r in rows if r.get("result")]
    by_preset = []
    for p in PRESETS:
        mine = [r for r in done if r["preset"] == p["key"]]
        passed = [r for r in mine if r["result"]["gate"]]
        by_preset.append({"key": p["key"], "label": p["label"], "tested": len(mine), "passed": len(passed),
                          "breadth_pct": (len(passed) / len(mine) * 100) if mine else None})
    breadth = {b["key"]: b["breadth_pct"] or 0 for b in by_preset}
    order = {"strong": 0, "pass": 1, "fail": 2}
    cands = sorted([r for r in done if r["result"]["gate"]],
                   key=lambda r: (order[r["result"]["level"]], -breadth[r["preset"]],
                                  -r["result"]["grid_positive"], -(r["result"]["out_sample_pct"] or 0)))
    return {
        "tested": len(done), "errors": [r for r in rows if r.get("error")][:20],
        "strong": sum(1 for r in done if r["result"]["level"] == "strong"),
        "passed": len(cands), "by_preset": by_preset, "candidates": cands[:30],
        "notes": [
            f"{len(done)}개 조합을 시험했어요. 많이 시험할수록 우연히 좋아 보이는 조합이 생기니, "
            "'강함'과 여러 종목에서 같이 통한 전략(통과 비율)을 우선 보세요.",
            "강함 = 게이트 통과 + 거래 30건 이상 + 손절·목표 주변값 9개 중 6개 이상 플러스 + 낙폭이 그냥 보유보다 작음.",
            "과거 성과이며 미래를 보장하지 않아요. 추천이 아니라 후보 목록이에요.",
        ],
    }
