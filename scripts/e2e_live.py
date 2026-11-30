"""실제 공개 시세로 앱 전체 흐름을 자동 점검 (네트워크 필요, GitHub Actions 에서 실행).

임시 폴더에 앱을 띄우고(진짜 서버), 사람이 휴대폰에서 누르는 순서대로 API를 호출해 결과를 확인한다.
- 키·계좌는 쓰지 않는다. 실제 주문 경로는 앱에 없다 (승인 주문은 모의 모드).
- PIN은 실행할 때마다 임의로 만들고 출력하지 않는다.
- 결과: reports/e2e/결과.md (+ playwright 가 있으면 화면 캡처)
사용: python scripts/e2e_live.py
"""
from __future__ import annotations

import csv
import io
import os
import secrets
import sys
import tempfile
import threading
import time
import traceback
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import requests  # noqa: E402
import uvicorn  # noqa: E402

from core.config import Settings  # noqa: E402
from core.web import create_app  # noqa: E402
from domains.stock.routes import register  # noqa: E402

PORT = 8765
BASE = f"http://127.0.0.1:{PORT}"
OUT = ROOT / "reports" / "e2e"
results: list[tuple[str, bool, str]] = []


def _naver_top_diag() -> str:
    """국내 장중 목록 대체(네이버 시가총액 순위) 응답 모양 (실패 진단용)."""
    try:
        r = requests.get("https://m.stock.naver.com/api/stocks/marketValue/KOSPI", params={"page": 1, "pageSize": 3},
                         timeout=8, headers={"User-Agent": "Mozilla/5.0"})
        b = r.json()
        first = (b.get("stocks") or [None])[0] if isinstance(b, dict) else (b[0] if b else None)
        return f" · 네이버 HTTP {r.status_code} 키 {list(b)[:8] if isinstance(b, dict) else type(b).__name__} 첫 행 {str(first)[:300]}"
    except Exception as exc:
        return f" · 네이버 진단 실패 {type(exc).__name__}"


def check(name: str, ok: bool, detail: str = "") -> bool:
    results.append((name, bool(ok), detail))
    print(f"[{'OK' if ok else 'FAIL'}] {name}{' · ' + detail if detail else ''}", flush=True)
    return bool(ok)


def start_server(tmp: Path, pin: str) -> None:
    settings = Settings(app_pin=pin, host="127.0.0.1", port=PORT, data_dir=tmp / "app")
    app = create_app(settings, extensions=[lambda a: register(
        a, cache_dir=tmp / "cache", journal_dir=tmp / "journal" / "signals", orders_dir=tmp / "journal" / "orders",
        reports_dir=tmp / "reports", briefs_dir=tmp / "briefs")])
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning"))
    threading.Thread(target=server.run, daemon=True).start()
    for _ in range(50):
        try:
            if requests.get(f"{BASE}/api/health", timeout=1).ok:
                return
        except requests.RequestException:
            time.sleep(0.2)
    raise RuntimeError("서버가 켜지지 않았어요")


def recent(bar_date: str | None, days: int = 7) -> bool:
    return bool(bar_date) and date.fromisoformat(bar_date[:10]) >= date.today() - timedelta(days=days)


def run(s: requests.Session, pin: str) -> None:
    j = lambda r: r.json()  # noqa: E731

    # ---- 0. 로그인 ----
    check("로그인 없이 API 막힘", s.get(f"{BASE}/api/watchlist").status_code == 401)
    check("틀린 PIN 거절", s.post(f"{BASE}/api/login", json={"pin": "0000x"}).status_code == 401)
    check("맞는 PIN 로그인", s.post(f"{BASE}/api/login", json={"pin": pin}).ok)

    # ---- 1. 관심종목 가격 ----
    for t, m, expect in [("005930", "KR", "삼성전자"), ("AAPL", "US", "Apple")]:
        r = s.post(f"{BASE}/api/watchlist", json={"ticker": t, "market": m})
        d = j(r) if r.ok else {}
        q = d.get("quote") or {}
        check(f"관심종목 추가 {m}:{t}", r.ok and expect in d.get("name", ""),
              f"{d.get('name')} {q.get('price')} ({d.get('source')}, {q.get('bar_date')} 봉, 조회 {d.get('fetched_at')})"
              if r.ok else r.text[:200])
    check("중복 추가 막힘", s.post(f"{BASE}/api/watchlist", json={"ticker": "005930", "market": "KR"}).status_code == 409)
    check("잘못된 종목코드 거절", s.post(f"{BASE}/api/watchlist", json={"ticker": "12", "market": "KR"}).status_code == 400)

    wl = j(s.get(f"{BASE}/api/watchlist", params={"force": "true"}))
    for it in wl["items"]:
        q = it.get("quote") or {}
        check(f"목록 가격 {it['market']}:{it['ticker']}",
              it.get("ok") and (q.get("price") or 0) > 0 and recent(q.get("bar_date")) and it.get("source"),
              f"{q.get('price')} {it.get('currency')}, 전일 대비 {q.get('change_pct')}%, {q.get('bar_date')} 봉, "
              f"출처 {it.get('source')}, 이전 값 사용={it.get('stale')}")
    kr_price = next(it["quote"]["price"] for it in wl["items"] if it["market"] == "KR")
    us_price = next(it["quote"]["price"] for it in wl["items"] if it["market"] == "US")
    kr_bar = next(it["quote"]["bar_date"] for it in wl["items"] if it["market"] == "KR")

    # 다른 출처(야후 005930.KS)와 종가 비교: 같은 날짜 봉이 1% 안쪽이면 정상
    try:
        import yfinance as yf
        h = yf.Ticker("005930.KS").history(period="1mo", auto_adjust=False)
        other = {str(i.date()): float(v) for i, v in h["Close"].items()}
        if kr_bar[:10] in other:
            diff = abs(other[kr_bar[:10]] / kr_price - 1) * 100
            check("국내 종가 교차 확인 (네이버 vs 야후)", diff < 1.0,
                  f"{kr_bar[:10]} 네이버 {kr_price:,.0f} / 야후 {other[kr_bar[:10]]:,.0f} (차이 {diff:.2f}%)")
        else:
            check("국내 종가 교차 확인 (네이버 vs 야후)", True, f"야후에 {kr_bar[:10]} 봉이 아직 없어 비교 생략")
    except Exception as exc:
        check("국내 종가 교차 확인 (네이버 vs 야후)", True, f"야후 조회 실패로 생략: {type(exc).__name__}")

    det = j(s.get(f"{BASE}/api/stocks/KR/005930"))
    check("상세 화면 차트 데이터", len(det.get("bars", [])) >= 100, f"봉 {len(det.get('bars', []))}개")
    sw = (det.get("cards") or {}).get("swing") or {}
    check("신호 카드 (실데이터: ATR 손절<진입<목표, R:R, 반증)",
          bool(sw.get("ok")) and sw["stop"] < sw["entry"] < sw["target"] and sw["rr"] > 0 and bool(sw["falsify"])
          and det["ma20"][-1] is not None,
          (f"{sw['decision']} · 손절 {sw['stop']:,.0f} / 진입 {sw['entry']:,.0f} / 목표 {sw['target']:,.0f} "
           f"({sw['target_basis']}) · R:R {sw['rr']:.2f} · ATR {sw['atr_pct']:.1f}%") if sw.get("ok") else str(sw)[:120])

    # ---- 2. 조건 신호 ----
    def add_rule(**kw):
        r = s.post(f"{BASE}/api/signals/rules", json={"ticker": "005930", "market": "KR", **kw})
        return j(r) if r.ok else {"error": r.text}

    always = add_rule(type="price_above", value=1)
    never = add_rule(type="price_below", value=1)
    rsi = add_rule(type="rsi_below", value=30)
    ma = add_rule(type="ma_cross_up", n=20)
    us = s.post(f"{BASE}/api/signals/rules", json={"ticker": "AAPL", "market": "US", "type": "price_above",
                                                   "value": 1}).json()
    check("조건 5개 추가", all("id" in r for r in (always, never, rsi, ma, us)))
    check("관심종목 아닌 종목 조건 거절", s.post(f"{BASE}/api/signals/rules", json={
        "ticker": "000660", "market": "KR", "type": "price_above", "value": 1}).status_code == 400)
    sig = j(s.get(f"{BASE}/api/signals"))
    st = {r["id"]: r for r in sig["rules"]}
    check("'현재가 1원 이상' → 충족", st[always["id"]]["status"] == "met", st[always["id"]]["detail"])
    check("'현재가 1원 이하' → 미충족", st[never["id"]]["status"] == "not_met", st[never["id"]]["detail"])
    check("RSI(14) 계산됨", st[rsi["id"]]["status"] in ("met", "not_met"), st[rsi["id"]]["detail"])
    check("20일 이동평균 계산됨", st[ma["id"]]["status"] in ("met", "not_met"), st[ma["id"]]["detail"])
    check("미국 종목 조건 충족", st[us["id"]]["status"] == "met", st[us["id"]]["detail"])
    n_events = len(sig["events"])
    logged = {e["rule_id"] for e in sig["events"]}
    check("충족 기록 생성 (추천 아님 표기)", {always["id"], us["id"]} <= logged and never["id"] not in logged
          and all("추천" in e.get("note", "") for e in sig["events"]), f"{n_events}건")
    check("다시 확인해도 중복 기록 없음", len(j(s.get(f"{BASE}/api/signals"))["events"]) == n_events)
    s.patch(f"{BASE}/api/signals/rules/{never['id']}", json={"enabled": False})
    check("조건 끄기", next(r for r in j(s.get(f"{BASE}/api/signals"))["rules"] if r["id"] == never["id"])["status"] == "off")
    check("조건 삭제", s.delete(f"{BASE}/api/signals/rules/{never['id']}").ok)

    # ---- 3. 모의 주문 ----
    check("비용률 저장", s.put(f"{BASE}/api/settings/mock", json={
        "mock_capital_krw": 10_000_000, "fee_pct_kr": 0.015, "tax_pct_kr_sell": 0.18, "fee_pct_us": 0.1}).ok)
    pv = j(s.post(f"{BASE}/api/orders/preview", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 2}))
    expect_total = 2 * kr_price * 1.00015
    check("미리보기 금액 (수수료 포함)", abs(pv["total_krw"] - expect_total) < 1,
          f"{pv['total_krw']:,.0f}원, 경고 {len(pv['warnings'])}개")
    b1 = s.post(f"{BASE}/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 2, "memo": "e2e"})
    b2 = s.post(f"{BASE}/api/orders", json={"ticker": "AAPL", "market": "US", "side": "buy", "qty": 1})
    check("국내 모의 매수 기록", b1.ok, b1.text[:120] if not b1.ok else "")
    fx = b2.json().get("fx") if b2.ok else None
    check("미국 모의 매수 기록 (환율 적용)", b2.ok and fx and 900 < fx < 2500, f"환율 {fx}")
    sl = s.post(f"{BASE}/api/orders", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": 1})
    check("국내 모의 매도 기록", sl.ok)
    check("보유보다 많이 매도 막힘", s.post(f"{BASE}/api/orders", json={
        "ticker": "005930", "market": "KR", "side": "sell", "qty": 5}).status_code == 400)
    pf = j(s.get(f"{BASE}/api/orders"))["portfolio"]
    rows = {r["ticker"]: r for r in pf["rows"]}
    check("보유 현황", rows.get("005930", {}).get("qty") == 1 and rows.get("AAPL", {}).get("qty") == 1,
          f"현금 {pf['cash_krw']:,.0f}원, 평가 {pf.get('equity_krw') or 0:,.0f}원, 실현손익 {pf['realized_krw']:,.0f}원, "
          f"비용 {pf['costs_krw']:,.0f}원")
    expected_cash = (10_000_000 - expect_total - us_price * fx * 1.001
                     + kr_price * (1 - 0.00015 - 0.0018))
    check("현금 계산 일치", abs(pf["cash_krw"] - expected_cash) < 2, f"기대 {expected_cash:,.0f}원")
    void_id = s.post(f"{BASE}/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 1}).json()["id"]
    check("기록 취소", s.post(f"{BASE}/api/orders/{void_id}/void").ok)

    # ---- 리스크 점검·수량 계산 ----
    sz = j(s.post(f"{BASE}/api/risk/size", json={"ticker": "005930", "market": "KR",
                                                 "stop": round(kr_price * 0.95), "target": round(kr_price * 1.10)}))
    check("수량 계산 (손절 -5%, 목표 +10%)", sz.get("ok") and sz.get("qty", 0) > 0,
          f"{sz.get('qty')}주, R:R {sz.get('rr'):.2f}, 예상 손실 {sz.get('expected_loss_krw'):,.0f}원, "
          f"비중 {sz.get('position_after_pct'):.1f}%, 기준 {sz.get('binding')}")
    bad = j(s.post(f"{BASE}/api/risk/size", json={"ticker": "005930", "market": "KR",
                                                  "stop": round(kr_price * 0.95), "target": round(kr_price * 1.05)}))
    check("R:R 1.5 미만이면 매매 안 함", bad.get("ok") is False and bad.get("qty") == 0, f"R:R {bad.get('rr'):.2f}")

    # ---- 승인 주문 (모의) ----
    req = {"ticker": "005930", "market": "KR", "side": "buy", "qty": 1,
           "stop": round(kr_price * 0.95), "target": round(kr_price * 1.10)}
    check("화이트리스트 없으면 요청 막힘", s.post(f"{BASE}/api/order-requests", json=req).status_code == 400)
    check("화이트리스트 저장", s.put(f"{BASE}/api/order-settings",
                                   json={"whitelist": ["KR:005930"], "max_orders_per_day": 3}).ok)
    r = s.post(f"{BASE}/api/order-requests", json=req)
    rid = r.json().get("id") if r.ok else None
    check("승인 주문 요청", bool(rid), r.text[:150] if not r.ok else "승인 대기")
    check("틀린 PIN 승인 거절", s.post(f"{BASE}/api/order-requests/{rid}/approve", json={"pin": "9x9x"}).status_code == 400)
    ap = s.post(f"{BASE}/api/order-requests/{rid}/approve", json={"pin": pin})
    check("맞는 PIN 승인 → 모의 체결", ap.ok and ap.json().get("status") == "filled_mock",
          ap.json().get("status") if ap.ok else ap.text[:150])
    big = {**req, "qty": int(1_500_000 / kr_price) + 1}     # 약 15%: 종목당 10% 한도 초과
    r = s.post(f"{BASE}/api/order-requests", json=big)
    blocked = r.status_code == 400 or (r.ok and s.post(f"{BASE}/api/order-requests/{r.json()['id']}/approve",
                                                       json={"pin": pin}).status_code == 400)
    check("한도 초과(종목 비중 10%) 주문 차단", blocked, f"{big['qty']}주 · " + r.text[:150])
    check("긴급 중지 켜기", s.post(f"{BASE}/api/kill-switch", json={"on": True}).ok)
    check("긴급 중지 중 요청 막힘", s.post(f"{BASE}/api/order-requests", json=req).status_code == 400)
    check("PIN 없이 해제 못 함", s.post(f"{BASE}/api/kill-switch", json={"on": False, "pin": ""}).status_code == 400)
    check("PIN으로 해제", s.post(f"{BASE}/api/kill-switch", json={"on": False, "pin": pin}).ok)

    # ---- 조건 백테스트 (실제 과거 데이터) ----
    for t, m in [("005930", "KR"), ("AAPL", "US")]:
        r = s.post(f"{BASE}/api/backtest", json={"ticker": t, "market": m, "type": "rsi_below", "value": 35,
                                                 "stop_pct": 5, "target_pct": 10, "max_days": 20, "years": 5})
        if not check(f"백테스트 {m}:{t} 5년", r.ok, r.text[:200] if not r.ok else ""):
            continue
        bt_ = r.json()
        f, bh = bt_["metrics"]["full"], bt_["metrics"]["buy_hold"]
        check(f"백테스트 데이터 길이 {m}:{t}", bt_["data"]["bars"] > 1000,
              f"{bt_['data']['first']}~{bt_['data']['last']} {bt_['data']['bars']}일, 출처 {bt_['data']['source']}")
        check(f"백테스트 결과 {m}:{t}", f.get("trades") is not None and bh.get("total_return_pct") is not None,
              f"거래 {f.get('trades')}건, 총수익 {f.get('total_return_pct') or 0:+.1f}%, MDD {f.get('mdd_pct') or 0:.1f}%, "
              f"그냥 보유 {bh['total_return_pct']:+.1f}%, 판단: {bt_['verdict']['title']}")
    check("백테스트 리포트 목록", len(j(s.get(f"{BASE}/api/backtests"))["reports"]) == 2)

    # ---- 여러 종목 한 번에 백테스트 (실제 과거 데이터) ----
    items = [{"ticker": t, "market": m} for t, m in [("005930", "KR"), ("000660", "KR"), ("AAPL", "US"), ("MSFT", "US")]]
    r = s.post(f"{BASE}/api/backtest/batch", json={"type": "rsi_below", "value": 35, "stop_pct": 5, "target_pct": 10,
                                                   "max_days": 20, "years": 5, "items": items})
    if check("여러 종목 백테스트 4개", r.ok, r.text[:200] if not r.ok else ""):
        bb = r.json()
        sm = bb["summary"]
        check("여러 종목 요약", sm["tested"] == 4 and sm["trades"] == sum(x.get("trades") or 0 for x in bb["rows"]),
              f"거래 {sm['trades']}건, 건당 평균 {sm['avg_trade_pct'] or 0:+.2f}%, 플러스 {sm['positive_stocks']}/{sm['tested']}, "
              f"보유보다 나음 {sm['beat_buy_hold']}/{sm['tested']}, 판단: {bb['verdict']['title']}")
        for x in bb["rows"]:
            if not x.get("error"):
                print(f"       {x['name']}: 거래 {x['trades']}건, 총수익 {x['total_return_pct'] or 0:+.1f}%, "
                      f"그냥 보유 {x['buy_hold_pct'] or 0:+.1f}% ({x['source']}, {x['period']})")
        check("여러 종목 출처·기준 시점", all(x.get("source") and x.get("fetched_at") for x in bb["rows"] if not x.get("error")))
        check("여러 종목 리포트 목록", j(s.get(f"{BASE}/api/backtest/batches"))["batches"][0]["id"] == bb["id"])
        mid = next((x["id"] for x in bb["rows"] if x.get("id")), None)
        check("여러 종목 → 종목별 상세 열림", bool(mid) and s.get(f"{BASE}/api/backtests/{mid}").ok)

    # ---- 장 전 브리핑 (실제 지수·시세) ----
    for m in ("KR", "US"):
        r = s.post(f"{BASE}/api/briefs/{m}")
        if not check(f"브리핑 {m} 만들기", r.ok, r.text[:200] if not r.ok else ""):
            continue
        b = r.json()
        idx_ok = [i for i in b["indexes"] if i["close"]]
        check(f"브리핑 {m} 지수", len(idx_ok) == len(b["indexes"]),
              ", ".join(f"{i['name']} {i['close']:,.2f} ({(i['change_pct'] or 0):+.2f}%, {i['bar_date']})" for i in idx_ok)
              + (" / 못 받음: " + ", ".join(i["name"] for i in b["indexes"] if not i["close"]) if len(idx_ok) < len(b["indexes"]) else ""))
        check(f"브리핑 {m} 관심종목·환율", all(x.get("close") for x in b["stocks"]) and b["fx"] and b["fx"]["rate"],
              " · ".join(b["summary"]))
    check("브리핑 목록", len(j(s.get(f"{BASE}/api/briefs"))["briefs"]) == 2)

    # ---- 매매 일지 ----
    held = {r["ticker"]: r["qty"] for r in j(s.get(f"{BASE}/api/orders"))["portfolio"]["rows"]}
    if held.get("005930"):
        s.post(f"{BASE}/api/orders", json={"ticker": "005930", "market": "KR", "side": "sell", "qty": held["005930"],
                                          "memo": "일지 점검용 전량 매도"})
    jv = j(s.get(f"{BASE}/api/journal"))
    closed = [t for t in jv["trades"] if t["status"] == "closed"]
    check("매매 일지 거래 묶기", len(jv["trades"]) >= 2 and closed,
          f"거래 {len(jv['trades'])}건 (완료 {len(closed)}), 기록 {jv['progress']['days']}일째")
    if closed:
        r = s.put(f"{BASE}/api/journal/trades/{closed[0]['id']}/note",
                  json={"exit_reason": "점검", "followed": "yes", "lesson": "자동 점검"})
        check("거래 메모 저장", r.ok)
        wk = j(s.get(f"{BASE}/api/journal"))["weeks"][0]["week"]
        check("주간 복기 메모 저장", s.put(f"{BASE}/api/journal/weeks/{wk}/memo", json={"text": "점검"}).ok, wk)

    # ---- 내보내기·백업·알림 ----
    for kind, min_rows in [("signals", 2), ("orders", 4), ("requests", 1), ("trades", 2)]:
        r = s.get(f"{BASE}/api/export/{kind}.csv")
        data = list(csv.reader(io.StringIO(r.content.decode("utf-8-sig"))))
        check(f"CSV 내보내기 {kind}", r.ok and r.content.startswith(b"\xef\xbb\xbf") and len(data) - 1 >= min_rows,
              f"{len(data) - 1}행")
    z = zipfile.ZipFile(io.BytesIO(s.get(f"{BASE}/api/backup.zip").content))
    names = z.namelist()
    check("백업 zip (비밀 값 제외)", any("watchlist" in n for n in names)
          and not any(x in n for n in names for x in (".env", "session_secret", "vapid", "push_sub")), f"{len(names)}개 파일")
    # ---- 휴장일 (거래소 달력) ----
    ses = j(s.get(f"{BASE}/api/watchlist"))["sessions"]
    check("장 상태에 휴장일 반영", all(v.get("holidays_checked") for v in ses.values()),
          ", ".join(f"{k} {v['label']} ({v.get('day')})" for k, v in ses.items()))

    # ---- 토스 조회 (CI 에는 키가 없음 → 꺼진 상태로 공개 시세 동작) ----
    ts = j(s.get(f"{BASE}/api/toss/status"))
    check("토스 키 없을 때 꺼짐", ts.get("configured") is False, str(ts.get("error") or ""))
    th = j(s.get(f"{BASE}/api/toss/holdings"))
    check("토스 키 없으면 보유 화면 안내", th.get("ok") is False and "키" in (th.get("error") or ""))
    wl2 = j(s.get(f"{BASE}/api/watchlist"))["items"]
    check("토스 없이 공개 시세 그대로", all(i.get("ok") and "price_source" not in i for i in wl2))
    # ---- 모의 자동매매 (실제 시세로 전략 등록 게이트) ----
    au = j(s.get(f"{BASE}/api/auto"))
    check("자동매매 기본 꺼짐·모의", au["settings"]["enabled"] is False and au["mode"] == "mock")
    ar = s.post(f"{BASE}/api/auto/strategies", json={"ticker": "005930", "market": "KR", "type": "ma_cross_up",
                                                     "n": 20, "stop_pct": 5, "target_pct": 10, "max_days": 20})
    gate_msg = ar.json().get("detail", "") if not ar.ok else ""
    check("전략 등록 = 백테스트 게이트 적용", ar.ok or ("게이트" in gate_msg or "거래" in gate_msg),
          (f"등록됨, 확인 구간 {ar.json()['backtest']['out_sample_return_pct']:+.1f}%" if ar.ok else gate_msg[:100]))
    check("자동 모드 켜기는 PIN 필요", s.put(f"{BASE}/api/auto/enabled", json={"on": True, "pin": "0"}).status_code == 400)
    check("꺼진 상태에서 실행 안 함", j(s.post(f"{BASE}/api/auto/run")).get("ran") is False)
    # ---- 섹터·상대강도 (실제 KRX 업종 / S&P 500 GICS) ----
    for m_, t_ in (("KR", "005930"), ("US", "AAPL")):
        dd = j(s.get(f"{BASE}/api/stocks/{m_}/{t_}"))
        sec, st_ = dd.get("sector") or {}, dd.get("strength") or {}
        dbg = ""
        if not sec.get("sector") and m_ == "KR":   # 실패하면 원본 표 모양을 남겨 고칠 수 있게
            try:
                import FinanceDataReader as fdr_
                df_ = fdr_.StockListing("KRX-DESC")
                row_ = df_[df_[df_.columns[0]].astype(str) == t_]
                dbg = f" · KRX-DESC 행 {row_.head(1).to_dict('records')}"
            except Exception as exc:
                dbg = f" · KRX-DESC 실패 {type(exc).__name__}: {str(exc)[:80]}"
            import re as re_
            import requests as rq
            for u_ in (f"https://m.stock.naver.com/api/stock/{t_}/integration", f"https://m.stock.naver.com/api/stock/{t_}/basic",
                       "https://m.stock.naver.com/api/stocks/industry/278?page=1&pageSize=1",
                       "https://finance.naver.com/sise/sise_group_detail.naver?type=upjong&no=278"):
                try:
                    rr = rq.get(u_, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
                    txt = rr.content.decode("utf-8", errors="replace")
                    hits = sorted(set(re_.findall(r'.{0,40}(?:ndustry|pjong|ector|업종|groupInfo|<title>).{0,60}', txt)))[:6]
                    dbg += f" · {u_.split('/')[-1][:30]} HTTP {rr.status_code} {hits}"
                except Exception as exc:
                    dbg += f" · {u_} 실패 {type(exc).__name__}"
        check(f"섹터 분류 {m_}:{t_}", bool(sec.get("sector")), f"{sec.get('sector')} ({sec.get('source')}){dbg}")
        check(f"지수 대비 상대강도 {m_}:{t_}", st_.get("rs60") is not None,
              f"60일 {st_.get('ret60', 0):+.1f}% vs {st_.get('index')} {st_.get('idx60', 0):+.1f}%")
    fl = (j(s.get(f"{BASE}/api/stocks/KR/005930")).get("flows") or {})
    raw_keys = ""
    if not fl.get("ok"):   # 실패하면 원본 응답 모양을 남겨 고칠 수 있게
        try:
            import requests as rq
            rr = rq.get("https://m.stock.naver.com/api/stock/005930/trend", params={"pageSize": 3}, timeout=8,
                        headers={"User-Agent": "Mozilla/5.0"})
            body = rr.json()
            first = body[0] if isinstance(body, list) and body else body
            raw_keys = f" · HTTP {rr.status_code}, 키 {list(first)[:15] if isinstance(first, dict) else type(first).__name__}"
        except Exception as exc:
            raw_keys = f" · 원본 확인 실패 {type(exc).__name__}"
    check("수급 KR:005930 (외국인·기관 20일)", bool(fl.get("ok")), (fl.get("text") or "") + raw_keys)
    rs_ = j(s.post(f"{BASE}/api/risk/size", json={"ticker": "005930", "market": "KR", "stop": 150000, "target": 230000}))
    check("리스크 점검 섹터 30% 실제 계산", any(c_["name"] == "섹터 비중" for c_ in rs_.get("checks", [])), rs_.get("sector", ""))
    # ---- 공시·실적 일정 (DART / SEC EDGAR). 키가 없으면 '확인 불가'로 안내되는지만 본다 ----
    for m_, t_, env_ in (("KR", "005930", "DART_API_KEY"), ("US", "AAPL", "SEC_CONTACT_EMAIL")):
        raw_ = s.get(f"{BASE}/api/stocks/{m_}/{t_}")
        dc = (j(raw_).get("disclosures") or {})
        secret_ = os.environ.get(env_, "")
        if secret_ and secret_ in raw_.text:
            check(f"공시 {m_}:{t_} 응답에 비밀 값 없음", False, "응답에 키/연락처가 그대로 들어 있어요")
        if not secret_:
            check(f"공시 {m_}:{t_} (키 없음 안내)", not dc.get("ok") and bool(dc.get("missing_key")),
                  f"{dc.get('text')} · CI에서 실데이터로 보려면 GitHub 저장소 Secrets에 {env_}")
            continue
        items_ = dc.get("items") or []
        check(f"공시 {m_}:{t_} (실데이터)", bool(dc.get("ok")),
              f"{len(items_)}건, 최근 {items_[0]['date'] + ' ' + items_[0]['title'][:30] if items_ else '없음'} · "
              f"{dc.get('text')} · 출처 {dc.get('source')}" + (f" · 다음 실적 {dc.get('earnings_date')}" if dc.get("earnings_date") else ""))
        card_ = ((j(s.get(f"{BASE}/api/stocks/{m_}/{t_}")).get("cards") or {}).get("swing") or {})
        check(f"신호 카드에 공시 반영 {m_}:{t_}", bool(dc.get("ok")) and bool(card_.get("data_limits")),
              f"{card_.get('decision')} · 한계 {len(card_.get('data_limits') or [])}개")
    # ---- 재무·밸류 (국내 DART 키 필요, 미국 yfinance 키 없음) ----
    for m_, t_ in (("KR", "005930"), ("US", "AAPL")):
        raw_ = s.get(f"{BASE}/api/stocks/{m_}/{t_}", timeout=120)
        fu = (j(raw_).get("fundamentals") or {})
        dart_ = os.environ.get("DART_API_KEY", "")
        if dart_ and dart_ in raw_.text:
            check(f"재무 {m_}:{t_} 응답에 비밀 값 없음", False, "응답에 키가 들어 있어요")
        if m_ == "KR" and not dart_:
            check(f"재무 {m_}:{t_} (키 없음 안내)", not fu.get("ok") and bool(fu.get("missing_key")), str(fu.get("text")))
            continue
        sm = fu.get("summary") or {}
        check(f"재무 {m_}:{t_} (실데이터)", bool(fu.get("ok")) and sm.get("per") is not None,
              f"{fu.get('text')} · {fu.get('period')} · 출처 {fu.get('source')}")
    # ---- 매크로 (FRED 공개 CSV, 키 없음) ----
    mc_ = j(s.get(f"{BASE}/api/macro", timeout=120))
    rows_ = mc_.get("rows") or []
    check("매크로 지표 (FRED 공개 CSV, 안 되면 yfinance 대체)", bool(mc_.get("ok")) and len(rows_) >= 4,
          " · ".join(f"{r['name']} {r['text']} ({r['date']}, {r.get('source')})" for r in rows_) + (f" · 못 받음 {mc_.get('errors')}" if mc_.get("errors") else "")
          if mc_.get("ok") else str(mc_.get("text")))
    rg_ = mc_.get("regime") or {}
    check("시장 환경 판정", rg_.get("label") in ("보통", "주의", "위험 회피"), f"{rg_.get('label')} · {', '.join(rg_.get('why') or []) or '특이 사항 없음'}")
    card_m = ((j(s.get(f"{BASE}/api/stocks/KR/005930")).get("cards") or {}).get("swing") or {})
    check("신호 카드에 시장 환경 반영", rg_.get("level", 0) == 0 or any("시장 환경" in x for x in card_m.get("data_limits") or []),
          f"카드 한계 {len(card_m.get('data_limits') or [])}개")
    # ---- 시장 스크리닝 (실제 종목 목록 + 일봉) ----
    for m in ("KR", "US"):
        sr = s.post(f"{BASE}/api/screen", json={"market": m, "scan_n": 10}, timeout=300)
        sd = sr.json() if sr.ok else {}
        check(f"스크리닝 {m} (목록·필터·일봉)", sr.ok and sd["universe"]["after_filter"] > 0 and sd["scanned"] > 0
              and sd["no_data"] < sd["scanned"],
              (f"전체 {sd['universe']['total']} → 필터 {sd['universe']['after_filter']} → 훑음 {sd['scanned']}, "
               f"후보 스윙 {sd['counts']['swing']}·단기 {sd['counts']['short']} · 제외 {sd['universe'].get('excluded')}"
               f" · 목록 {sd['universe'].get('source')}" + (_naver_top_diag() if m == "KR" and sd.get("scanned") == 0 else ""))
              if sr.ok else sr.text[:120])
        if sr.ok and sd["candidates"]:
            c0 = sd["candidates"][0]
            check(f"스크리닝 {m} 후보 카드 (손절<진입<목표, 반증)", c0["stop"] < c0["entry"] < c0["target"] and bool(c0["falsify"]))
    check("알림 키 준비", len(j(s.get(f"{BASE}/api/push/key")).get("public_key", "")) > 80)
    check("로그아웃", s.post(f"{BASE}/api/logout").ok and s.get(f"{BASE}/api/watchlist").status_code == 401)


def screenshots(pin: str) -> None:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("(playwright 없음: 화면 캡처 생략)")
        return
    with sync_playwright() as p:
        b = p.chromium.launch()
        ctx = b.new_context(**p.devices["iPhone 13"])
        page = ctx.new_page()
        page.goto(BASE)
        page.fill("input[type=password]", pin)
        page.keyboard.press("Enter")
        page.wait_for_timeout(1500)
        for i, tab in enumerate(["watchlist", "stock/KR/005930", "signals", "orders", "settings", "backtest", "brief", "journal", "holdings", "auto", "screen"], 1):
            page.goto(f"{BASE}/#{tab}")
            page.wait_for_timeout(2500)
            page.screenshot(path=str(OUT / f"{i}_{tab.replace('/', '_')}.png"), full_page=True)
            wide = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
            check(f"휴대폰 화면 {tab} (가로 넘침 없음)", not wide)
        # 여러 종목 백테스트 결과 화면
        page.goto(f"{BASE}/#backtest")
        page.wait_for_timeout(2500)
        link = page.locator("a[data-batch]").first
        if link.count():
            link.click()
            page.wait_for_timeout(1500)
            page.screenshot(path=str(OUT / "10_backtest_batch.png"), full_page=True)
            wide = page.evaluate("document.documentElement.scrollWidth > window.innerWidth + 1")
            check("휴대폰 화면 여러 종목 백테스트 (가로 넘침 없음)", not wide)
        else:
            check("휴대폰 화면 여러 종목 백테스트", False, "지난 리포트에 묶음 결과가 없음")
        b.close()


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    pin = "".join(secrets.choice("0123456789") for _ in range(8))
    tmp = Path(tempfile.mkdtemp())
    started = datetime.now()
    try:
        start_server(tmp, pin)
        with requests.Session() as s:
            run(s, pin)
            s.post(f"{BASE}/api/login", json={"pin": pin})
        screenshots(pin)
    except Exception:
        check("점검 도중 오류", False, traceback.format_exc()[-600:])
    failed = [r for r in results if not r[1]]
    lines = [f"# 앱 전체 흐름 자동 점검 ({started:%Y-%m-%d %H:%M} 실행 환경 시각)", "",
             f"결과: {len(results) - len(failed)}/{len(results)} 통과", "", "| 결과 | 항목 | 내용 |", "|---|---|---|"]
    lines += [f"| {'통과' if ok else '**실패**'} | {n} | {d.replace('|', '/').replace(chr(10), ' ')} |" for n, ok, d in results]
    (OUT / "결과.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    print(f"결과: {len(results) - len(failed)}/{len(results)} 통과")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
