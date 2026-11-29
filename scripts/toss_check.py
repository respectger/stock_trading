"""토스 Open API 조회 연결 점검 (사용자 PC에서 실행, 허용 IP 등록 필요).

키가 맞는지, 이 PC의 IP가 허용됐는지, 조회가 되는지만 확인한다. 주문 기능은 없다.
계좌번호·키·금액은 출력하지 않고 개수와 성공 여부만 보여준다.
사용: .venv\\Scripts\\python scripts\\toss_check.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from domains.stock.toss_client import TossError, TossReadClient  # noqa: E402
from domains.stock.toss_live import TossLive, _list, _pick, field_names  # noqa: E402


def step(name, fn):
    try:
        msg = fn()
        print(f"[OK]   {name}: {msg}")
        return True
    except (TossError, ValueError) as exc:
        print(f"[FAIL] {name}: {exc}")
    except Exception as exc:  # 네트워크 등
        print(f"[FAIL] {name}: {type(exc).__name__}: {str(exc)[:200]}")
    return False


def main() -> int:
    try:
        c = TossReadClient.from_env()
    except ValueError as exc:
        print(f"[FAIL] 키 설정: {exc}")
        return 1
    ok = step("토큰 발급 (키·허용 IP)", lambda: (c._ensure_token(), "성공")[1])
    if not ok:
        print("→ 403이면 토스증권 WTS > 설정 > Open API 에서 이 PC의 공인 IP를 허용 목록에 넣으세요.")
        return 1
    results = [
        step("현재가 005930, AAPL", lambda: ", ".join(
            f"{p.get('symbol')} {p.get('lastPrice')} {p.get('currency')}" for p in c.prices(["005930", "AAPL"]))),
        step("환율 USD/KRW", lambda: f"{c.exchange_rate().get('rate')} (참고 환율)"),
        step("계좌 목록", lambda: f"{_count(c.accounts())}개 (번호는 표시하지 않음)"),
        step("계좌 응답 필드 이름 (값은 표시 안 함)", lambda: ", ".join(field_names(c.accounts())) or "없음"),
        step("보유 응답 필드 이름 (값은 표시 안 함)", lambda: _holding_fields(c)),
        step("앱 형식으로 읽기", lambda: _app_view()),
    ]
    print("결과:", "모두 성공" if all(results) else "일부 실패 (위 메시지를 알려주세요)")
    return 0 if all(results) else 1


def _holding_fields(c) -> str:
    accs = _list(c.accounts())
    seq = next((_pick(a, "accountSeq", "seq", "accountId", "id") for a in accs if isinstance(a, dict)), None)
    if seq is None:
        return "계좌가 없거나 accountSeq 를 못 찾았어요"
    return ", ".join(field_names(c.holdings(str(seq)))) or "보유 없음"


def _app_view() -> str:
    """앱이 실제로 읽는 방식으로 읽어, 빠진 값(확인 불가)이 몇 개인지만 보여 준다."""
    live = TossLive(TossReadClient.from_env)
    h = live.holdings(force=True)
    if not h.get("ok"):
        raise ValueError(h.get("error"))
    miss = {k: sum(1 for r in h["items"] if r.get(k) is None)
            for k in ("symbol", "name", "quantity", "avg_price", "price", "value", "pnl")}
    gaps = ", ".join(f"{k} {n}개" for k, n in miss.items() if n) or "없음"
    return f"계좌 {len(h['accounts'])}개, 보유 {len(h['items'])}종목, 못 읽은 값: {gaps}"


def _count(v) -> int:
    if isinstance(v, list):
        return len(v)
    if isinstance(v, dict):
        for k in ("accounts", "items", "list"):
            if isinstance(v.get(k), list):
                return len(v[k])
    return 1 if v else 0


if __name__ == "__main__":
    sys.exit(main())
