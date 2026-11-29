"""실제 공개 데이터 연결 확인 (네트워크 필요).

국내 1종목, 미국 1종목, 환율, 종목명을 실제로 받아 보고 결과를 요약한다.
키나 계좌는 쓰지 않는다. 사용: python scripts/smoke_live.py
"""
from __future__ import annotations

import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.store import Store  # noqa: E402
from domains.stock.prices import FX_KEY, PublicProvider, quote_from_bars  # noqa: E402

CHECKS = [("005930", "KR"), ("AAPL", "US"), FX_KEY]


def main() -> int:
    provider = PublicProvider(Store(Path(tempfile.mkdtemp())))
    failed = 0
    for ticker, market in CHECKS:
        try:
            bars = provider.bars(ticker, market)
            q = quote_from_bars(bars)
            if not q:
                raise ValueError("빈 데이터")
            pct = f" (전일 대비 {q['change_pct']:+.2f}%)" if q["change_pct"] is not None else ""
            print(f"[OK]   {market}:{ticker} 봉 {len(bars)}개, 마지막 {q['bar_date']} 종가 {q['price']:,.2f}{pct}")
        except Exception as exc:
            failed += 1
            print(f"[FAIL] {market}:{ticker} {type(exc).__name__}: {str(exc)[:200]}")
    for ticker, market in [("005930", "KR"), ("AAPL", "US")]:
        try:
            print(f"[OK]   이름 {market}:{ticker} → {provider.name(ticker, market)}")
        except Exception as exc:
            failed += 1
            print(f"[FAIL] 이름 {market}:{ticker} {type(exc).__name__}: {str(exc)[:200]}")
    print("결과:", "모두 성공" if not failed else f"{failed}건 실패")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
