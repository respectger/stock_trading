"""시장 스크리닝: 관심종목 밖에서 단기·스윙 후보를 추린다 (screening 스킬, CLAUDE.md 5절).

순서
1. 종목 목록(유니버스): 국내는 KRX 전체 목록(거래대금 포함), 미국은 S&P 500 구성 종목.
2. 공통 필터: 거래대금·주가 하한, 관리종목·스팩·우선주 제외 (국내).
3. 거래대금 상위 N개만 일봉을 받아 지표 계산 (출처 부담을 줄이려고).
4. 스타일 필터
   - 스윙: 종가 > 20일선 > 60일선, 60일 수익률이 지수보다 높음(상대강도), RSI 50~75 (과열 제외)
   - 단기: 거래량이 20일 평균의 2배 이상이고 하루 +2% 이상 (거래량 동반 상승)
5. 후보마다 신호 카드(card.py: ATR 손절·목표, 비용 반영 R:R, 반증 조건)를 붙인다. 수량은 모의 계좌 기준 risk-check.

필터 기준은 가설이다. 백테스트 전에는 확신도를 '낮음'으로 두고, 전략 찾기(finder)로 검증하게 한다.
완성된 봉만 쓴다: 장중이면 오늘 봉(아직 바뀌는 중)은 빼고 계산한다 (룩어헤드 방지).
"""
from __future__ import annotations

from domains.stock.indicators import rsi, sma

MAX_PER_STYLE = 10
SCAN_DEFAULT, SCAN_MAX = 80, 200
# 공통 필터 기본값: 하루 거래대금·주가 하한 (국내 원, 미국 달러)
DEFAULTS = {"KR": {"min_amount": 5e9, "min_price": 1000.0},
            "US": {"min_amount": 5e7, "min_price": 5.0}}
INDEX_FOR = {"KR": "KS11", "US": "GSPC"}
# 스타일별 손절·목표 (finder 기본 전략과 같은 값: trend20, vol2)
EXITS = {"swing": {"stop_pct": 5, "target_pct": 10, "max_days": 20, "preset": "trend20"},
         "short": {"stop_pct": 5, "target_pct": 10, "max_days": 10, "preset": "vol2"}}
STYLE_LABEL = {"swing": "스윙", "short": "단기"}


def filter_universe(rows: list[dict], market: str, min_amount: float, min_price: float) -> tuple[list[dict], dict]:
    """공통 필터. 남은 종목(거래대금 큰 순)과 제외 사유별 개수."""
    kept, out = [], {"low_amount": 0, "low_price": 0, "warning": 0, "spac": 0, "preferred": 0, "no_data": 0}
    for r in rows:
        name, t = str(r.get("name") or ""), str(r.get("ticker") or "")
        amount, close = r.get("amount"), r.get("close")
        if market == "KR":
            if "관리" in str(r.get("dept") or "") or r.get("warning"):
                out["warning"] += 1
                continue
            if "스팩" in name or "SPAC" in name.upper():
                out["spac"] += 1
                continue
            if t and not t.endswith("0"):      # 국내 우선주는 코드 끝자리가 0이 아님 (예: 005935)
                out["preferred"] += 1
                continue
        if amount is None or close is None:
            # 장중엔 목록에 오늘 거래대금·종가가 비어 오는 경우가 있다 → 시가총액 순으로 대신 고르고
            # 주가·20일 평균 거래대금은 일봉으로 다시 확인한다 (routes.screen)
            if r.get("marcap"):
                kept.append({**r, "rank_by": "marcap"})
                continue
            out["no_data"] += 1
            continue
        if close < min_price:
            out["low_price"] += 1
            continue
        if amount < min_amount:
            out["low_amount"] += 1
            continue
        kept.append(r)
    # 거래대금이 있는 종목 먼저(큰 순), 없는 종목은 시가총액 큰 순으로 뒤에
    kept.sort(key=lambda r: (r.get("rank_by") == "marcap", -(r.get("marcap") or 0) if r.get("rank_by") else -r["amount"]))
    return kept, out


def prefilter_amount(min_amount: float, session_open: bool) -> float:
    """1차 거래대금 하한. 장중 목록은 오늘 누적 거래대금이라 기준의 5%만 본다 (20일 평균으로 다시 확인)."""
    return min_amount * 0.05 if session_open else min_amount


def completed(bars: list[dict], today: str | None) -> list[dict]:
    """장중이면 아직 바뀌는 오늘 봉을 뺀다."""
    if today and bars and bars[-1]["date"] == today:
        return bars[:-1]
    return bars


def features(bars: list[dict], index_bars: list[dict] | None = None) -> dict | None:
    """완성된 일봉으로 지표 계산. 60일선·20일 평균 거래량에 필요한 길이가 안 되면 None."""
    if len(bars) < 62:
        return None
    closes = [b["close"] for b in bars]
    vols = [b["volume"] or 0 for b in bars]
    last, prev = bars[-1], bars[-2]
    ma20, ma60 = sma(closes, 20), sma(closes, 60)
    avg_vol = sum(vols[-21:-1]) / 20
    amount20 = sum(c * v for c, v in zip(closes[-20:], vols[-20:])) / 20
    ret60 = (closes[-1] / closes[-61] - 1) * 100
    idx60 = None
    if index_bars and len(index_bars) >= 61:
        ic = [b["close"] for b in index_bars if b["date"] <= last["date"]]
        if len(ic) >= 61:
            idx60 = (ic[-1] / ic[-61] - 1) * 100
    return {
        "date": last["date"], "close": last["close"],
        "change_pct": (last["close"] / prev["close"] - 1) * 100,
        "gap_pct": ((last["open"] / prev["close"] - 1) * 100) if last.get("open") else None,
        "ma20": ma20, "ma60": ma60, "rsi": rsi(closes[-120:]),
        "vol_ratio": (vols[-1] / avg_vol) if avg_vol > 0 else None,
        "amount20": amount20, "ret60_pct": ret60, "index_ret60_pct": idx60,
        "rs_pct": (ret60 - idx60) if idx60 is not None else None,
    }


def _p(v: float) -> str:
    return f"{v:,.0f}" if v >= 1000 else f"{v:,.2f}"


def match(f: dict, style: str) -> tuple[bool, float, list[str]]:
    """(통과, 정렬 점수, 근거 문장)."""
    if style == "swing":
        ok = (f["close"] > f["ma20"] > f["ma60"] and f["rs_pct"] is not None and f["rs_pct"] > 0
              and f["rsi"] is not None and 50 <= f["rsi"] <= 75)
        why = [f"종가 {_p(f['close'])} > 20일선 {_p(f['ma20'])} > 60일선 {_p(f['ma60'])}",
               f"60일 수익률 {f['ret60_pct']:+.1f}% (지수 {f['index_ret60_pct']:+.1f}%, 상대강도 {f['rs_pct']:+.1f}%p)"
               if f["rs_pct"] is not None else "지수 비교 확인 불가",
               f"RSI(14) {f['rsi']:.0f}" if f["rsi"] is not None else "RSI 확인 불가"]
        return ok, (f["rs_pct"] or 0), why
    ok = f["vol_ratio"] is not None and f["vol_ratio"] >= 2 and f["change_pct"] >= 2
    why = [f"거래량 20일 평균의 {f['vol_ratio']:.1f}배" if f["vol_ratio"] is not None else "거래량 확인 불가",
           f"하루 {f['change_pct']:+.1f}%" + (f" (갭 {f['gap_pct']:+.1f}%)" if f["gap_pct"] is not None else "")]
    return ok, (f["vol_ratio"] or 0), why


def card(row: dict, f: dict, style: str, why: list[str], cd: dict) -> dict:
    """후보 + 신호 카드(card.build: ATR 손절·목표, 비용 반영 R:R, 반증 조건, 크기 제안)."""
    base = {"ticker": row["ticker"], "market": row["market"], "name": row.get("name") or row["ticker"],
            "style": style, "style_label": STYLE_LABEL[style], "why": why, "bar_date": f["date"],
            "amount20": f["amount20"], "features": f, "preset": EXITS[style]["preset"]}
    if not cd.get("ok"):
        return {**base, "entry": f["close"], "stop": None, "target": None, "decision": cd.get("decision", "확인 불가"),
                "falsify": None, "confidence": "낮음", "confidence_why": "카드를 만들 수 없어요.",
                "risk": {"ok": False, "qty": 0, "rr": None, "problems": cd.get("reasons", [])}}
    size = cd.get("size") or {}
    return {**base, **{k: cd[k] for k in ("entry", "entry_low", "entry_high", "stop", "target", "target_basis",
                                          "max_days", "stop_pct", "target_pct", "rr", "atr_pct", "falsify",
                                          "confidence", "confidence_why", "decision", "data_limits")},
            "risk": {"ok": cd["decision"] == "후보", "qty": size.get("qty") or 0, "rr": cd["rr"],
                     "problems": cd["reasons"][:3], "binding": size.get("binding")}}
