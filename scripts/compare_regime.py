"""후보 B vs 그냥 보유 · 시장 국면 필터 비교 (네트워크 필요, PC에서 실행).

validate_swing.py 와 같은 종목·기간·비용으로 후보 B를 세 가지(필터 없음, 코스피 200일선 위, 아래)로 검증하고
같은 기간 종목 그냥 보유·코스피 보유와 비교해 reports/strategy/regime_날짜.md, .json 에 저장한다.
키·계좌·주문은 쓰지 않는다. 자동매매에 등록된 전략은 바꾸지 않는다.
사용: python scripts/compare_regime.py [--top 100]
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

from domains.stock import walkforward as wf  # noqa: E402
from domains.stock.market import KST  # noqa: E402
from domains.stock.prices import INDEXES, SOURCES  # noqa: E402
from validate_swing import costs, load_series  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100)
    args = ap.parse_args()
    series, failed, uni, provider, days = load_series(args.top)
    if not series:
        print("[실패] 시세를 하나도 받지 못했어요.")
        return 1
    try:
        index_bars = provider.bars("KS11", "IDX", days=days)
    except Exception as e:  # noqa: BLE001
        print(f"[실패] 코스피 지수를 받지 못했어요: {str(e)[:120]}")
        return 1
    c, c_src = costs()
    print("후보 B를 국면 필터 3가지로 검증 중...")
    cmp_ = wf.compare_regimes(series, index_bars, c)
    starts = sorted(x["bars"][0]["date"] for x in series)
    ends = sorted(x["bars"][-1]["date"] for x in series)
    report = {"meta": {"created_at": datetime.now(KST).isoformat(timespec="minutes"),
                       "universe": f"KRX 시가총액 상위 {args.top} (관리종목 제외, {uni.get('date')} 목록)",
                       "stocks": len(series), "failed": len(failed), "source": SOURCES["KR"],
                       "index_source": f"코스피(KS11) {INDEXES['KS11'][3]}",
                       "data_start": starts[0], "data_end": ends[-1], "costs": c, "costs_source": c_src},
              "compare": cmp_}
    out = ROOT / "reports" / "strategy"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"regime_{datetime.now(KST).strftime('%Y%m%d')}"
    for r in cmp_["variants"]:
        for f in r["folds"] + [r["oos"]]:
            f["result"].pop("per_stock", None)
    (out / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"{stem}.md").write_text(wf.regime_markdown(report), encoding="utf-8")
    print(f"\n결론: {cmp_['title']}")
    for r in cmp_["variants"]:
        s = r["summary"]
        print(f"  {r['key']:7s} WF {s['wf_total_pct']:+.2f}% ({s['wf_trades']}건) · OOS {s['oos_pct'] or 0:+.2f}% · "
              f"보유 WF {s['wf_buy_hold_pct'] or 0:+.2f}% · 노출 {s['in_market_pct'] or 0:.0f}% · "
              f"{'통과' if r['passed'] else '미달'}")
    print(f"  코스피 보유 WF {cmp_['index']['wf_total_pct'] or 0:+.2f}% · OOS {cmp_['index']['oos_pct'] or 0:+.2f}%")
    print(f"리포트: reports/strategy/{stem}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
