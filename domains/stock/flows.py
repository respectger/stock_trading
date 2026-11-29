"""수급: 국내 종목의 외국인·기관·개인 순매수 (보강 5번).

출처: 네이버 증권 모바일 종목 투자자별 매매동향 (m.stock.naver.com, 일별, 장 마감 후 확정).
- 단위는 주(수량). 받은 값만 쓰고, 없거나 형식이 다르면 '확인 불가' (추정하지 않음).
- 미국 종목은 같은 공개 출처가 없어 '해당 없음'.
수급은 근거 중 하나일 뿐이며 단독으로 매매 신호를 만들지 않는다.
"""
from __future__ import annotations

SOURCE = "네이버 증권 투자자별 매매동향 (m.stock.naver.com, 일별)"
KEYS = {
    "date": ("bizdate", "localTradedAt", "date"),
    "foreign": ("foreignerPureBuyQuant", "foreignPureBuyQuant", "frgnPureBuyQuant"),
    "institution": ("organPureBuyQuant", "institutionPureBuyQuant", "orgnPureBuyQuant"),
    "individual": ("individualPureBuyQuant", "personalPureBuyQuant"),
    "foreign_ratio": ("foreignerHoldRatio", "foreignHoldRatio"),
    "close": ("closePrice",),
}


def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).replace(",", "").replace("%", "").replace("+", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


def _pick(row: dict, name: str):
    for k in KEYS[name]:
        if k in row:
            return row[k]
    return None


def parse(rows: list[dict]) -> list[dict]:
    """원본 행 → [{date, foreign, institution, individual, foreign_ratio}] (날짜 오름차순). 외국인·기관 둘 다 없는 행은 버림."""
    out = []
    for r in rows or []:
        if not isinstance(r, dict):
            continue
        d = str(_pick(r, "date") or "")[:10].replace(".", "-")
        if len(d) == 8 and d.isdigit():
            d = f"{d[:4]}-{d[4:6]}-{d[6:]}"
        f, i = _num(_pick(r, "foreign")), _num(_pick(r, "institution"))
        if not d or (f is None and i is None):
            continue
        out.append({"date": d, "foreign": f, "institution": i, "individual": _num(_pick(r, "individual")),
                    "foreign_ratio": _num(_pick(r, "foreign_ratio")), "close": _num(_pick(r, "close"))})
    out.sort(key=lambda x: x["date"])
    return out


def _streak(vals: list[float | None]) -> int:
    """최근부터 같은 방향(순매수 +, 순매도 -)으로 이어진 날 수. 부호 포함."""
    n, sign = 0, 0
    for v in reversed(vals):
        if v is None or v == 0:
            break
        s = 1 if v > 0 else -1
        if sign and s != sign:
            break
        sign, n = s, n + 1
    return n * sign


def summarize(days: list[dict], n: int = 20) -> dict | None:
    if not days:
        return None
    last = days[-n:]
    def total(k):
        vals = [d[k] for d in last if d[k] is not None]
        return sum(vals) if vals else None
    f20, i20 = total("foreign"), total("institution")
    return {
        "days": len(last), "from": last[0]["date"], "to": last[-1]["date"],
        "foreign_sum": f20, "institution_sum": i20, "individual_sum": total("individual"),
        "foreign_streak": _streak([d["foreign"] for d in days]),
        "institution_streak": _streak([d["institution"] for d in days]),
        "foreign_ratio": last[-1]["foreign_ratio"],
        "both_buying": bool(f20 and i20 and f20 > 0 and i20 > 0),
        "recent": last[-5:],
    }


def describe(s: dict | None) -> str:
    if not s:
        return "수급 확인 불가"
    def q(v):
        return "확인 불가" if v is None else f"{v:+,.0f}주"
    def st(v):
        return f"{abs(v)}일 연속 {'순매수' if v > 0 else '순매도'}" if v else "방향 없음"
    return (f"{s['days']}일 누적 외국인 {q(s['foreign_sum'])} ({st(s['foreign_streak'])}), "
            f"기관 {q(s['institution_sum'])} ({st(s['institution_streak'])})")
