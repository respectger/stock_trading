"""시장 구분, 종목코드 확인, 장 상태(정규장 여부)."""
from __future__ import annotations

import re
from datetime import datetime, time
from zoneinfo import ZoneInfo

KST = ZoneInfo("Asia/Seoul")
NY = ZoneInfo("America/New_York")

# 국내: 6자리 (2024년부터 영문이 섞인 코드도 있음, 예: 0001A0)
KR_CODE = re.compile(r"^\d{4}[0-9A-Z]{2}$")
# 미국: 영문으로 시작, 최대 10자. 점(.)은 yfinance 형식인 하이픈(-)으로 바꾼다 (BRK.B → BRK-B)
US_CODE = re.compile(r"^[A-Z][A-Z0-9\-]{0,9}$")

MARKETS = {
    "KR": {"label": "국내", "currency": "KRW", "tz": KST, "open": time(9, 0), "close": time(15, 30)},
    "US": {"label": "미국", "currency": "USD", "tz": NY, "open": time(9, 30), "close": time(16, 0)},
}


def normalize(ticker: str, market: str | None = None) -> tuple[str, str]:
    """입력한 종목코드를 정리하고 시장을 정한다. 잘못된 코드면 ValueError."""
    t = (ticker or "").strip().upper().replace(".", "-")
    m = (market or "").strip().upper()
    if m in ("", "AUTO"):
        m = "KR" if KR_CODE.match(t) else "US"
    if m not in MARKETS:
        raise ValueError("시장은 국내(KR) 또는 미국(US)만 됩니다.")
    pattern = KR_CODE if m == "KR" else US_CODE
    if not pattern.match(t):
        example = "6자리 코드 (예: 005930)" if m == "KR" else "영문 티커 (예: AAPL)"
        raise ValueError(f"종목코드 형식이 맞지 않아요. {MARKETS[m]['label']} 종목은 {example}로 입력하세요.")
    return t, m


def session_status(market: str, now: datetime | None = None) -> dict:
    """정규장 시간 + 거래소 휴장일·조기 마감 기준 장 상태 (holidays.py, 확인 못 하면 그렇게 표시)."""
    from domains.stock import holidays as hd
    info = MARKETS[market]
    local = (now or datetime.now(KST)).astimezone(info["tz"])
    day = hd.day_info(market, local.date(), info["tz"])
    is_weekday = local.weekday() < 5
    close = day["close"] or info["close"]
    t = local.time()
    nxt = None
    if not is_weekday:
        state, label = "closed", "주말 휴장"
    elif day["open"] is False:
        state, label = "closed", "휴장일"
        n = hd.next_open_day(market, local.date())
        nxt = n.isoformat() if n else None
    elif t < info["open"]:
        state, label = "pre", "장 시작 전"
    elif t < close:
        state, label = "open", "장중"
    else:
        state, label = "closed", "장 마감"
    if day["open"] and day["early"] and day["close"]:
        label += f" (조기 마감 {day['close']:%H:%M})"
    return {"market": market, "state": state, "label": label, "holidays_checked": day["open"] is not None,
            "day": hd.label(day), "next_open": nxt, "calendar_source": hd.SOURCE}
