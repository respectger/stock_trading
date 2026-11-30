"""신호 카드 (CLAUDE.md 5절): 진입 구간·손절·목표·R:R·반증 조건·크기 제안·확신도·데이터 한계.

규칙 (가설, 백테스트로 조정)
- 변동성: ATR(14). 1R(손절폭) = 스윙 2×ATR, 단기 1.5×ATR.
- 손절 = 진입 - 1R. 목표 = 진입 + 2R. 단, 최근 60일 고점(저항)이 그 사이에 있으면 목표는 그 고점
  (고점이 1×ATR 안에 바짝 붙어 있으면 돌파 직전으로 보고 목표는 그대로, 반증 조건에 '돌파 실패'를 적는다).
- 진입 구간 = 마지막 종가 ± 0.25×ATR. 계산은 마지막 종가를 진입가로 본다.
- R:R은 매수 수수료와 매도 수수료·세금을 뺀 값. 1.5 미만이면 '매매 안 함' (3절).
- 확신도는 백테스트 전이라 최대 '중간'. 조건 2개 이상 + 60일선 위 + R:R 2 이상일 때만 '중간'.
받은 봉 데이터만 쓰고, 지표를 못 구하면 카드 대신 '확인 불가'를 돌려준다(추정하지 않음).
"""
from __future__ import annotations

from typing import Callable

from domains.stock.indicators import atr, rsi, sma

STYLES = {
    "swing": {"label": "스윙", "risk_atr": 2.0, "reward_r": 2.0, "max_days": 20, "hold": "1~8주"},
    "short": {"label": "단기", "risk_atr": 1.5, "reward_r": 2.0, "max_days": 5, "hold": "1~5거래일"},
}
MIN_RR = 1.5
RESIST_DAYS = 60


def _fmt(v: float, currency: str) -> str:
    return f"{v:,.0f}원" if currency == "KRW" else f"${v:,.2f}"


def rr_after_costs(entry: float, stop: float, target: float, buy_cost_pct: float, sell_cost_pct: float) -> float:
    """risk.size 와 같은 식: 1주당 (목표 이익 - 비용) / (손절 손실 + 비용)."""
    b, s = buy_cost_pct / 100, sell_cost_pct / 100
    loss = (entry - stop) + entry * b + stop * s
    gain = (target - entry) - entry * b - target * s
    return gain / loss if loss > 0 else 0.0


def build(bars: list[dict], currency: str, style: str = "swing", *, conditions: int = 1,
          buy_cost_pct: float = 0.0, sell_cost_pct: float = 0.0, source: str | None = None,
          stale: bool = False, intraday: bool = False, disclosure: dict | None = None,
          macro: dict | None = None, fundamentals: dict | None = None,
          size_fn: Callable[[float, float, float], dict] | None = None) -> dict:
    st = STYLES.get(style) or STYLES["swing"]
    a = atr(bars, 14)
    closes = [b["close"] for b in bars]
    if a is None or a <= 0 or len(bars) < 61:
        return {"ok": False, "style": style, "decision": "확인 불가",
                "reasons": ["ATR(14)·60일선을 계산할 봉이 부족하거나 고가·저가가 없어요. 카드를 만들지 않아요."]}
    last = bars[-1]
    entry = last["close"]
    ma20, ma60, r14 = sma(closes, 20), sma(closes, 60), rsi(closes[-120:])
    risk_unit = st["risk_atr"] * a
    stop = entry - risk_unit
    target = entry + st["reward_r"] * risk_unit
    basis = f"진입 + {st['reward_r']:g}R ({st['reward_r'] * st['risk_atr']:g}×ATR)"
    highs = [b["high"] for b in bars[-RESIST_DAYS - 1:-1] if b.get("high") is not None]
    resist = max(highs) if highs else None
    near_resist = None
    if resist is not None and entry < resist < target:
        if resist - entry >= a:
            target, basis = resist, f"최근 {RESIST_DAYS}일 고점(저항) {_fmt(resist, currency)}"
        else:   # 1×ATR 안의 고점은 돌파 직전으로 보고 목표는 그대로, 대신 돌파 확인을 조건으로 적는다
            near_resist = resist
    if stop <= 0:
        return {"ok": False, "style": style, "decision": "확인 불가", "reasons": ["손절가가 0 이하로 계산돼요 (변동성이 너무 커요)."]}
    rr = rr_after_costs(entry, stop, target, buy_cost_pct, sell_cost_pct)

    reasons: list[str] = []
    if rr < MIN_RR:
        reasons.append(f"비용 반영 R:R {rr:.2f}로 최소 {MIN_RR}보다 낮아요"
                       + (" (바로 위에 최근 고점이 있어 목표가 짧아요)" if "저항" in basis else "") + ".")
    if style == "swing":
        falsify = (f"종가가 손절가 {_fmt(stop, currency)} 아래이거나 20일선({_fmt(ma20, currency)}) 아래로 마감하면 시나리오 폐기, "
                   f"{st['max_days']}거래일 안에 목표에 못 가면 시간 손절")
    else:
        falsify = (f"다음 2거래일 안에 신호 봉 저가({_fmt(last['low'], currency)}) 아래로 마감하거나 손절가에 닿으면 폐기, "
                   f"{st['max_days']}거래일 안에 목표에 못 가면 시간 손절")
    if near_resist is not None:
        falsify += f". 바로 위 최근 고점 {_fmt(near_resist, currency)}(1×ATR 안)을 종가로 넘지 못하면 신호가 약해요"
    trend_ok = entry > ma60
    if conditions >= 2 and trend_ok and rr >= 2:
        conf, conf_why = "중간", f"조건 {conditions}개가 함께 맞고 60일선 위이며 R:R {rr:.2f}. 백테스트 전이라 '높음'은 주지 않아요."
    else:
        why = []
        if conditions < 2:
            why.append("조건 1개뿐")
        if not trend_ok:
            why.append("60일선 아래(추세 역행)")
        if rr < 2:
            why.append(f"R:R {rr:.2f}")
        conf, conf_why = "낮음", ", ".join(why) + ". 백테스트로 검증 전이에요."
    limits = [f"출처 {source or '공개 일봉'} (실시간 아님, 지연 가능)"]
    if stale:
        limits.append("가격을 새로 못 받아 이전 값으로 계산했어요")
    if intraday:
        limits.append("장중이라 오늘 봉이 아직 바뀌는 중이에요 (마감 후 다시 확인)")

    # 공시·실적 일정 (disclosures.assess 결과). 심각한 공시는 매매 안 함, 주의 공시·실적 임박은 경고
    if disclosure is not None:
        da = disclosure.get("assess") if disclosure.get("ok") else None
        if da:
            reasons.extend(f"심각한 공시: {x}" for x in da.get("block") or [])
            if da.get("warn"):
                limits.append("주의 공시 (최근 2주): " + "; ".join(da["warn"]))
                if conf != "낮음":
                    conf, conf_why = "낮음", "최근 2주 안에 주의 공시가 있어 낮춤. " + conf_why
            limits.extend(da.get("notes") or [])
        else:
            limits.append(str(disclosure.get("text") or "공시 확인 불가"))

    # 시장 환경 (macro.regime). 위험 회피면 경고 + 확신도 낮음, 매매를 막지는 않음
    if macro is not None:
        from domains.stock import macro as macro_mod
        lines, lower = macro_mod.card_effect(macro.get("regime") if macro.get("ok") else None)
        limits.extend(lines)
        if lower and conf != "낮음":
            conf, conf_why = "낮음", "시장 환경이 '위험 회피'라 낮춤. " + conf_why

    # 재무 (fundamentals.assess). 적자·고부채·매출 급감은 경고만
    if fundamentals is not None:
        fa = fundamentals.get("assess") if fundamentals.get("ok") else None
        if fa and fa.get("warn"):
            limits.append("재무 주의: " + ", ".join(fa["warn"]))
        elif not fa:
            limits.append(str(fundamentals.get("text") or "재무 확인 불가"))

    size = None
    if size_fn is not None and not reasons:
        try:
            size = size_fn(entry, stop, target)
        except Exception as exc:   # 계좌 계산 실패: 수량만 '확인 불가'
            size = {"ok": False, "qty": 0, "blocked": [str(getattr(exc, "detail", exc))[:160]]}
        if size and not size.get("ok"):
            reasons.extend(size.get("blocked") or ["한도 안에서 살 수 있는 수량이 없어요."])
        if size and "확인 불가" in str(size.get("sector", "")):
            limits.append("섹터 30% 한도 확인 불가 (섹터 모름)")
    else:
        limits.append("섹터 30% 한도는 수량 계산 때 점검")
    return {
        "ok": True, "style": style, "style_label": st["label"], "hold": st["hold"], "bar_date": last["date"],
        "entry": entry, "entry_low": entry - 0.25 * a, "entry_high": entry + 0.25 * a,
        "stop": stop, "target": target, "target_basis": basis, "max_days": st["max_days"],
        "stop_pct": (entry - stop) / entry * 100, "target_pct": (target - entry) / entry * 100,
        "rr": rr, "min_rr": MIN_RR, "atr": a, "atr_pct": a / entry * 100,
        "indicators": {"ma20": ma20, "ma60": ma60, "rsi": r14, "atr": a},
        "falsify": falsify, "confidence": conf, "confidence_why": conf_why, "data_limits": limits,
        "size": ({"qty": size.get("qty"), "ok": size.get("ok"), "binding": size.get("binding"),
                  "expected_loss_krw": size.get("expected_loss_krw"), "sector": size.get("sector")} if size else None),
        "decision": "매매 안 함" if reasons else "후보", "reasons": reasons,
        "costs": {"buy_pct": buy_cost_pct, "sell_pct": sell_cost_pct},
        "note": "규칙 기반 계산이며 추천이 아님. 과거·현재 데이터 기준이고 미래를 보장하지 않음.",
    }
