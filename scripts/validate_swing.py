"""스윙 전략 0단계 게이트 검증 (네트워크 필요, PC에서 실행).

KRX 시가총액 상위 종목의 약 10년 일봉을 받아 domains/stock/walkforward 로 후보 A·B를 검증하고
reports/strategy/swing_날짜.md, .json 에 저장한다. 키·계좌·주문은 쓰지 않는다.
사용: python scripts/validate_swing.py [--top 100]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.store import Store  # noqa: E402
from domains.stock import walkforward as wf  # noqa: E402
from domains.stock.market import KST  # noqa: E402
from domains.stock.prices import SOURCES, PublicProvider  # noqa: E402

# 앱 설정에 비용이 0으로 남아 있으면 쓰는 보수적 가정값 [확인 필요: 실제 계좌 수수료·현재 세율]
ASSUMED = {"fee_pct": 0.1, "sell_tax_pct": 0.2, "slip_pct": 0.1}
WARMUP_DAYS = 250   # 120일선이 첫 학습 구간 시작부터 준비되도록 더 받는다


def costs() -> tuple[dict, str]:
    saved = Store(ROOT / "data" / "app").read("app_settings", {}) or {}
    fee, tax = float(saved.get("fee_pct_kr") or 0), float(saved.get("tax_pct_kr_sell") or 0)
    if fee > 0 and tax > 0:
        return {"fee_pct": fee, "sell_tax_pct": tax, "slip_pct": ASSUMED["slip_pct"]}, "앱 설정값 (슬리피지는 가정값)"
    return dict(ASSUMED), "앱 설정에 비용이 없어 보수적 가정값 사용 [확인 필요]"


def load_series(top: int) -> tuple[list[dict], list[dict], dict, PublicProvider, int]:
    """시가총액 상위 top 종목의 일봉 (검증 기간 + 준비 기간). → (받은 것, 실패, 종목 목록, provider, 일수)"""
    provider = PublicProvider(Store(ROOT / "data" / "cache"))
    uni = provider.universe("KR")
    rows = [r for r in uni["rows"] if r.get("marcap") and "관리" not in (r.get("dept") or "")]
    rows = sorted(rows, key=lambda r: -r["marcap"])[:top]
    today = datetime.now(KST).date()
    need = date.fromisoformat(wf.windows(today.isoformat())["data_start_needed"])
    days = (today - need).days + WARMUP_DAYS
    print(f"{len(rows)}개 종목, {days}일치 일봉을 받아요...")

    def fetch(r):
        for attempt in range(3):
            try:
                return {"ticker": r["ticker"], "name": r["name"], "currency": "KRW",
                        "bars": provider.bars(r["ticker"], "KR", days=days)}
            except Exception as e:  # noqa: BLE001
                err = str(e)[:120]
                time.sleep(1 + attempt)
        return {"ticker": r["ticker"], "name": r["name"], "error": err}

    with ThreadPoolExecutor(4) as ex:
        got = list(ex.map(fetch, rows))
    return [g for g in got if g.get("bars")], [g for g in got if not g.get("bars")], uni, provider, days


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--top", type=int, default=100)
    args = ap.parse_args()
    today = datetime.now(KST).date()
    series, failed, uni, _, _ = load_series(args.top)
    if not series:
        print("[실패] 시세를 하나도 받지 못했어요.")
        return 1
    c, c_src = costs()
    results = []
    for s in wf.STRATEGIES:
        print(f"후보 {s['key']} 검증 중...")
        results.append(wf.validate(s, series, c))
    starts = sorted(x["bars"][0]["date"] for x in series)
    ends = sorted(x["bars"][-1]["date"] for x in series)
    report = {
        "meta": {"created_at": datetime.now(KST).isoformat(timespec="minutes"),
                 "universe": f"KRX 시가총액 상위 {args.top} (관리종목 제외, {uni.get('date')} 목록)",
                 "stocks": len(series), "failed": len(failed), "failed_list": failed[:20],
                 "source": SOURCES["KR"], "data_start": starts[0], "data_end": ends[-1],
                 "costs": c, "costs_source": c_src},
        "results": results, "decision": wf.decide(results), "gate": wf.GATE,
        "notes": wf.NOTES + [f"상장 기간이 짧은 종목은 앞 구간에서 빠져요 (첫 봉이 {starts[len(starts) // 2]} 이후인 종목이 절반)."],
    }
    out = ROOT / "reports" / "strategy"
    out.mkdir(parents=True, exist_ok=True)
    stem = f"swing_{today.strftime('%Y%m%d')}"
    for r in report["results"]:          # json 크기를 줄이려고 종목별 상세는 OOS만 남긴다
        for f in r["folds"]:
            f["result"].pop("per_stock", None)
    (out / f"{stem}.json").write_text(json.dumps(report, ensure_ascii=False, indent=1), encoding="utf-8")
    (out / f"{stem}.md").write_text(wf.markdown(report), encoding="utf-8")
    print(f"\n결론: {report['decision']['title']}")
    for r in results:
        print(f"  후보 {r['key']}: WF 합산 {r['wf_total_pct']:+.2f}% ({r['wf_trades']}건), "
              f"OOS {r['oos']['result']['avg_return_pct'] or 0:+.2f}% ({r['oos']['result']['trades']}건), "
              f"{'통과' if r['passed'] else '미통과'}")
    print(f"리포트: reports/strategy/{stem}.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())
