"""재무·밸류 (보강 4번). 국내 DART 단일회사 주요계정, 미국 yfinance 종목 정보(보조 출처).

- 국내: 최근 사업보고서(연간)와 최근 분기 보고서의 매출·영업이익·순이익·자본·부채 (연결 우선, 없으면 별도).
  시가총액은 KRX 상장 목록(마지막 거래일)으로 PER·PBR을 계산한다.
- 미국: yfinance 종목 정보의 PER·PBR·성장률·이익률 (SEC 원자료가 아니라 보조 출처로 표기).
- 판단은 규칙이다: 적자, 부채비율 200% 초과, 매출 10% 넘게 감소면 신호 카드에 경고. 매매를 막지는 않는다.
"""
from __future__ import annotations

SOURCE = {"KR": "DART 단일회사 주요계정 (OpenAPI) + KRX 시가총액", "US": "yfinance 종목 정보 (보조 출처)"}
REPORTS = {"11011": "사업보고서", "11014": "3분기보고서", "11012": "반기보고서", "11013": "1분기보고서"}

_ACCOUNTS = {"매출액": "revenue", "수익(매출액)": "revenue", "영업수익": "revenue", "영업이익": "op_income",
             "영업이익(손실)": "op_income", "당기순이익": "net_income", "당기순이익(손실)": "net_income",
             "자본총계": "equity", "부채총계": "liabilities", "자산총계": "assets"}


def _num(v) -> float | None:
    if v is None:
        return None
    s = str(v).replace(",", "").strip()
    if s in ("", "-"):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def parse_dart(rows: list[dict]) -> dict:
    """fnlttSinglAcnt 행 → {이번 기간, 전년 같은 기간}. 연결(CFS) 우선."""
    rows = rows or []
    fs = "CFS" if any(r.get("fs_div") == "CFS" for r in rows) else "OFS"
    cur, prev = {}, {}
    for r in rows:
        if r.get("fs_div") != fs:
            continue
        key = _ACCOUNTS.get(str(r.get("account_nm") or "").replace(" ", ""))
        if not key or key in cur:
            continue
        cur[key] = _num(r.get("thstrm_amount"))
        prev[key] = _num(r.get("frmtrm_amount"))
    return {"fs": "연결" if fs == "CFS" else "별도", "cur": cur, "prev": prev}


def _yoy(a, b):
    if a is None or b is None or b == 0:
        return None
    return (a / abs(b) - 1) * 100 if b > 0 else None   # 전년이 적자면 증가율을 만들지 않음


def summarize_kr(annual: dict | None, quarter: dict | None, marcap: float | None) -> dict:
    a = (annual or {}).get("cur") or {}
    q, qp = (quarter or {}).get("cur") or {}, (quarter or {}).get("prev") or {}
    ap = (annual or {}).get("prev") or {}
    ni, eq, li = a.get("net_income"), a.get("equity"), a.get("liabilities")
    return {
        "per": (marcap / ni) if marcap and ni and ni > 0 else None,
        "pbr": (marcap / eq) if marcap and eq and eq > 0 else None,
        "roe": (ni / eq * 100) if ni is not None and eq and eq > 0 else None,
        "debt_ratio": (li / eq * 100) if li is not None and eq and eq > 0 else None,
        "op_margin": (a["op_income"] / a["revenue"] * 100) if a.get("op_income") is not None and a.get("revenue") else None,
        "revenue_yoy": _yoy(a.get("revenue"), ap.get("revenue")),
        "op_yoy": _yoy(a.get("op_income"), ap.get("op_income")),
        "q_revenue_yoy": _yoy(q.get("revenue"), qp.get("revenue")),
        "q_op_yoy": _yoy(q.get("op_income"), qp.get("op_income")),
        "net_income": ni, "q_op_income": q.get("op_income"), "marcap": marcap,
        "loss": ni is not None and ni < 0, "q_loss": q.get("op_income") is not None and q["op_income"] < 0,
    }


def summarize_us(info: dict) -> dict:
    def pct(k):
        v = info.get(k)
        return v * 100 if isinstance(v, (int, float)) else None

    def num(k):
        v = info.get(k)
        return float(v) if isinstance(v, (int, float)) else None
    ni = num("netIncomeToCommon")
    de = num("debtToEquity")   # yfinance는 % 단위 (예: 150 = 150%)
    return {"per": num("trailingPE"), "forward_per": num("forwardPE"), "pbr": num("priceToBook"),
            "roe": pct("returnOnEquity"), "debt_ratio": None, "debt_to_equity": de,
            "op_margin": pct("operatingMargins"), "revenue_yoy": None, "op_yoy": None,
            "q_revenue_yoy": pct("revenueGrowth"), "q_op_yoy": pct("earningsGrowth"),
            "net_income": ni, "marcap": num("marketCap"), "loss": ni is not None and ni < 0, "q_loss": False}


def assess(s: dict) -> dict:
    warn, good = [], []
    if s.get("loss"):
        warn.append("최근 연간 순손실 (적자)")
    if s.get("q_loss"):
        warn.append("최근 분기 영업손실")
    if s.get("debt_ratio") is not None and s["debt_ratio"] > 200:
        warn.append(f"부채비율 {s['debt_ratio']:.0f}% (200% 초과)")
    if s.get("debt_to_equity") is not None and s["debt_to_equity"] > 200:
        warn.append(f"부채/자본 {s['debt_to_equity']:.0f}% (200% 초과)")
    for k, label in (("q_revenue_yoy", "최근 분기 매출"), ("revenue_yoy", "연간 매출")):
        if s.get(k) is not None and s[k] < -10:
            warn.append(f"{label} 전년 대비 {s[k]:+.1f}%")
            break
    if s.get("q_op_yoy") is not None and s["q_op_yoy"] > 20:
        good.append(f"최근 분기 영업이익 전년 대비 {s['q_op_yoy']:+.0f}% (실적 모멘텀)")
    return {"warn": warn, "good": good}


def describe(s: dict, a: dict) -> str:
    parts = []
    if s.get("per") is not None:
        parts.append(f"PER {s['per']:.1f}")
    if s.get("pbr") is not None:
        parts.append(f"PBR {s['pbr']:.2f}")
    if s.get("roe") is not None:
        parts.append(f"ROE {s['roe']:.1f}%")
    if s.get("q_op_yoy") is not None:
        parts.append(f"분기 영업이익 {s['q_op_yoy']:+.0f}%")
    head = " · ".join(parts) or "핵심 수치 확인 불가"
    if a.get("warn"):
        head += " · 주의: " + ", ".join(a["warn"])
    return head
