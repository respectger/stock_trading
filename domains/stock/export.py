"""기록을 CSV로 내보내기 (엑셀에서 한글이 깨지지 않도록 UTF-8 BOM)."""
from __future__ import annotations

import csv
import io

SIGNAL_COLS = [("at", "기록 시각"), ("name", "종목명"), ("ticker", "종목코드"), ("market", "시장"),
               ("rule", "조건"), ("detail", "판정 값"), ("bar_date", "봉 날짜"), ("source", "가격 출처"),
               ("fetched_at", "조회 시각"), ("stale", "이전 값 여부"), ("note", "비고")]
TRADE_COLS = [("opened_at", "진입 시각"), ("closed_at", "청산 시각"), ("name", "종목명"), ("ticker", "종목코드"),
              ("market", "시장"), ("status", "상태"), ("qty_bought", "산 수량"), ("avg_buy", "평균 매수가"),
              ("avg_sell", "평균 매도가"), ("pnl_krw", "손익(원, 비용 차감)"), ("return_pct", "수익률(%)"),
              ("costs_krw", "비용(원)"), ("days", "보유일"), ("stop", "손절가"), ("target", "목표가"),
              ("r_multiple", "R"), ("vs_plan", "계획 대비"), ("signal_rule", "연결된 신호"),
              ("entry_memo", "진입 메모"), ("exit_reason", "청산 이유"), ("followed", "규칙 준수"),
              ("lesson", "배운 점"), ("id", "거래 ID")]
ORDER_COLS = [("at", "시각"), ("side", "매수/매도"), ("name", "종목명"), ("ticker", "종목코드"), ("market", "시장"),
              ("qty", "수량"), ("price", "가격"), ("currency", "통화"), ("fx", "환율"), ("cost_local", "비용(현지 통화)"),
              ("stop", "손절가"), ("target", "목표가"), ("price_source", "가격 출처"), ("price_at", "가격 조회 시각"),
              ("via", "경로"), ("memo", "메모"), ("voided", "취소됨"), ("id", "기록 ID")]
REQUEST_COLS = [("created_at", "요청 시각"), ("status", "상태"), ("side", "매수/매도"), ("name", "종목명"),
                ("ticker", "종목코드"), ("market", "시장"), ("qty", "수량"), ("price", "가격"), ("currency", "통화"),
                ("stop", "손절가"), ("target", "목표가"), ("rr", "R:R"), ("approved_at", "승인 시각"),
                ("reason", "사유"), ("mode", "모드"), ("id", "요청 ID")]
SIDE = {"buy": "매수", "sell": "매도"}
STATUS = {"pending": "승인 대기", "filled_mock": "모의 체결", "rejected": "거절", "expired": "만료",
          "blocked": "차단", "cancelled": "취소"}


def to_csv(rows: list[dict], cols: list[tuple[str, str]]) -> bytes:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow([label for _, label in cols])
    for r in rows:
        w.writerow(["" if r.get(k) is None else _fmt(k, r.get(k)) for k, _ in cols])
    return ("﻿" + buf.getvalue()).encode("utf-8")


def _fmt(key: str, v):
    if key == "side":
        return SIDE.get(v, v)
    if key == "status":
        return STATUS.get(v, v)
    if isinstance(v, bool):
        return "예" if v else "아니오"
    return v


def flatten_requests(reqs: list[dict]) -> list[dict]:
    out = []
    for r in reqs:
        o = r.get("order", {})
        out.append({**{k: o.get(k) for k in ("side", "name", "ticker", "market", "qty", "price", "currency",
                                             "stop", "target")},
                    "rr": round(r["risk"]["rr"], 2) if r.get("risk") else None,
                    **{k: r.get(k) for k in ("created_at", "status", "approved_at", "reason", "mode", "id")}})
    return out
