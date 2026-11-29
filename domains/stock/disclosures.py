"""공시·실적 일정 (보강 3번). 국내 DART OpenAPI, 미국 SEC EDGAR (1차 출처, CLAUDE.md 6절).

- 공시 제목/양식을 규칙으로 분류한다: 실적, 위험(증자·전환사채·거래정지 등), 이벤트(자사주·공급계약 등), 기타.
- 최근 위험 공시는 신호 카드에 경고로 붙이고, 심각한 것(거래정지·관리종목·감사의견·회생·횡령/배임·상장폐지)은
  '매매 안 함'으로 막는다. 실적 발표가 가까우면 갭 위험을 경고한다.
- 키(DART_API_KEY)·연락처(SEC_CONTACT_EMAIL)는 .env 에서만 읽고 출력·기록하지 않는다. 없으면 '확인 불가'.
- 분류는 제목 글자 규칙이라 놓치거나 잘못 붙을 수 있다. 원문 링크를 같이 보여 준다.
"""
from __future__ import annotations

from datetime import date, timedelta

SOURCE = {"KR": "DART 전자공시 (OpenAPI)", "US": "SEC EDGAR (submissions)"}

# (분류, 심각도) — 심각도: block(매매 안 함) / warn(경고) / info
_KR_RULES: list[tuple[tuple[str, ...], str, str]] = [
    (("거래정지", "매매거래정지", "관리종목", "상장폐지", "상장적격성", "감사의견", "회생절차", "파산",
      "횡령", "배임", "불성실공시"), "위험", "block"),
    (("유상증자", "전환사채", "신주인수권부사채", "교환사채", "감자", "최대주주변경", "소송", "자기주식처분",
      "주식등의대량보유상황보고서"), "위험", "warn"),
    (("영업(잠정)실적", "매출액또는손익구조", "결산실적", "연결재무제표기준영업", "분기보고서", "반기보고서",
      "사업보고서"), "실적", "info"),
    (("자기주식취득", "단일판매", "공급계약", "무상증자", "현금ㆍ현물배당", "현금·현물배당", "주식소각", "합병",
      "분할"), "이벤트", "info"),
]
_US_BLOCK = ("25-NSE",)                                   # 상장폐지 통지
_US_WARN = ("S-1", "S-3", "424B", "F-1", "F-3", "S-1/A", "S-3/A", "NT 10-K", "NT 10-Q")
_US_EARN = ("10-Q", "10-K", "20-F", "6-K")


def classify_kr(title: str) -> tuple[str, str]:
    t = (title or "").replace(" ", "")
    for words, kind, level in _KR_RULES:
        if any(w.replace(" ", "") in t for w in words):
            return kind, level
    return "기타", "info"


def classify_us(form: str, items: str = "") -> tuple[str, str]:
    f = (form or "").upper().strip()
    its = str(items or "")
    if f in _US_BLOCK:
        return "위험", "block"
    if f == "8-K":
        if "3.01" in its or "4.02" in its:                # 상장 기준 미달 통지, 이전 재무제표 신뢰 불가
            return "위험", "block"
        if "2.02" in its:                                 # 실적 발표
            return "실적", "info"
        if "1.03" in its:                                 # 파산·회생
            return "위험", "block"
        if "3.02" in its:                                 # 미등록 주식 발행
            return "위험", "warn"
        return "이벤트", "info"
    if any(f.startswith(x) for x in _US_WARN):
        return "위험", "warn"
    if f in _US_EARN:
        return "실적", "info"
    return "기타", "info"


def normalize_kr(rows: list[dict]) -> list[dict]:
    """DART list.json 행 → 공통 모양."""
    out = []
    for r in rows or []:
        title = str(r.get("report_nm") or "").strip()
        d = str(r.get("rcept_dt") or "")
        if not title or len(d) != 8:
            continue
        kind, level = classify_kr(title)
        no = str(r.get("rcept_no") or "")
        out.append({"date": f"{d[:4]}-{d[4:6]}-{d[6:]}", "title": title, "kind": kind, "level": level,
                    "filer": r.get("flr_nm"), "correction": "정정" in title or "[기재정정]" in title,
                    "url": f"https://dart.fss.or.kr/dsaf001/main.do?rcpNo={no}" if no else None})
    return sorted(out, key=lambda x: x["date"], reverse=True)


def normalize_us(sub: dict, cik: str | int) -> list[dict]:
    """SEC submissions JSON(filings.recent, 열 방향 배열) → 공통 모양."""
    rec = ((sub or {}).get("filings") or {}).get("recent") or {}
    forms, dates = rec.get("form") or [], rec.get("filingDate") or []
    accs, docs, items = rec.get("accessionNumber") or [], rec.get("primaryDocument") or [], rec.get("items") or []
    out = []
    for i, f in enumerate(forms):
        d = dates[i] if i < len(dates) else None
        if not d:
            continue
        it = items[i] if i < len(items) else ""
        kind, level = classify_us(f, it)
        acc = accs[i] if i < len(accs) else ""
        doc = docs[i] if i < len(docs) else ""
        url = (f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{acc.replace('-', '')}/{doc}"
               if acc and doc else None)
        title = f + (f" (항목 {it})" if it else "")
        out.append({"date": d, "title": title, "form": f, "items": it, "kind": kind, "level": level,
                    "filer": sub.get("name"), "correction": f.endswith("/A"), "url": url})
    return sorted(out, key=lambda x: x["date"], reverse=True)


def assess(items: list[dict], today: date, *, earnings_date: str | None = None, style: str = "swing",
           risk_days: int = 14) -> dict:
    """카드에 붙일 판단: 최근 risk_days 안의 위험 공시와 가까운 실적 발표."""
    since = (today - timedelta(days=risk_days)).isoformat()
    recent = [x for x in items if x["date"] >= since]
    block = [f"{x['date']} {x['title']}" for x in recent if x["level"] == "block"]
    warn = [f"{x['date']} {x['title']}" for x in recent if x["level"] == "warn"]
    notes: list[str] = []
    days_to = None
    if earnings_date:
        try:
            days_to = (date.fromisoformat(earnings_date[:10]) - today).days
        except ValueError:
            days_to = None
    hold = 40 if style == "swing" else 5
    if days_to is not None and 0 <= days_to <= hold:
        notes.append(f"실적 발표 예정 {earnings_date[:10]} (D-{days_to}): 보유 기간 안이라 갭 위험이 있어요")
    return {"block": block[:3], "warn": warn[:3], "notes": notes, "earnings_date": earnings_date,
            "days_to_earnings": days_to, "recent_count": len(recent)}


def describe(a: dict) -> str:
    parts = []
    if a.get("block"):
        parts.append("심각한 공시 " + "; ".join(a["block"]))
    if a.get("warn"):
        parts.append("주의 공시 " + "; ".join(a["warn"]))
    parts.extend(a.get("notes") or [])
    return " · ".join(parts) if parts else f"최근 2주 위험 공시 없음 (공시 {a.get('recent_count', 0)}건)"
