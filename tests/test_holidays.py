"""휴장일·조기 마감: 장 상태, 브리핑 자동 작성 건너뛰기."""
from datetime import date, datetime

from domains.stock import brief
from domains.stock import holidays as hd
from domains.stock.market import KST, NY, session_status


def test_day_info_known_days():
    assert hd.day_info("KR", date(2026, 9, 24))["open"] is False          # 추석 연휴
    assert hd.day_info("KR", date(2026, 2, 17))["open"] is False          # 설 연휴
    assert hd.day_info("KR", date(2026, 12, 31))["open"] is False         # 연말 휴장
    assert hd.day_info("KR", date(2026, 11, 30))["open"] is True
    assert hd.day_info("US", date(2026, 11, 26))["open"] is False         # 추수감사절
    us = hd.day_info("US", date(2026, 11, 27), NY)                        # 다음 날 반일장
    assert us["open"] and us["early"] and f"{us['close']:%H:%M}" == "13:00"
    assert hd.label(us) == "조기 마감 13:00"
    assert hd.day_info("KR", date(2040, 1, 2))["open"] is None            # 달력 범위 밖 = 확인 불가
    assert hd.label(hd.day_info("KR", date(2040, 1, 2))) == "휴장 여부 확인 불가"


def test_session_status_holiday_and_early_close():
    s = session_status("KR", datetime(2026, 9, 24, 10, 0, tzinfo=KST))
    assert s["state"] == "closed" and s["label"] == "휴장일" and s["next_open"] == "2026-09-28"
    assert s["holidays_checked"] is True
    s = session_status("US", datetime(2026, 11, 27, 12, 0, tzinfo=NY))
    assert s["state"] == "open" and "조기 마감 13:00" in s["label"]
    s = session_status("US", datetime(2026, 11, 27, 13, 30, tzinfo=NY))
    assert s["state"] == "closed" and s["label"].startswith("장 마감")
    s = session_status("KR", datetime(2026, 11, 30, 10, 0, tzinfo=KST))
    assert s["state"] == "open" and s["label"] == "장중" and s["day"] == "개장일"
    assert session_status("KR", datetime(2040, 1, 2, 10, 0, tzinfo=KST))["holidays_checked"] is False


def test_brief_skips_holidays():
    assert brief.due("KR", datetime(2026, 9, 24, 8, 40, tzinfo=KST)) is None
    assert brief.due("KR", datetime(2026, 11, 30, 8, 40, tzinfo=KST)) == "2026-11-30"
    assert brief.due("US", datetime(2026, 11, 26, 8, 40, tzinfo=NY)) is None
    assert brief.due("US", datetime(2026, 11, 27, 8, 40, tzinfo=NY)) == "2026-11-27"
