"""장 전 브리핑 (CLAUDE.md 4절, daily-brief 스킬).

- 국내: 평일 08:30 (한국시간). 전일 미국장 결과도 함께.
- 미국: 개장 1시간 전 (뉴욕 08:30, 서머타임 자동 반영).
값은 받은 데이터만 쓰고, 없으면 "확인 불가". 매수·매도 지시가 아니라 관찰용 요약이다.
"""
from __future__ import annotations

from datetime import datetime, time, timedelta

from domains.stock import holidays as hd
from domains.stock import risk
from domains.stock.indicators import rsi, sma
from domains.stock.market import KST, MARKETS
from domains.stock.prices import INDEXES

BRIEF_TIME = time(8, 30)          # 각 시장 현지 시각
WINDOW = timedelta(hours=1)       # 앱을 늦게 켜도 이 안이면 만든다
BIG_MOVE_PCT = 5.0
NEAR_PCT = 3.0                    # 손절·목표가 근접 기준
INDEX_SETS = {"KR": ["KS11", "KQ11", "GSPC", "IXIC"], "US": ["GSPC", "IXIC"]}
STOCK_MARKETS = {"KR": ["KR", "US"], "US": ["US"]}
DISCLAIMER = "관찰용 요약이며 매수·매도 추천이 아니에요. 금융 자문이 아니며 최종 판단과 책임은 사용자에게 있어요."


def due(market: str, now: datetime) -> str | None:
    """지금이 브리핑 만들 시간이면 그 시장 현지 날짜(YYYY-MM-DD)를 돌려준다."""
    local = now.astimezone(MARKETS[market]["tz"])
    if local.weekday() >= 5:
        return None
    if hd.day_info(market, local.date())["open"] is False:     # 거래소 휴장일엔 만들지 않음 (모르면 만든다)
        return None
    start = local.replace(hour=BRIEF_TIME.hour, minute=BRIEF_TIME.minute, second=0, microsecond=0)
    return local.date().isoformat() if start <= local < start + WINDOW else None


def _pct(a, b):
    return (a / b - 1) * 100 if (a is not None and b) else None


def stock_stats(bars: list[dict]) -> dict:
    """마지막 봉 기준 수치. 데이터가 모자란 항목은 None (= 확인 불가)."""
    if not bars:
        return {}
    closes = [b["close"] for b in bars]
    vols = [b.get("volume") for b in bars]
    last = closes[-1]
    past_v = vols[-21:-1]
    vol_ratio = None
    if len(past_v) == 20 and all(v is not None for v in past_v) and vols[-1] is not None and sum(past_v) > 0:
        vol_ratio = vols[-1] / (sum(past_v) / 20)
    ma20 = sma(closes, 20)
    year = closes[-250:]
    return {
        "bar_date": bars[-1]["date"], "close": last,
        "change_pct": _pct(last, closes[-2]) if len(closes) >= 2 else None,
        "ret5_pct": _pct(last, closes[-6]) if len(closes) >= 6 else None,
        "ret20_pct": _pct(last, closes[-21]) if len(closes) >= 21 else None,
        "vol_ratio": vol_ratio, "rsi14": rsi(closes, 14),
        "above_ma20": (last > ma20) if ma20 is not None else None,
        "from_high_pct": _pct(last, max(year)) if len(year) >= 120 else None,
        "high_days": len(year),
    }


def build(market: str, now: datetime, *, watch: list[dict], quotes: dict, bars: dict, indexes: dict,
          fx: dict | None, rules: list[dict], events: list[dict], portfolio: dict, orders: list[dict],
          order_settings: dict, orders_today: int, disclosures: dict | None = None,
          macro: dict | None = None) -> dict:
    """quotes/bars 키는 (ticker, market). indexes 키는 지수 코드 → PriceService 결과(+bars)."""
    local = now.astimezone(MARKETS[market]["tz"])
    if local.weekday() >= 5:
        session_note = "주말 휴장"
    else:
        day = hd.day_info(market, local.date(), MARKETS[market]["tz"])
        session_note = f"{hd.label(day)} (출처 {hd.SOURCE}"
        session_note += ", 갑자기 정해진 임시 휴장은 늦게 반영될 수 있음)" if day["open"] is not None else ")"

    idx_rows = []
    for code in INDEX_SETS[market]:
        label, _, _, src = INDEXES[code]
        r = indexes.get(code) or {}
        st = stock_stats(r.get("bars") or []) if r.get("ok") else {}
        idx_rows.append({"name": label, "close": st.get("close"), "change_pct": st.get("change_pct"),
                         "ret20_pct": st.get("ret20_pct"), "bar_date": st.get("bar_date"), "source": src,
                         "fetched_at": r.get("fetched_at"), "error": None if r.get("ok") else r.get("error", "확인 불가")})
    fx_row = None
    if fx and fx.get("ok"):
        st = stock_stats(fx.get("bars") or [])
        fx_row = {"rate": st.get("close"), "change_pct": st.get("change_pct"), "bar_date": st.get("bar_date"),
                  "source": fx.get("source"), "fetched_at": fx.get("fetched_at")}

    stocks = []
    for it in watch:
        if it["market"] not in STOCK_MARKETS[market]:
            continue
        key = (it["ticker"], it["market"])
        q = quotes.get(key) or {}
        st = stock_stats(bars.get(key) or []) if q.get("ok") else {}
        stocks.append({"ticker": it["ticker"], "market": it["market"], "name": it["name"],
                       "currency": MARKETS[it["market"]]["currency"], **st, "source": q.get("source"),
                       "fetched_at": q.get("fetched_at"), "stale": q.get("stale", False),
                       "error": None if q.get("ok") else q.get("error", "확인 불가")})

    # 모의 보유 종목: 마지막 매수 기록의 손절·목표가와 현재가 거리
    plans = {}
    for o in orders:
        if o.get("side") == "buy" and not o.get("voided") and (o.get("stop") or o.get("target")):
            plans[(o["ticker"], o["market"])] = (o.get("stop"), o.get("target"))
    holdings = []
    for r in (portfolio.get("rows") or []):
        if r["market"] not in STOCK_MARKETS[market]:
            continue
        stop, target = plans.get((r["ticker"], r["market"]), (None, None))
        price = r.get("price")
        near = []
        if stop and price and _pct(price, stop) is not None and _pct(price, stop) <= NEAR_PCT:
            near.append(f"손절가까지 {_pct(price, stop):.1f}%")
        if target and price and _pct(target, price) is not None and _pct(target, price) <= NEAR_PCT:
            near.append(f"목표가까지 {_pct(target, price):.1f}%")
        holdings.append({"ticker": r["ticker"], "market": r["market"], "name": r.get("name", r["ticker"]),
                         "currency": r.get("currency"), "qty": r["qty"], "avg": r.get("avg_local"), "price": price,
                         "pnl_pct": r.get("pnl_pct"), "weight_pct": r.get("weight_pct"),
                         "stop": stop, "target": target, "near": near})

    my_rules = [r for r in rules if r["market"] in STOCK_MARKETS[market]]
    since = (now - timedelta(hours=24)).isoformat()
    recent = [e for e in events if e["market"] in STOCK_MARKETS[market] and e.get("at", "") >= since[:19]]

    eq = portfolio.get("equity_krw")
    limits = risk.LIMITS
    today, month = now.astimezone(KST).date().isoformat(), now.astimezone(KST).date().isoformat()[:7]
    realized = portfolio.get("realized_events") or []
    day_pnl = sum(v for at, v in realized if at[:10] == today)
    month_pnl = sum(v for at, v in realized if at[:7] == month)
    risk_rows = [
        {"name": "보유 종목 수", "value": f"{len(portfolio.get('rows') or [])}개", "limit": f"최대 {limits['holdings']}개",
         "ok": len(portfolio.get("rows") or []) <= limits["holdings"]},
        {"name": "현금 비중", "value": _fmt_pct(portfolio.get("cash_pct")), "limit": f"최소 {limits['cash_min_pct']:g}%",
         "ok": None if portfolio.get("cash_pct") is None else portfolio["cash_pct"] >= limits["cash_min_pct"]},
        {"name": "오늘 실현손익", "value": _fmt_krw(day_pnl) if eq else "확인 불가",
         "limit": f"손실 {limits['daily_loss_pct']:g}% 도달 시 신규 중단",
         "ok": None if not eq else day_pnl > -eq * limits["daily_loss_pct"] / 100},
        {"name": "이번 달 실현손익", "value": _fmt_krw(month_pnl) if eq else "확인 불가",
         "limit": f"손실 {limits['monthly_loss_pct']:g}% 도달 시 점검 모드",
         "ok": None if not eq else month_pnl > -eq * limits["monthly_loss_pct"] / 100},
        {"name": "오늘 승인 주문", "value": f"{orders_today}회", "limit": f"하루 {order_settings['max_orders_per_day']}회",
         "ok": orders_today < order_settings["max_orders_per_day"]},
        {"name": "긴급 중지", "value": "켜짐" if order_settings.get("kill_switch") else "꺼짐", "limit": "-",
         "ok": not order_settings.get("kill_switch")},
    ]

    # 관심종목 공시 (최근 3일) + 실적 발표 임박. disclosures 키는 (ticker, market) → routes.disclosures_for 결과
    disc_rows, disc_missing = [], []
    since3 = (now.astimezone(KST).date() - timedelta(days=3)).isoformat()
    for s_ in stocks:
        d = (disclosures or {}).get((s_["ticker"], s_["market"]))
        if d is None:
            continue
        if not d.get("ok"):
            disc_missing.append(s_["name"])
            continue
        for x in d.get("items") or []:
            if x["date"] >= since3:
                disc_rows.append({"name": s_["name"], "ticker": s_["ticker"], **{k: x.get(k) for k in
                                  ("date", "title", "kind", "level", "url")}, "source": d.get("source")})
        a = d.get("assess") or {}
        if a.get("days_to_earnings") is not None and 0 <= a["days_to_earnings"] <= 7:
            disc_rows.append({"name": s_["name"], "ticker": s_["ticker"], "date": a["earnings_date"],
                              "title": f"실적 발표 예정 (D-{a['days_to_earnings']})", "kind": "실적", "level": "info",
                              "url": None, "source": "yfinance 일정 (보조 출처)"})

    summary = []
    mac = None
    if macro is not None:
        mac = ({"ok": True, "rows": macro.get("rows") or [], "regime": macro.get("regime"), "source": macro.get("source"),
                "fetched_at": macro.get("fetched_at"), "stale": macro.get("stale", False)}
               if macro.get("ok") else {"ok": False, "text": macro.get("text") or "매크로 확인 불가"})
        if mac["ok"] and (mac["regime"] or {}).get("level", 0) >= 1:
            summary.append(f"시장 환경 {mac['regime']['label']}: " + ", ".join(mac["regime"]["why"][:2]))
    risky = [r for r in disc_rows if r["level"] in ("block", "warn")]
    if risky:
        summary.append("주의 공시: " + ", ".join(f"{r['name']} {r['title'][:20]}" for r in risky[:3]))
    big = [s for s in stocks if s.get("change_pct") is not None and abs(s["change_pct"]) >= BIG_MOVE_PCT]
    if big:
        summary.append("큰 변동: " + ", ".join(f"{s['name']} {s['change_pct']:+.1f}%" for s in big[:3]))
    if recent:
        summary.append(f"지난 24시간 새로 충족된 조건 {len(recent)}건 (" +
                       ", ".join(dict.fromkeys(e["name"] for e in recent[:3])) + ")")
    near_all = [h for h in holdings if h["near"]]
    if near_all:
        summary.append("손절·목표가 근접: " + ", ".join(f"{h['name']} ({h['near'][0]})" for h in near_all[:3]))
    breached = [r["name"] for r in risk_rows if r["ok"] is False]
    if breached:
        summary.append("한도 확인 필요: " + ", ".join(breached))
    missing = [s["name"] for s in stocks if s.get("error")] + [i["name"] for i in idx_rows if i["error"]]
    if missing:
        summary.append("가격을 못 받은 항목: " + ", ".join(missing[:4]))
    if not summary:
        summary.append("관심종목·조건·모의 계좌에 특이 사항이 없어요.")

    return {
        "id": f"{local.date().isoformat()}_{market.lower()}", "market": market,
        "title": f"{'국내' if market == 'KR' else '미국'} 장 전 브리핑",
        "date": local.date().isoformat(), "created_at": now.astimezone(KST).isoformat(timespec="seconds"),
        "session_note": session_note, "summary": summary[:4], "indexes": idx_rows, "fx": fx_row,
        "stocks": stocks, "holdings": holdings,
        "rules": [{"name": r["name"], "ticker": r["ticker"], "text": r["text"], "status": r["status"],
                   "detail": r.get("detail"), "bar_date": r.get("bar_date")} for r in my_rules],
        "events": [{"at": e["at"], "name": e["name"], "rule": e["rule"], "detail": e["detail"]} for e in recent],
        "risk": risk_rows, "disclaimer": DISCLAIMER,
        "disclosures": disc_rows, "disclosures_missing": disc_missing, "macro": mac,
    }


def _fmt_pct(v):
    return "확인 불가" if v is None else f"{v:.1f}%"


def _fmt_krw(v):
    return f"{v:+,.0f}원"


def _num(v, cur):
    if v is None:
        return "확인 불가"
    return f"{v:,.0f}원" if cur == "KRW" else (f"${v:,.2f}" if cur == "USD" else f"{v:,.2f}")


def _sp(v):
    return "확인 불가" if v is None else f"{v:+.2f}%"


def _chg(v):
    return "확인 불가" if v is None else f"{v:+.2f}"


def to_markdown(b: dict) -> str:
    """reports/ 보관용 마크다운 (스킬 형식)."""
    L = [f"# {b['title']} ({b['date']})", "", f"작성: {b['created_at']} (한국시간) · {b['session_note']}", "",
         "## 1. 한 줄 요약", *[f"- {s}" for s in b["summary"]], "",
         "## 2. 지수·환율", "| 지수 | 종가 | 전일 대비 | 20일 | 봉 날짜 | 출처 |", "|---|---|---|---|---|---|"]
    L += [f"| {i['name']} | {_num(i['close'], '')} | {_sp(i['change_pct'])} | {_sp(i['ret20_pct'])} | "
          f"{i['bar_date'] or '확인 불가'} | {i['source']} |" for i in b["indexes"]]
    if b["fx"]:
        f = b["fx"]
        L.append(f"| USD/KRW | {_num(f['rate'], '')} | {_sp(f['change_pct'])} | - | {f['bar_date']} | {f['source']} |")
    m = b.get("macro")
    if m and m.get("ok"):
        rg = m.get("regime") or {}
        L += ["", f"### 매크로 (시장 환경: {rg.get('label', '확인 불가')})", "| 지표 | 값 | 20일 변화 | 관측일 | 출처 |",
              "|---|---|---|---|---|"]
        L += [f"| {r['name']} | {r['text']} | {_chg(r['chg20'])} | "
              f"{r['date']} | {m['source']} |" for r in m["rows"]]
        if rg.get("why"):
            L.append(f"\n근거: {', '.join(rg['why'])}. {rg.get('note', '')}")
    elif m:
        L += ["", f"### 매크로: {m.get('text')}"]
    L += ["", "## 3. 관심종목", "| 종목 | 종가 | 전일 | 5일 | 20일 | 거래량(20일 평균 대비) | RSI(14) | 20일선 | 1년 고점 대비 | 봉 날짜 |",
          "|---|---|---|---|---|---|---|---|---|---|"]
    for s in b["stocks"]:
        vr = "확인 불가" if s.get("vol_ratio") is None else f"{s['vol_ratio']:.1f}배"
        r = "확인 불가" if s.get("rsi14") is None else f"{s['rsi14']:.0f}"
        ma = {True: "위", False: "아래", None: "확인 불가"}[s.get("above_ma20")]
        L.append(f"| {s['name']} ({s['ticker']}) | {_num(s.get('close'), s['currency'])} | {_sp(s.get('change_pct'))} | "
                 f"{_sp(s.get('ret5_pct'))} | {_sp(s.get('ret20_pct'))} | {vr} | {r} | {ma} | "
                 f"{_sp(s.get('from_high_pct'))} | {s.get('bar_date') or '확인 불가'} |")
    if b.get("disclosures") is not None:
        L += ["", "## 3-1. 관심종목 공시 (최근 3일)·실적 일정", "| 종목 | 날짜 | 공시 | 분류 | 출처 |", "|---|---|---|---|---|"]
        lv = {"block": "심각", "warn": "주의", "info": ""}
        rows_ = b["disclosures"] or []
        L += [f"| {r['name']} | {r['date']} | {r['title']} | {r['kind']} {lv.get(r['level'], '')} | {r['source']} |"
              for r in rows_]
        if not rows_:
            L.append("| - | - | 최근 3일 공시 없음 | - | - |")
        if b.get("disclosures_missing"):
            L.append(f"| {', '.join(b['disclosures_missing'][:4])} | - | 공시 확인 불가 (키·연결) | - | - |")
    if b["holdings"]:
        L += ["", "## 4. 모의 보유 종목", "| 종목 | 수량 | 평균단가 | 현재가 | 손익 | 비중 | 손절 / 목표 | 근접 |",
              "|---|---|---|---|---|---|---|---|"]
        for h in b["holdings"]:
            L.append(f"| {h['name']} | {h['qty']} | {_num(h['avg'], h['currency'])} | {_num(h['price'], h['currency'])} | "
                     f"{_sp(h['pnl_pct'])} | {_fmt_pct(h['weight_pct'])} | {_num(h['stop'], h['currency'])} / "
                     f"{_num(h['target'], h['currency'])} | {', '.join(h['near']) or '-'} |")
    L += ["", "## 5. 조건 상태", "| 종목 | 조건 | 상태 | 내용 |", "|---|---|---|---|"]
    st = {"met": "충족", "not_met": "미충족", "no_data": "데이터 부족", "off": "꺼짐"}
    L += [f"| {r['name']} | {r['text']} | {st.get(r['status'], r['status'])} | {r.get('detail') or ''} |" for r in b["rules"]]
    L += ["", "## 6. 리스크 상태", "| 항목 | 현재 | 한도 |", "|---|---|---|"]
    L += [f"| {r['name']} | {r['value']} | {r['limit']} |" for r in b["risk"]]
    L += ["", f"_{b['disclaimer']}_", ""]
    return "\n".join(L)
