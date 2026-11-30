"""주간 성과 리포트 (모의 vs 백테스트) 테스트."""
from datetime import date

from domains.stock import autoreport as ar


def pos(sid, ret, exit_at, status="closed", days=5):
    return {"strategy_id": sid, "status": status, "ticker": "A", "name": "가", "entry_date": "2026-11-20",
            "opened_at": "2026-11-20T09:10:00+09:00", "exit_at": exit_at if status == "closed" else None,
            "exit_reason": "목표" if ret > 0 else "손절", "return_pct": ret, "pnl_krw": ret * 1000, "days": days}


CHECK = {"folds": [{"result": {"trades": 40, "win_rate_pct": 50.0, "avg_trade_pct": 1.0, "avg_days": 6.0,
                               "start": "2018-01-01", "end": "2019-01-01"}},
                   {"result": {"trades": 0}}],
         "oos": {"result": {"trades": 60, "win_rate_pct": 60.0, "avg_trade_pct": 2.0, "avg_days": 8.0,
                            "start": "2019-01-01", "end": "2021-01-01"}}}


def test_expect_basket_weights_by_trades():
    e = ar.expect_basket(CHECK, "swing_x.json")
    assert e["trades"] == 100 and abs(e["win_rate_pct"] - 56.0) < 1e-9 and abs(e["avg_trade_pct"] - 1.6) < 1e-9
    assert abs(e["trades_per_year"] - 100 / (1096 / 365.25)) < 1e-6 and "제한 없이" in e["note"]
    assert ar.expect_basket(None) is None and ar.expect_basket({"folds": [], "oos": {"result": {"trades": 0}}}) is None


def test_expect_single_from_backtest_report():
    rep = {"id": "bt1", "metrics": {"full": {"trades": 4, "win_rate_pct": 50.0, "avg_days": 3.0,
                                             "start": "2021-01-01", "end": "2025-01-01"}},
           "trades": [{"return_pct": 4.0}, {"return_pct": -2.0}, {"return_pct": 3.0}, {"return_pct": -1.0}]}
    e = ar.expect_single(rep)
    assert e["avg_trade_pct"] == 1.0 and abs(e["trades_per_year"] - 1.0) < 0.01
    assert ar.expect_single(None) is None


def test_judge_wait_ok_gap():
    exp = {"avg_trade_pct": 1.6, "win_rate_pct": 56.0}
    small = ar._actual([pos("s", -5, "2026-11-27T10:00:00+09:00")] * 3)
    assert ar.judge(small, exp)["level"] == "wait"
    ok = ar._actual([pos("s", 2, "x"), pos("s", -1, "x")] * 5)
    assert ar.judge(ok, exp)["level"] == "ok"
    bad = ar._actual([pos("s", -3, "x")] * 8 + [pos("s", 2, "x")] * 2)
    v = ar.judge(bad, exp)
    assert v["level"] == "gap" and "거래당 평균" in v["text"] and "승률" in v["text"]
    assert ar.judge(ok, None)["level"] == "unknown"


def test_weekly_splits_week_and_cumulative_and_markdown():
    ps = [pos("s1", 3, "2026-11-27T10:00:00+09:00"), pos("s1", -2, "2026-11-20T10:00:00+09:00"),
          pos("s1", 0, None, status="open"), pos("s2", 1, "2026-11-26T10:00:00+09:00")]
    strategies = [{"id": "s1", "name": "후보 B 묶음", "kind": "basket", "enabled": True},
                  {"id": "s2", "name": "삼성전자", "enabled": True}]
    rep = ar.weekly(ps, strategies, {"s1": ar.expect_basket(CHECK), "s2": None}, "2026-W48", date(2026, 11, 30))
    s1 = rep["rows"][0]
    assert rep["from"] == "2026-11-23" and rep["total_week"]["trades"] == 2
    assert s1["week"]["trades"] == 1 and s1["cumulative"]["trades"] == 2 and s1["open"] == 1
    assert s1["pace"]["days"] == 11 and s1["verdict"]["level"] == "wait"
    assert rep["rows"][1]["verdict"]["level"] == "unknown"
    md = ar.markdown(rep, "2026-11-30T09:00")
    assert "후보 B 묶음" in md and "백테스트 기대" in md and "미래를 보장하지 않음" in md and "확인 불가" in md
