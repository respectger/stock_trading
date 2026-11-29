"""지표 계산. 받은 봉 데이터만 쓰고, 길이가 모자라면 None 을 돌려준다(추정하지 않음)."""
from __future__ import annotations


def sma(values: list[float], n: int) -> float | None:
    if n <= 0 or len(values) < n:
        return None
    return sum(values[-n:]) / n


def rsi(closes: list[float], n: int = 14) -> float | None:
    """Wilder 방식 RSI. 최소 n+1개 종가가 필요하다."""
    if len(closes) < n + 1:
        return None
    gains, losses = [], []
    for a, b in zip(closes[:-1], closes[1:]):
        d = b - a
        gains.append(max(d, 0.0))
        losses.append(max(-d, 0.0))
    avg_g = sum(gains[:n]) / n
    avg_l = sum(losses[:n]) / n
    for g, l in zip(gains[n:], losses[n:]):
        avg_g = (avg_g * (n - 1) + g) / n
        avg_l = (avg_l * (n - 1) + l) / n
    if avg_l == 0:
        return 100.0 if avg_g > 0 else 50.0
    rs = avg_g / avg_l
    return 100 - 100 / (1 + rs)


def atr(bars: list[dict], n: int = 14) -> float | None:
    """Wilder 방식 ATR(평균 실제 변동폭). 고가·저가가 없는 봉이 있으면 None. 최소 n+1개 봉 필요."""
    if len(bars) < n + 1:
        return None
    trs = []
    for prev, b in zip(bars[:-1], bars[1:]):
        h, l, pc = b.get("high"), b.get("low"), prev.get("close")
        if h is None or l is None or pc is None:
            return None
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    a = sum(trs[:n]) / n
    for tr in trs[n:]:
        a = (a * (n - 1) + tr) / n
    return a


def sma_series(values: list[float], n: int) -> list[float | None]:
    """각 시점의 N일 이동평균 (앞쪽 모자란 구간은 None). 차트 표시용."""
    out: list[float | None] = []
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        out.append(s / n if i >= n - 1 else None)
    return out
