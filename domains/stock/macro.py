"""매크로 지표 (보강 7번). 키 없이 받는 FRED 공개 CSV (미국 세인트루이스 연준 경제 데이터).

지표: 미국 10년·2년 금리, 장단기 금리차, VIX, 하이일드 스프레드, 달러 지수(광의), WTI 유가.
'시장 환경'은 규칙으로 정한 가설이다 (백테스트 전). 위험 회피 환경이면 신호 카드에 경고를 붙이고
확신도를 낮춘다. 매매를 막지는 않는다 (매크로 하나로 개별 종목 신호를 폐기하지 않음).
각 값은 FRED 관측일 기준이라 하루 이상 늦을 수 있다.
"""
from __future__ import annotations

SOURCE = "FRED (세인트루이스 연준, 공개 CSV)"

# id: (이름, 단위, 표시 소수 자리)
SERIES = {
    "DGS10": ("미국 10년 국채금리", "%", 2),
    "DGS2": ("미국 2년 국채금리", "%", 2),
    "T10Y2Y": ("장단기 금리차 (10년-2년)", "%p", 2),
    "VIXCLS": ("VIX (S&P 500 변동성)", "", 1),
    "BAMLH0A0HYM2": ("미국 하이일드 스프레드", "%p", 2),
    "DTWEXBGS": ("달러 지수 (광의)", "", 1),
    "DCOILWTICO": ("WTI 유가", "$", 1),
}

# FRED가 안 될 때 쓰는 yfinance 대체 (같은 개념의 시장 가격). 하이일드 스프레드·금리차는 대체 없음
YF_FALLBACK = {"DGS10": "^TNX", "VIXCLS": "^VIX", "DCOILWTICO": "CL=F", "DTWEXBGS": "DX-Y.NYB"}

# 시장 환경 규칙 (가설, 인접 값에서도 크게 다르지 않게 둥근 숫자)
VIX_CAUTION, VIX_RISK_OFF = 25.0, 30.0
HY_RISK_OFF, HY_JUMP_20D = 5.0, 1.0


def parse_csv(text: str) -> list[tuple[str, float]]:
    """FRED fredgraph.csv → [(날짜, 값)]. 빈 값('.')은 버린다 (추정해서 채우지 않음)."""
    out = []
    for line in (text or "").strip().splitlines()[1:]:
        parts = line.strip().split(",")
        if len(parts) < 2:
            continue
        d, v = parts[0].strip(), parts[1].strip()
        try:
            out.append((d, float(v)))
        except ValueError:
            continue
    return out


def stat(obs: list[tuple[str, float]]) -> dict | None:
    """마지막 값, 20관측일 전 대비 변화."""
    if not obs:
        return None
    d, v = obs[-1]
    prev20 = obs[-21][1] if len(obs) >= 21 else None
    prev1 = obs[-2][1] if len(obs) >= 2 else None
    return {"date": d, "value": v, "chg1": (v - prev1) if prev1 is not None else None,
            "chg20": (v - prev20) if prev20 is not None else None,
            "chg20_pct": ((v / prev20 - 1) * 100) if prev20 else None}


def regime(stats: dict) -> dict:
    """규칙 기반 시장 환경: 보통 / 주의 / 위험 회피. 근거 문장 포함."""
    why, level = [], 0
    vix = (stats.get("VIXCLS") or {}).get("value")
    if vix is not None and vix >= VIX_RISK_OFF:
        level = 2
        why.append(f"VIX {vix:.1f} (≥{VIX_RISK_OFF:g})")
    elif vix is not None and vix >= VIX_CAUTION:
        level = 1
        why.append(f"VIX {vix:.1f} (≥{VIX_CAUTION:g})")
    hy = stats.get("BAMLH0A0HYM2") or {}
    if hy.get("value") is not None and hy["value"] >= HY_RISK_OFF:
        level = 2
        why.append(f"하이일드 스프레드 {hy['value']:.2f}%p (≥{HY_RISK_OFF:g})")
    elif hy.get("chg20") is not None and hy["chg20"] >= HY_JUMP_20D:
        level = max(level, 1)
        why.append(f"하이일드 스프레드 20일 +{hy['chg20']:.2f}%p 확대")
    curve = (stats.get("T10Y2Y") or {}).get("value")
    if curve is not None and curve < 0:
        why.append(f"장단기 금리 역전 {curve:+.2f}%p (경기 둔화 신호로 자주 해석, 시점은 불확실)")
    missing = [SERIES[k][0] for k in ("VIXCLS", "BAMLH0A0HYM2") if not stats.get(k)]
    label = ["보통", "주의", "위험 회피"][level]
    return {"level": level, "label": label, "why": why, "missing": missing,
            "note": "규칙 기반 가설이에요. 백테스트로 검증 전이에요."}


def card_effect(r: dict | None) -> tuple[list[str], bool]:
    """(카드 데이터 한계에 넣을 문장, 확신도 낮출지)."""
    if not r:
        return ["시장 환경(매크로) 확인 불가"], False
    if r["level"] >= 2:
        return [f"시장 환경 '위험 회피': {', '.join(r['why'])}. 변동성이 커 손절이 자주 걸릴 수 있어요"], True
    if r["level"] == 1:
        return [f"시장 환경 '주의': {', '.join(r['why'])}"], False
    return [], False


def fmt(sid: str, v: float | None) -> str:
    if v is None:
        return "확인 불가"
    _, unit, dp = SERIES[sid]
    s = f"{v:,.{dp}f}"
    return f"${s}" if unit == "$" else f"{s}{unit}"


def label(sid: str, source: str | None) -> str:
    """대체 출처면 실제로 받은 지표 이름으로 (예: 광의 달러 지수 대신 ICE 달러 지수 DXY)."""
    if source and source.startswith("yfinance"):
        return {"DTWEXBGS": "달러 지수 (ICE DXY)", "DCOILWTICO": "WTI 유가 (근월물 선물)",
                "DGS10": "미국 10년 국채금리 (CBOE ^TNX)"}.get(sid, SERIES[sid][0])
    return SERIES[sid][0]
