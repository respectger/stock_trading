"""사용자가 정한 조건 판정 (2단계).

조건은 사용자가 직접 정한 규칙이고, 맞았다는 표시일 뿐 매수·매도 추천이 아니다.
데이터가 모자라면 '데이터 부족'으로 두고 충족으로 보지 않는다.
"""
from __future__ import annotations

from domains.stock.indicators import rsi, sma

# type: (화면 이름, 값 설명, N 사용 여부, N 기본값, N 범위)
TYPES: dict[str, dict] = {
    "price_above":  {"label": "현재가 이상", "value": "기준 가격", "n": None},
    "price_below":  {"label": "현재가 이하", "value": "기준 가격", "n": None},
    "change_above": {"label": "당일 등락률 이상", "value": "등락률 %", "n": None},
    "change_below": {"label": "당일 등락률 이하", "value": "등락률 % (하락은 음수)", "n": None},
    "ma_cross_up":   {"label": "이동평균 상향 돌파", "value": None, "n": (20, 2, 120)},
    "ma_cross_down": {"label": "이동평균 하향 이탈", "value": None, "n": (20, 2, 120)},
    "ma_above":      {"label": "종가가 이동평균 위 (추세 필터)", "value": None, "n": (60, 2, 250)},
    "volume_spike": {"label": "거래량 급증 (N일 평균의 몇 배)", "value": "배수", "n": (20, 5, 60)},
    "rsi_below":    {"label": "RSI(14) 이하", "value": "RSI 값", "n": None},
    "rsi_above":    {"label": "RSI(14) 이상", "value": "RSI 값", "n": None},
}


def validate(rule_type: str, value: float | None, n: int | None) -> tuple[float | None, int | None]:
    """조건 입력값 확인. 잘못되면 ValueError (화면에 그대로 보여줄 문구)."""
    spec = TYPES.get(rule_type)
    if not spec:
        raise ValueError("알 수 없는 조건 종류예요.")
    if spec["value"]:
        if value is None:
            raise ValueError(f"{spec['value']}을(를) 입력하세요.")
        if rule_type.startswith("price") and value <= 0:
            raise ValueError("기준 가격은 0보다 커야 해요.")
        if rule_type.startswith("rsi") and not 0 < value < 100:
            raise ValueError("RSI 값은 0과 100 사이로 입력하세요.")
        if rule_type == "volume_spike" and not 1 < value <= 50:
            raise ValueError("배수는 1보다 크고 50 이하로 입력하세요.")
        if rule_type.startswith("change") and not -30 <= value <= 30:
            raise ValueError("등락률은 -30~30% 사이로 입력하세요.")
    else:
        value = None
    if spec["n"]:
        default, lo, hi = spec["n"]
        n = default if n is None else int(n)
        if not lo <= n <= hi:
            raise ValueError(f"기간(N)은 {lo}~{hi}일 사이로 입력하세요.")
    else:
        n = None
    return value, n


MAX_GROUP = 4


def validate_group(conds: list[dict]) -> list[dict]:
    """여러 조건 묶음 (모두 맞아야 충족). 2~4개."""
    if not isinstance(conds, list) or not 2 <= len(conds) <= MAX_GROUP:
        raise ValueError(f"조건 묶음은 2~{MAX_GROUP}개로 만들어요.")
    out = []
    for c in conds:
        t = (c or {}).get("type")
        if t == "all":
            raise ValueError("묶음 안에 묶음은 넣을 수 없어요.")
        v, n = validate(t, c.get("value"), c.get("n"))
        out.append({"type": t, "value": v, "n": n})
    return out


def fmt_price(v: float, currency: str) -> str:
    return f"{v:,.0f}원" if currency == "KRW" else f"${v:,.2f}"


def describe(rule: dict, currency: str) -> str:
    """조건을 사람이 읽는 문장으로."""
    if rule.get("conds"):
        return " 그리고 ".join(describe(c, currency) for c in rule["conds"])
    t, v, n = rule["type"], rule.get("value"), rule.get("n")
    return {
        "price_above": lambda: f"현재가 ≥ {fmt_price(v, currency)}",
        "price_below": lambda: f"현재가 ≤ {fmt_price(v, currency)}",
        "change_above": lambda: f"당일 등락률 ≥ {v:+.2f}%",
        "change_below": lambda: f"당일 등락률 ≤ {v:+.2f}%",
        "ma_cross_up": lambda: f"종가가 {n}일 이동평균을 아래에서 위로 돌파",
        "ma_cross_down": lambda: f"종가가 {n}일 이동평균을 위에서 아래로 이탈",
        "ma_above": lambda: f"종가 > {n}일 이동평균",
        "volume_spike": lambda: f"거래량 ≥ 직전 {n}일 평균의 {v:g}배",
        "rsi_below": lambda: f"RSI(14) ≤ {v:g}",
        "rsi_above": lambda: f"RSI(14) ≥ {v:g}",
    }[t]()


def evaluate(rule: dict, bars: list[dict], currency: str) -> dict:
    """마지막 봉(장중이면 오늘 진행 중인 봉) 기준으로 판정한다.

    돌려주는 값: {"status": "met"|"not_met"|"no_data", "detail": 문장, "bar_date": 날짜}
    묶음(conds)은 모두 충족일 때만 충족. 하나라도 데이터 부족이면 데이터 부족.
    """
    if rule.get("conds"):
        subs = [evaluate(c, bars, currency) for c in rule["conds"]]
        bar_date = subs[0].get("bar_date")
        marks = {"met": "✓", "not_met": "✗", "no_data": "?"}
        detail = " · ".join(f"{marks[r['status']]} {r['detail']}" for r in subs)
        if any(r["status"] == "no_data" for r in subs):
            status = "no_data"
        else:
            status = "met" if all(r["status"] == "met" for r in subs) else "not_met"
        return {"status": status, "detail": detail, "bar_date": bar_date,
                "met_count": sum(r["status"] == "met" for r in subs), "total": len(subs)}
    t, v, n = rule["type"], rule.get("value"), rule.get("n")
    if not bars:
        return {"status": "no_data", "detail": "가격 데이터가 없어요.", "bar_date": None}
    closes = [b["close"] for b in bars]
    last = bars[-1]
    price = last["close"]
    out = {"bar_date": last["date"]}

    def result(met: bool, detail: str) -> dict:
        return {**out, "status": "met" if met else "not_met", "detail": detail}

    def no_data(detail: str) -> dict:
        return {**out, "status": "no_data", "detail": detail}

    if t in ("price_above", "price_below"):
        met = price >= v if t == "price_above" else price <= v
        return result(met, f"현재가 {fmt_price(price, currency)} (기준 {fmt_price(v, currency)})")

    if t in ("change_above", "change_below"):
        if len(closes) < 2 or not closes[-2]:
            return no_data("전일 종가가 없어 등락률을 계산할 수 없어요.")
        pct = (price - closes[-2]) / closes[-2] * 100
        met = pct >= v if t == "change_above" else pct <= v
        return result(met, f"등락률 {pct:+.2f}% (기준 {v:+.2f}%)")

    if t in ("ma_cross_up", "ma_cross_down"):
        ma_now, ma_prev = sma(closes, n), sma(closes[:-1], n)
        if ma_now is None or ma_prev is None:
            return no_data(f"{n}일 이동평균을 계산할 데이터가 부족해요 ({len(closes)}일치).")
        prev = closes[-2]
        if t == "ma_cross_up":
            met = prev <= ma_prev and price > ma_now
        else:
            met = prev >= ma_prev and price < ma_now
        return result(met, f"종가 {fmt_price(price, currency)} / {n}일 평균 {fmt_price(ma_now, currency)} "
                           f"(전일 {fmt_price(prev, currency)} / {fmt_price(ma_prev, currency)})")

    if t == "ma_above":
        ma = sma(closes, n)
        if ma is None:
            return no_data(f"{n}일 이동평균을 계산할 데이터가 부족해요 ({len(closes)}일치).")
        return result(price > ma, f"종가 {fmt_price(price, currency)} / {n}일 평균 {fmt_price(ma, currency)}")

    if t == "volume_spike":
        vols = [b["volume"] for b in bars]
        past = vols[-n - 1:-1]
        if len(past) < n or any(x is None for x in past) or vols[-1] is None:
            return no_data(f"거래량 {n}일치가 부족해요.")
        avg = sum(past) / n
        if avg <= 0:
            return no_data("평균 거래량이 0이라 비교할 수 없어요.")
        ratio = vols[-1] / avg
        return result(ratio >= v, f"거래량 {vols[-1]:,.0f} = 평균의 {ratio:.2f}배 (기준 {v:g}배)")

    if t in ("rsi_below", "rsi_above"):
        r = rsi(closes, 14)
        if r is None:
            return no_data("RSI를 계산할 데이터가 부족해요 (15일 이상 필요).")
        met = r <= v if t == "rsi_below" else r >= v
        return result(met, f"RSI(14) {r:.1f} (기준 {v:g})")

    return no_data("알 수 없는 조건이에요.")
