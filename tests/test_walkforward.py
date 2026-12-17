"""스윙 전략 walk-forward·OOS 검증 테스트: 구간 나누기, 미래 데이터 안 씀, 게이트 판정, 리포트."""
from domains.stock import walkforward as wf
from tests.test_backtest import rand_bars

COSTS = {"fee_pct": 0.1, "sell_tax_pct": 0.2, "slip_pct": 0.1}


def series(n=4200, k=3):
    return [{"ticker": f"T{i}", "name": f"종목{i}", "currency": "KRW", "bars": rand_bars(n, seed=10 + i)}
            for i in range(k)]


def test_windows_split_by_date():
    w = wf.windows("2026-11-27")
    assert w["oos"]["test"] == ("2024-11-27", "2026-11-28")
    assert [f["test"] for f in w["folds"]][0] == ("2019-11-27", "2020-11-27")
    assert w["folds"][-1]["test"][1] == "2024-11-27"            # WF 마지막 시험 끝 = OOS 시작 (겹침 없음)
    assert all(f["train"][1] == f["test"][0] for f in w["folds"])  # 학습 바로 다음이 시험
    assert w["data_start_needed"] == "2016-11-27"


def test_grid_keeps_min_rr():
    for s in wf.STRATEGIES:
        g = wf.grid(s)
        assert g and all(t / st >= wf.MIN_RR for st, t in g)
        assert (s["stop_pct"], s["target_pct"]) in g            # 기본값은 항상 후보
        assert s["target_pct"] / s["stop_pct"] >= wf.MIN_RR


def test_validate_structure_and_counts():
    r = wf.validate(wf.STRATEGIES[0], series(), COSTS)
    assert len(r["folds"]) == wf.FOLDS and r["oos"]["test"][0] > r["folds"][-1]["test"][0]
    assert r["combos_tested"] == len(wf.grid(wf.STRATEGIES[0])) * (wf.FOLDS + 1)
    assert len(r["checks"]) == 6 and r["passed"] == all(c["ok"] for c in r["checks"])
    assert r["wf_trades"] == sum(f["result"]["trades"] for f in r["folds"])
    assert "60일 이동평균" in r["rule_text"] and "20일 이동평균" in r["rule_text"]


def test_future_data_does_not_change_earlier_folds():
    """회차 k의 고른 값과 시험 결과는 그 시험 구간 끝 이후 데이터와 무관해야 한다 (룩어헤드 금지)."""
    base = series()
    a = wf.validate(wf.STRATEGIES[1], base, COSTS)
    cut = a["folds"][1]["test"][1]
    changed = [{**s, "bars": [b if b["date"] < cut else {**b, "close": b["close"] * 2, "high": b["high"] * 2}
                              for b in s["bars"]]} for s in base]
    b = wf.validate(wf.STRATEGIES[1], changed, COSTS, end=base[0]["bars"][-1]["date"])
    for i in (0, 1):
        assert a["folds"][i]["chosen"] == b["folds"][i]["chosen"]
        assert a["folds"][i]["result"]["avg_return_pct"] == b["folds"][i]["result"]["avg_return_pct"]


def _fold(ret, trades=10):
    return {"result": {"avg_return_pct": ret, "trades": trades}}


def test_gate_checks_and_decide():
    oos = {"avg_return_pct": 2.0, "trades": 40, "positive_stocks": 6, "stocks": 20, "traded_stocks": 10}
    folds = [_fold(1), _fold(1), _fold(1), _fold(-1), _fold(-1)]
    ok = wf.gate_checks(folds, 1.0, 50, oos)
    assert all(c["ok"] for c in ok)
    assert not wf.gate_checks(folds[:2] + [_fold(-1)] * 3, 1.0, 50, oos)[1]["ok"]       # 플러스 2회
    assert not wf.gate_checks(folds, 1.0, 29, oos)[3]["ok"]                               # 거래 부족
    assert not wf.gate_checks(folds, 1.0, 50, {**oos, "positive_stocks": 4})[5]["ok"]     # 종목 비율
    none = wf.decide([{"passed": False, "wf_total_pct": 9}])
    assert none["selected"] is None and "매매 안 함" in none["title"]
    pick = wf.decide([
        {"key": "A", "label": "a", "passed": True, "wf_total_pct": 3, "base": {"max_days": 30},
         "oos": {"chosen": {"stop_pct": 6, "target_pct": 12}}},
        {"key": "B", "label": "b", "passed": True, "wf_total_pct": 5, "base": {"max_days": 15},
         "oos": {"chosen": {"stop_pct": 5, "target_pct": 9}}}])
    assert pick["selected"] == "B" and pick["params"] == {"stop_pct": 5, "target_pct": 9, "max_days": 15}


def test_markdown_report():
    s = series(k=2)
    results = [wf.validate(x, s, COSTS) for x in wf.STRATEGIES]
    meta = {"created_at": "2026-11-30T14:00+09:00", "universe": "테스트", "stocks": 2, "failed": 0,
            "source": "합성", "data_start": s[0]["bars"][0]["date"], "data_end": s[0]["bars"][-1]["date"],
            "costs": COSTS, "costs_source": "테스트"}
    md = wf.markdown({"meta": meta, "results": results, "decision": wf.decide(results), "notes": wf.NOTES})
    assert "후보 A" in md and "후보 B" in md and "| OOS |" in md
    assert "과거 성과이며 미래를 보장하지 않음" in md and "최종 판단과 책임은 사용자에게 있음" in md


def test_choose_needs_enough_train_trades():
    """학습 거래가 적으면 주변값을 고르지 않고 기본값을 쓴다."""
    short = [{"ticker": "T", "name": "t", "currency": "KRW", "bars": rand_bars(600, seed=5)}]
    st = wf.STRATEGIES[0]
    p = wf.prepare(st, short)
    pick = wf.choose(p, st, (short[0]["bars"][0]["date"], short[0]["bars"][-1]["date"]), COSTS)
    assert (pick["stop_pct"], pick["target_pct"]) == (st["stop_pct"], st["target_pct"]) and pick["score"] is None


def test_regime_allow_up_down_and_warmup():
    bars = [{"date": f"d{i:03d}", "close": float(c)} for i, c in enumerate([10, 10, 10, 13, 7])]
    up, down = wf.regime_allow(bars, n=3, mode="up"), wf.regime_allow(bars, n=3, mode="down")
    assert not up("d000") and not up("d001")          # 이동평균 계산 전엔 받지 않음
    assert up("d003") and not down("d003")            # 13 > (10+10+13)/3
    assert down("d004") and not up("d004")            # 7 < (10+13+7)/3
    assert not up("없는날")


def test_filter_only_removes_signals():
    s = series(k=2)
    base = wf.prepare(wf.STRATEGIES[1], s)
    none = wf.prepare(wf.STRATEGIES[1], s, allow=lambda d: False)
    assert any(any(p["signals"]) for p in base) and not any(any(p["signals"]) for p in none)
    half = wf.prepare(wf.STRATEGIES[1], s, allow=lambda d: d < "2020-01-01")
    for a, b in zip(base, half):
        assert all((not y) or x for x, y in zip(a["signals"], b["signals"]))


def test_compare_regimes_and_markdown():
    s = series(k=2)
    index = [{"date": b["date"], "open": b["close"], "high": b["close"], "low": b["close"], "close": b["close"]}
             for b in s[0]["bars"]]
    cmp_ = wf.compare_regimes(s, index, COSTS)
    assert [r["key"] for r in cmp_["variants"]] == ["B", "B-up", "B-down"]
    up, down, base = cmp_["variants"][1], cmp_["variants"][2], cmp_["variants"][0]
    assert up["summary"]["wf_trades"] + down["summary"]["wf_trades"] <= base["summary"]["wf_trades"] + 5
    assert cmp_["index"]["wf_total_pct"] is not None and cmp_["title"]
    for r in cmp_["variants"]:
        assert 0 <= (r["summary"]["in_market_pct"] or 0) <= 100
    md = wf.regime_markdown({"meta": {"created_at": "2026-11-30T20:00", "universe": "테스트", "stocks": 2, "failed": 0,
                                      "index_source": "가짜", "data_start": "a", "data_end": "b", "source": "가짜",
                                      "costs": COSTS, "costs_source": "테스트"}, "compare": cmp_})
    assert "코스피 200일선 위" in md and "시장 노출" in md and "미래를 보장하지 않음" in md
