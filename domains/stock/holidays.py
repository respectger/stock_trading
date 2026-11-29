"""거래소 휴장일·조기 마감 확인 (국내 KRX, 미국 NYSE).

출처: exchange_calendars 패키지의 XKRX·XNYS 달력 규칙 (설·추석 등 음력 공휴일, 연말 휴장, 미국 반일장 포함).
인터넷 없이 계산하므로 빠르지만, 갑자기 정해진 임시 휴장(선거일 지정 등)은 패키지가 갱신돼야 반영된다.
달력 범위를 벗어나거나 패키지를 못 쓰면 '확인 불가'(None)로 돌려주고 추정하지 않는다.
"""
from __future__ import annotations

from datetime import date, datetime, time
from functools import lru_cache

SOURCE = "exchange_calendars (KRX·NYSE 달력)"
CAL_NAMES = {"KR": "XKRX", "US": "XNYS"}


@lru_cache(maxsize=4)
def _calendar(market: str):
    import exchange_calendars as xc
    return xc.get_calendar(CAL_NAMES[market])


def day_info(market: str, d: date, tz=None) -> dict:
    """{"open": True/False/None, "close": time|None(현지), "early": bool, "source"}.

    open=None 이면 확인 불가 (패키지 없음, 달력 범위 밖).
    """
    out = {"open": None, "close": None, "early": False, "source": SOURCE}
    try:
        cal = _calendar(market)
        if not (cal.first_session.date() <= d <= cal.last_session.date()):
            return out
        iso = d.isoformat()
        if not cal.is_session(iso):
            out["open"] = False
            return out
        out["open"] = True
        if tz is not None:
            close = cal.session_close(iso).to_pydatetime().astimezone(tz).time()
            out["close"] = close
            reg = REGULAR_CLOSE.get(market)
            out["early"] = bool(reg and close < reg)
        return out
    except Exception:
        return out


REGULAR_CLOSE = {"KR": time(15, 30), "US": time(16, 0)}


def label(info: dict) -> str:
    if info["open"] is None:
        return "휴장 여부 확인 불가"
    if not info["open"]:
        return "휴장일"
    if info["early"] and info["close"]:
        return f"조기 마감 {info['close']:%H:%M}"
    return "개장일"


def next_open_day(market: str, d: date) -> date | None:
    """d 다음(포함 안 함) 첫 개장일. 모르면 None."""
    try:
        cal = _calendar(market)
        nxt = cal.date_to_session(d.isoformat(), direction="next")
        if nxt.date() == d:
            nxt = cal.next_session(nxt)
        return nxt.date()
    except Exception:
        return None

