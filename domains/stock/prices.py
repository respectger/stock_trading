"""가격 가져오기 + 캐시.

출처
- 국내: FinanceDataReader (일봉, 원천은 네이버 금융 차트). 장중에는 오늘 봉이 계속 바뀐다.
- 미국: yfinance (일봉, 원천은 Yahoo Finance). 장중에는 오늘 봉이 계속 바뀐다.
둘 다 무료 공개 경로라 실시간이 아니며 지연·일시 오류가 있을 수 있다.
가져온 값만 쓰고, 값이 없으면 추정하지 않고 오류로 표시한다.
"""
from __future__ import annotations

import inspect
import math
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Callable, Protocol

from core.store import Store
from domains.stock.market import KST

MIN_FORCE_SECONDS = 60
HISTORY_DAYS = 270  # 약 9개월: 2단계 신호(이동평균 60일, RSI, 거래량 평균)에 충분한 길이
SOURCES = {"KR": "FinanceDataReader (네이버 금융)", "US": "yfinance (Yahoo Finance)",
           "FX": "yfinance (Yahoo Finance, USD/KRW)", "IDX": "FinanceDataReader·yfinance (지수)"}
# 지수: 브리핑용. (화면 이름, 받는 곳, 받는 코드, 출처 표기)
INDEXES = {
    "KS11": ("코스피", "fdr", "KS11", "FinanceDataReader (KRX 지수)"),
    "KQ11": ("코스닥", "fdr", "KQ11", "FinanceDataReader (KRX 지수)"),
    "GSPC": ("S&P 500", "yf", "^GSPC", "yfinance (Yahoo Finance)"),
    "IXIC": ("나스닥 종합", "yf", "^IXIC", "yfinance (Yahoo Finance)"),
}
FX_KEY = ("USDKRW", "FX")  # 모의 주문 원화 환산용 환율

Bar = dict  # {"date": "YYYY-MM-DD", "open", "high", "low", "close", "volume"}


class Provider(Protocol):
    def bars(self, ticker: str, market: str) -> list[Bar]: ...
    def name(self, ticker: str, market: str) -> str | None: ...


def _clean(v) -> float | None:
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return None if math.isnan(f) or math.isinf(f) else f


def _text(v) -> str | None:
    """표의 글자 값. 비었거나 NaN이면 None (pandas NaN이 'nan' 글자로 새지 않게)."""
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    t = str(v).strip()
    return None if t.lower() in ("", "nan", "none", "-") else t


_SECTOR_KEY = ("industryname", "industrycodename", "upjongname", "sectorname", "wicsname", "industrytypename")


def _find_sector(obj, depth: int = 0) -> str | None:
    """JSON 안에서 업종 이름 키를 찾는다 (응답 모양이 조금 바뀌어도 견디게)."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str) and k.lower() in _SECTOR_KEY and v.strip():
                return v.strip()
        for v in obj.values():
            hit = _find_sector(v, depth + 1)
            if hit:
                return hit
    elif isinstance(obj, list):
        for v in obj[:50]:
            hit = _find_sector(v, depth + 1)
            if hit:
                return hit
    return None


def sec_user_agent() -> str | None:
    """SEC 요청 User-Agent (SEC는 연락처를 요구). .env SEC_CONTACT_EMAIL 우선, 없으면 SEC_USER_AGENT."""
    from core.config import get_secret
    email = get_secret("SEC_CONTACT_EMAIL").strip()
    if email and "@" in email and "example.com" not in email:
        return f"stock_trading-personal {email}"
    ua = get_secret("SEC_USER_AGENT").strip().strip('"')
    if ua and "@" in ua and "example.com" not in ua:
        return ua
    return None


def _dart_error(r) -> str:
    try:
        b = r.json()
        return f"DART 응답 {b.get('status')}: {str(b.get('message'))[:80]}"
    except Exception:
        return "DART 고유번호 파일을 받지 못했어요"


def _naver_kr_by_marcap(pages: int = 2) -> dict[str, float]:
    """네이버 증권 모바일 시가총액 순위 (코스피·코스닥 각 pages×100종목). {종목코드: 시가총액 또는 순위 점수}."""
    import requests
    out: dict[str, float] = {}
    for mkt in ("KOSPI", "KOSDAQ"):
        for page in range(1, pages + 1):
            r = requests.get(f"https://m.stock.naver.com/api/stocks/marketValue/{mkt}",
                             params={"page": page, "pageSize": 100}, timeout=8, headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            body = r.json()
            items = body.get("stocks") if isinstance(body, dict) else body
            if not isinstance(items, list):
                items = next((v for v in (body.values() if isinstance(body, dict) else []) if isinstance(v, list)), [])
            for i, it in enumerate(items):
                code = str(it.get("itemCode") or it.get("code") or it.get("symbolCode") or "")
                if not code:
                    continue
                mv = _clean(str(it.get("marketValue") or "").replace(",", ""))
                # 시가총액 글자를 못 읽으면 순위로 대신 (정렬에만 쓰고 화면 수치로는 쓰지 않음)
                out[code] = mv if mv else float(10_000 - (page - 1) * 100 - i)
    return out


def _find_key(obj, key: str, depth: int = 0):
    """JSON 안에서 key(소문자 비교)의 첫 문자열/숫자 값을 찾는다."""
    if depth > 6:
        return None
    if isinstance(obj, dict):
        for k, v in obj.items():
            if k.lower() == key and isinstance(v, (str, int)) and str(v).strip():
                return str(v).strip()
        for v in obj.values():
            hit = _find_key(v, key, depth + 1)
            if hit:
                return hit
    elif isinstance(obj, list):
        for v in obj[:50]:
            hit = _find_key(v, key, depth + 1)
            if hit:
                return hit
    return None


def _naver_industry_name(code: str) -> str | None:
    """네이버 업종 번호 → 업종 이름 (모바일 업종 API, 안 되면 업종 페이지 제목)."""
    import re
    import requests
    h = {"User-Agent": "Mozilla/5.0"}
    try:
        r = requests.get(f"https://m.stock.naver.com/api/stocks/industry/{code}", params={"page": 1, "pageSize": 1},
                         timeout=8, headers=h)
        if r.ok:
            body = r.json()
            g = body.get("groupInfo") if isinstance(body, dict) else None
            name = (g or {}).get("name") if isinstance(g, dict) else None
            if isinstance(name, str) and name.strip():
                return name.strip()
    except Exception:
        pass
    try:
        r = requests.get("https://finance.naver.com/sise/sise_group_detail.naver",
                         params={"type": "upjong", "no": code}, timeout=8, headers=h)
        if r.ok:
            raw = r.content
            html = raw.decode("euc-kr", errors="replace") if b"euc-kr" in raw[:2000].lower() else raw.decode("utf-8", errors="replace")
            m = re.search(r"<title>\s*([^<:|]+?)\s*[:|]", html)
            if m and "네이버" not in m.group(1):
                return m.group(1).strip()
    except Exception:
        pass
    return None


def _naver_sector(ticker: str) -> dict | None:
    """네이버 증권 업종 (모바일 종목 API → 종목 페이지 순서로 시도)."""
    import re
    import requests
    h = {"User-Agent": "Mozilla/5.0"}
    code = None
    for path in ("integration", "basic"):
        try:
            r = requests.get(f"https://m.stock.naver.com/api/stock/{ticker}/{path}", timeout=8, headers=h)
            if r.ok:
                body = r.json()
                hit = _find_sector(body)
                if hit:
                    return {"sector": hit, "industry": None, "source": "네이버 증권 업종"}
                code = code or _find_key(body, "industrycode")
        except Exception:
            pass
    if code:
        name = _naver_industry_name(str(code))
        # 이름을 못 찾아도 업종 번호 자체는 네이버가 준 값이라 같은 업종 묶기에는 쓸 수 있다
        return {"sector": name or f"네이버 업종 {code}", "industry": None, "industry_code": str(code),
                "source": "네이버 증권 업종"}
    r = requests.get("https://finance.naver.com/item/main.naver", params={"code": ticker}, timeout=8, headers=h)
    r.raise_for_status()
    html = r.content.decode("utf-8", errors="replace")
    m = re.search(r"type=upjong&(?:amp;)?no=(\d+)[^>]*>\s*([^<]+?)\s*<", html)
    if m:
        return {"sector": m.group(2).strip(), "industry": None, "source": "네이버 증권 업종"}
    m = re.search(r'"(?:industryName|upjongName|industryCodeName)"\s*:\s*"([^"]+)"', html)
    return {"sector": m.group(1), "industry": None, "source": "네이버 증권 업종"} if m else None


def _frame_to_bars(df) -> list[Bar]:
    bars: list[Bar] = []
    if df is None or len(df) == 0:
        return bars
    for idx, row in df.iterrows():
        close = _clean(row.get("Close"))
        if close is None or close <= 0:
            continue  # 값이 비어 있는 봉은 버린다 (추정해서 채우지 않음)
        d = idx.date() if hasattr(idx, "date") else date.fromisoformat(str(idx)[:10])
        bars.append({
            "date": d.isoformat(),
            "open": _clean(row.get("Open")),
            "high": _clean(row.get("High")),
            "low": _clean(row.get("Low")),
            "close": close,
            "volume": _clean(row.get("Volume")),
        })
    return bars


class PublicProvider:
    """실제 인터넷에서 가져오는 기본 제공자. 라이브러리는 쓸 때만 불러온다."""

    def __init__(self, cache: Store):
        self.cache = cache
        self._listing_lock = threading.Lock()

    def bars(self, ticker: str, market: str, days: int = HISTORY_DAYS) -> list[Bar]:
        start = (datetime.now(KST).date() - timedelta(days=days)).isoformat()
        if market == "KR":
            import FinanceDataReader as fdr
            df = fdr.DataReader(ticker, start)
        elif market == "FX":
            import yfinance as yf
            df = yf.Ticker("KRW=X").history(start=start, interval="1d", auto_adjust=False)
        elif market == "IDX":
            _, how, code, _ = INDEXES[ticker]
            if how == "fdr":
                import FinanceDataReader as fdr
                df = fdr.DataReader(code, start)
            else:
                import yfinance as yf
                df = yf.Ticker(code).history(start=start, interval="1d", auto_adjust=False)
        else:
            import yfinance as yf
            df = yf.Ticker(ticker).history(start=start, interval="1d", auto_adjust=False)
        return _frame_to_bars(df)

    def name(self, ticker: str, market: str) -> str | None:
        if market == "KR":
            try:
                hit = self._kr_names().get(ticker)
            except Exception:          # KRX 목록 서버가 막히는 때가 있음 (Access Denied)
                hit = None
            return hit or self._naver_name(ticker)
        import yfinance as yf
        info = yf.Ticker(ticker).get_info() or {}
        return info.get("shortName") or info.get("longName")

    def _kr_names(self) -> dict[str, str]:
        # 국내 종목명 목록은 하루 한 번만 받아 캐시한다.
        with self._listing_lock:
            today = datetime.now(KST).date().isoformat()
            cached = self.cache.read("krx_names", None)
            if cached and cached.get("date") == today:
                return cached["names"]
            import FinanceDataReader as fdr
            try:
                df = fdr.StockListing("KRX")
            except Exception:
                if cached:                 # 오늘 못 받으면 이전 목록이라도 쓴다
                    return cached["names"]
                raise
            names = {str(r["Code"]): str(r["Name"]) for _, r in df.iterrows()}
            self.cache.write("krx_names", {"date": today, "names": names})
            return names

    def universe(self, market: str) -> dict:
        """스크리닝용 종목 목록 (하루 한 번 캐시). {"rows": [{ticker,name,close,amount,dept}], "source", "date"}

        국내: KRX 전체 상장 목록의 마지막 거래일 종가·거래대금 (FinanceDataReader StockListing).
        미국: S&P 500 구성 종목 + 최근 1개월 일봉 한 번에 받아 20일 평균 거래대금 (yfinance download).
        """
        with self._listing_lock:
            today = datetime.now(KST).date().isoformat()
            key = f"universe_{market}"
            cached = self.cache.read(key, None)
            # 예전 국내 목록에는 시가총액이 없어서 다시 받는다
            old_kr = market == "KR" and cached and cached.get("rows") and "marcap" not in cached["rows"][0]
            if cached and cached.get("date") == today and not old_kr:
                return cached
            try:
                out = self._kr_universe() if market == "KR" else self._us_universe()
            except Exception:
                if cached:                 # 오늘 못 받으면 이전 목록이라도 쓴다 (날짜 표시)
                    return {**cached, "stale": True}
                raise
            out = {**out, "date": today, "fetched_at": datetime.now(KST).isoformat(timespec="seconds")}
            rows = out.get("rows") or []
            missing = sum(1 for r in rows if r.get("amount") is None) / max(1, len(rows))
            if missing > 0.5:
                # 장중엔 거래대금이 비어 오기도 한다: 좋은 이전 목록이 있으면 그걸 쓰고, 덮어쓰지 않는다
                if cached and not cached.get("partial"):
                    return {**cached, "stale": True}
                if market == "KR":
                    try:
                        top = _naver_kr_by_marcap()
                    except Exception:
                        top = {}
                    if top:
                        # KRX 목록의 이름·소속부(관리종목 판별)는 그대로 두고 시가총액만 네이버 값으로 채운다
                        for r in rows:
                            if r["ticker"] in top and r.get("marcap") is None:
                                r["marcap"] = top[r["ticker"]]
                        return {**out, "partial": True, "source": out["source"] +
                                " · 장중이라 거래대금 비어 있음 → 네이버 증권 시가총액 순으로 대신 고름"}
                return {**out, "partial": True,
                        "source": out["source"] + " · 거래대금 비어 있음(장중) → 시가총액 순으로 대신 고름"}
            self.cache.write(key, out)
            return out

    def sectors(self, market: str) -> dict:
        """종목별 섹터 표 (하루 한 번 캐시). 국내 KRX 업종, 미국 S&P 500 GICS."""
        with self._listing_lock:
            today = datetime.now(KST).date().isoformat()
            key = f"sectors_{market}"
            cached = self.cache.read(key, None)
            if cached and cached.get("date") == today:
                return cached["table"]
            import FinanceDataReader as fdr
            try:
                if market == "KR":
                    df = fdr.StockListing("KRX-DESC")
                    table = {str(r["Code"]): {"sector": _text(r.get("Sector")), "industry": _text(r.get("Industry"))}
                             for _, r in df.iterrows()}
                else:
                    df = fdr.StockListing("S&P500")
                    fix = {"BRKB": "BRK-B", "BFB": "BF-B"}
                    table = {fix.get(str(r["Symbol"]), str(r["Symbol"]).replace(".", "-")):
                             {"sector": _text(r.get("Sector")), "industry": _text(r.get("Industry"))}
                             for _, r in df.iterrows()}
            except Exception:
                if cached:
                    return cached["table"]
                raise
            self.cache.write(key, {"date": today, "table": table})
            return table

    # ---- 공시·실적 일정 (DART / SEC EDGAR). 키·연락처는 .env 에서만 읽고 출력하지 않는다 ----
    def _dart_corp_code(self, ticker: str, key: str) -> str | None:
        """종목코드 → DART 고유번호. 전체 표(zip)를 7일에 한 번 받아 상장사만 저장."""
        with self._listing_lock:
            cached = self.cache.read("dart_corp_codes", None)
            fresh = cached and time.time() - cached.get("ts", 0) < 7 * 86400
            if not fresh:
                import io
                import zipfile
                import xml.etree.ElementTree as ET
                import requests
                r = requests.get("https://opendart.fss.or.kr/api/corpCode.xml", params={"crtfc_key": key}, timeout=30)
                r.raise_for_status()
                if not r.content.startswith(b"PK"):
                    raise ValueError(_dart_error(r))
                with zipfile.ZipFile(io.BytesIO(r.content)) as z:
                    root = ET.fromstring(z.read(z.namelist()[0]))
                table = {}
                for el in root.iter("list"):
                    sc = (el.findtext("stock_code") or "").strip()
                    if sc:
                        table[sc] = (el.findtext("corp_code") or "").strip()
                cached = {"ts": time.time(), "table": table}
                self.cache.write("dart_corp_codes", cached)
            return cached["table"].get(ticker)

    def _sec_cik(self, ticker: str, ua: str) -> str | None:
        with self._listing_lock:
            cached = self.cache.read("sec_tickers", None)
            if not cached or time.time() - cached.get("ts", 0) > 7 * 86400:
                import requests
                r = requests.get("https://www.sec.gov/files/company_tickers.json", timeout=15,
                                 headers={"User-Agent": ua})
                r.raise_for_status()
                table = {str(v["ticker"]).upper().replace(".", "-"): str(v["cik_str"]) for v in r.json().values()}
                cached = {"ts": time.time(), "table": table}
                self.cache.write("sec_tickers", cached)
            return cached["table"].get(ticker.upper())

    def disclosures(self, ticker: str, market: str, days: int = 90) -> dict:
        """최근 공시 목록 (공통 모양). 키가 없으면 KeyError('키 없음 ...')."""
        import requests
        from core.config import get_secret
        from domains.stock import disclosures as ds
        if market == "KR":
            key = get_secret("DART_API_KEY")
            if not key:
                raise KeyError("DART_API_KEY 없음 (.env에 넣으면 켜져요)")
            try:
                return self._dart_list(ticker, key, days)
            except requests.RequestException as exc:
                # 오류 문장에 요청 주소(키 포함)가 들어가므로 종류만 남긴다
                code = getattr(getattr(exc, "response", None), "status_code", None)
                raise ValueError(f"DART 연결 실패 ({type(exc).__name__}{f' HTTP {code}' if code else ''})") from None
        return self._sec_list(ticker, days)

    def _dart_list(self, ticker: str, key: str, days: int) -> dict:
        import requests
        from domains.stock import disclosures as ds
        corp = self._dart_corp_code(ticker, key)
        if not corp:
            return {"items": [], "source": ds.SOURCE["KR"], "note": "DART 고유번호를 찾지 못했어요"}
        today = datetime.now(KST).date()
        r = requests.get("https://opendart.fss.or.kr/api/list.json", timeout=15, params={
            "crtfc_key": key, "corp_code": corp, "bgn_de": (today - timedelta(days=days)).strftime("%Y%m%d"),
            "end_de": today.strftime("%Y%m%d"), "page_count": 100})
        r.raise_for_status()
        body = r.json()
        if body.get("status") == "013":           # 조회된 데이터 없음
            return {"items": [], "source": ds.SOURCE["KR"]}
        if body.get("status") != "000":
            raise ValueError(f"DART 응답 {body.get('status')}: {str(body.get('message'))[:80]}")
        return {"items": ds.normalize_kr(body.get("list") or []), "source": ds.SOURCE["KR"]}

    def _sec_list(self, ticker: str, days: int) -> dict:
        import requests
        from domains.stock import disclosures as ds
        ua = sec_user_agent()
        if not ua:
            raise KeyError("SEC_CONTACT_EMAIL 없음 (.env에 넣으면 켜져요)")
        cik = self._sec_cik(ticker, ua)
        if not cik:
            return {"items": [], "source": ds.SOURCE["US"], "note": "SEC CIK를 찾지 못했어요"}
        r = requests.get(f"https://data.sec.gov/submissions/CIK{int(cik):010d}.json", timeout=15,
                         headers={"User-Agent": ua})
        r.raise_for_status()
        since = (datetime.now(KST).date() - timedelta(days=days)).isoformat()
        items = [x for x in ds.normalize_us(r.json(), cik) if x["date"] >= since]
        return {"items": items, "source": ds.SOURCE["US"]}

    def fundamentals(self, ticker: str, market: str) -> dict:
        """재무 요약 원자료. 국내 DART(키 필요) + KRX 시가총액, 미국 yfinance 종목 정보."""
        from domains.stock import fundamentals as fd
        if market == "US":
            import yfinance as yf
            info = yf.Ticker(ticker).get_info() or {}
            if not info:
                raise ValueError("yfinance 종목 정보가 비어 있어요")
            return {"summary": fd.summarize_us(info), "period": "최근 12개월·최근 분기 (yfinance 기준)",
                    "source": fd.SOURCE["US"]}
        import requests
        from core.config import get_secret
        key = get_secret("DART_API_KEY")
        if not key:
            raise KeyError("DART_API_KEY 없음 (.env에 넣으면 켜져요)")
        try:
            return self._dart_fundamentals(ticker, key)
        except requests.RequestException as exc:
            code = getattr(getattr(exc, "response", None), "status_code", None)
            raise ValueError(f"DART 연결 실패 ({type(exc).__name__}{f' HTTP {code}' if code else ''})") from None

    def _dart_fundamentals(self, ticker: str, key: str) -> dict:
        import requests
        from domains.stock import fundamentals as fd
        corp = self._dart_corp_code(ticker, key)
        if not corp:
            raise ValueError("DART 고유번호를 찾지 못했어요")

        def get(year: int, code: str):
            r = requests.get("https://opendart.fss.or.kr/api/fnlttSinglAcnt.json", timeout=15, params={
                "crtfc_key": key, "corp_code": corp, "bsns_year": str(year), "reprt_code": code})
            r.raise_for_status()
            b = r.json()
            if b.get("status") == "013":
                return None
            if b.get("status") != "000":
                raise ValueError(f"DART 응답 {b.get('status')}: {str(b.get('message'))[:80]}")
            return fd.parse_dart(b.get("list") or [])

        y = datetime.now(KST).year
        annual = alabel = None
        for yr in (y - 1, y - 2):
            annual = get(yr, "11011")
            if annual:
                alabel = f"{yr} 사업보고서 ({annual['fs']})"
                break
        quarter = qlabel = None
        for yr, code in ((y, "11014"), (y, "11012"), (y, "11013"), (y - 1, "11014")):
            quarter = get(yr, code)
            if quarter:
                qlabel = f"{yr} {fd.REPORTS[code]} ({quarter['fs']})"
                break
        if not annual and not quarter:
            raise ValueError("DART 재무 데이터가 없어요")
        marcap = None
        try:
            row = next((r for r in self.universe("KR")["rows"] if r["ticker"] == ticker), None)
            marcap = (row or {}).get("marcap")
        except Exception:
            marcap = None
        return {"summary": fd.summarize_kr(annual, quarter, marcap),
                "period": " / ".join(x for x in (alabel, qlabel) if x),
                "source": fd.SOURCE["KR"] + ("" if marcap else " (시가총액 확인 불가 → PER·PBR 없음)")}

    @staticmethod
    def earnings_date(ticker: str, market: str) -> str | None:
        """다음 실적 발표 예정일. 미국만 (yfinance 일정, 보조 출처). 국내는 공개 일정 출처가 없어 None."""
        if market != "US":
            return None
        import yfinance as yf
        cal = yf.Ticker(ticker).calendar
        ds_ = (cal or {}).get("Earnings Date") if isinstance(cal, dict) else None
        if not ds_:
            return None
        first = ds_[0] if isinstance(ds_, (list, tuple)) else ds_
        return str(first)[:10]

    @staticmethod
    def macro_series(series_id: str, days: int = 120) -> tuple[list[tuple[str, float]], str]:
        """(관측값, 출처). FRED 공개 CSV(키 없음) 먼저, 안 되면 yfinance 대체 종목(있는 지표만)."""
        import requests
        from domains.stock import macro as mc
        start = (datetime.now(KST).date() - timedelta(days=days)).isoformat()
        try:
            r = requests.get("https://fred.stlouisfed.org/graph/fredgraph.csv", params={"id": series_id, "cosd": start},
                             timeout=(5, 10), headers={"User-Agent": "Mozilla/5.0"})
            r.raise_for_status()
            obs = mc.parse_csv(r.text)
            if obs:
                return obs, mc.SOURCE
            err: Exception = ValueError("FRED 빈 응답")
        except Exception as exc:
            err = exc
        alt = mc.YF_FALLBACK.get(series_id)
        if not alt:
            raise err
        import yfinance as yf
        df = yf.Ticker(alt).history(start=start, interval="1d", auto_adjust=False)
        obs = [(idx.date().isoformat(), float(v)) for idx, v in zip(df.index, df["Close"]) if v == v]
        if not obs:
            raise err
        return obs, f"yfinance {alt} (FRED 대신, 보조 출처)"

    def flows(self, ticker: str, market: str) -> list[dict]:
        """국내 종목 투자자별 일별 순매수 원본 행 (네이버 증권 모바일). 미국은 빈 목록."""
        if market != "KR":
            return []
        import requests
        r = requests.get(f"https://m.stock.naver.com/api/stock/{ticker}/trend", params={"pageSize": 30}, timeout=8,
                         headers={"User-Agent": "Mozilla/5.0"})
        r.raise_for_status()
        data = r.json()
        if isinstance(data, dict):     # 응답 모양이 바뀌어도 목록을 찾아 본다
            data = next((v for v in data.values() if isinstance(v, list)), [])
        return data if isinstance(data, list) else []

    @staticmethod
    def sector_one(ticker: str, market: str) -> dict | None:
        """한 종목 섹터. 국내: 네이버 금융 종목 페이지의 업종, 미국: yfinance 종목 정보."""
        if market == "KR":
            return _naver_sector(ticker)
        import yfinance as yf
        info = yf.Ticker(ticker).get_info() or {}
        if not info.get("sector"):
            return None
        return {"sector": info.get("sector"), "industry": info.get("industry"), "source": "yfinance 종목 정보"}

    @staticmethod
    def _kr_universe() -> dict:
        import FinanceDataReader as fdr
        df = fdr.StockListing("KRX")
        rows = []
        for _, r in df.iterrows():
            rows.append({"ticker": str(r.get("Code")), "name": str(r.get("Name")),
                         "close": _clean(r.get("Close")), "amount": _clean(r.get("Amount")),
                         "dept": str(r.get("Dept") or ""), "segment": str(r.get("Market") or ""),
                         "marcap": _clean(r.get("Marcap"))})
        return {"rows": rows, "source": "FinanceDataReader StockListing('KRX') (KRX 상장 목록, 마지막 거래일 기준)"}

    @staticmethod
    def _us_universe() -> dict:
        import FinanceDataReader as fdr
        import yfinance as yf
        lst = fdr.StockListing("S&P500")
        # 목록에 점 없이 오는 클래스 주식(BRKB, BFB)은 yfinance 형식(BRK-B, BF-B)으로 바꾼다
        fix = {"BRKB": "BRK-B", "BFB": "BF-B"}
        names = {fix.get(str(s), str(s).replace(".", "-")): str(n) for s, n in zip(lst["Symbol"], lst["Name"])}
        df = yf.download(list(names), period="1mo", interval="1d", auto_adjust=False,
                         progress=False, threads=True, group_by="column")
        closes, vols = df["Close"], df["Volume"]
        rows = []
        for t, n in names.items():
            c = closes[t].dropna() if t in closes else None
            v = vols[t].dropna() if t in vols else None
            if c is None or v is None or len(c) == 0:
                rows.append({"ticker": t, "name": n, "close": None, "amount": None})
                continue
            amt = (c * v).dropna().tail(20)
            rows.append({"ticker": t, "name": n, "close": _clean(c.iloc[-1]),
                         "amount": _clean(amt.mean()) if len(amt) else None})
        return {"rows": rows, "source": "FinanceDataReader S&P 500 구성 종목 + yfinance 최근 1개월 일봉 (20일 평균 거래대금)"}

    @staticmethod
    def _naver_name(ticker: str) -> str | None:
        """KRX 목록을 못 받을 때 대신 쓰는 네이버 증권 종목 정보 (이름만)."""
        try:
            import requests
            r = requests.get(f"https://m.stock.naver.com/api/stock/{ticker}/basic", timeout=5,
                             headers={"User-Agent": "Mozilla/5.0"})
            if r.ok:
                name = (r.json() or {}).get("stockName")
                return str(name) if name else None
        except Exception:
            pass
        return None


def quote_from_bars(bars: list[Bar]) -> dict | None:
    """마지막 봉과 그 전 봉으로 현재가·등락을 계산한다."""
    if not bars:
        return None
    last = bars[-1]
    prev = bars[-2]["close"] if len(bars) >= 2 else None
    change = last["close"] - prev if prev else None
    pct = (change / prev * 100) if prev else None
    return {
        "price": last["close"],
        "prev_close": prev,
        "change": change,
        "change_pct": pct,
        "bar_date": last["date"],
        "volume": last["volume"],
    }


def overlay_live(res: dict, hit: dict, market: str) -> dict:
    """공개 시세 결과의 현재가를 토스 현재가로 바꾼다. 전일 종가는 일봉에서 가져온다.

    토스 시각의 (시장 현지) 날짜보다 마지막 일봉 날짜가 같거나 늦으면 그 봉은 '오늘 봉'이므로 그 전 봉이 전일 종가.
    """
    q = dict(res["quote"] or {})
    bars_last = q.get("bar_date")
    live_day = None
    at = hit.get("at")
    if at:
        try:
            dt = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
            if dt.tzinfo is not None:
                from domains.stock.market import MARKETS
                dt = dt.astimezone(MARKETS[market]["tz"])
            live_day = dt.date().isoformat()
        except ValueError:
            live_day = None
    prev = q.get("prev_close")
    if live_day and bars_last and bars_last < live_day:
        prev = q.get("price")                 # 오늘 봉이 아직 없음 → 마지막 봉 종가가 전일 종가
    price = hit["price"]
    # 국내는 하루 가격제한폭이 ±30%: 그보다 크게 다르면 일봉과 맞지 않는 값이라 쓰지 않는다 (추정하지 않음).
    if market == "KR" and prev and abs(price / prev - 1) > 0.305:
        return {**res, "live_mismatch": True}
    q.update({"price": price, "prev_close": prev,
              "change": (price - prev) if prev else None,
              "change_pct": ((price - prev) / prev * 100) if prev else None,
              "live_at": at, "live_day": live_day})
    return {**res, "quote": q, "price_source": "토스증권 Open API", "price_fetched_at": hit.get("fetched_at")}


class PriceService:
    """캐시를 거쳐 가격을 준다. 캐시가 유효하면 인터넷에 다시 묻지 않는다."""

    def __init__(self, provider: Provider, cache: Store, ttl_seconds: Callable[[], float],
                 clock: Callable[[], float] = time.time):
        self.provider = provider
        self.cache = cache
        self.ttl_seconds = ttl_seconds
        self.clock = clock
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()
        self.live = None   # 토스 현재가 (toss_live.TossLive). 없거나 실패하면 공개 시세만 쓴다.

    @staticmethod
    def _key(ticker: str, market: str) -> str:
        return f"price_{market}_{ticker}"

    def _lock_for(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())

    def get(self, ticker: str, market: str, force: bool = False) -> dict:
        res = self._get_public(ticker, market, force)
        if self.live is not None and res.get("ok") and market in ("KR", "US"):
            try:
                hit = self.live.price(ticker, market)
            except Exception:
                hit = None
            if hit:
                res = overlay_live(res, hit, market)
        return res

    def _get_public(self, ticker: str, market: str, force: bool = False) -> dict:
        key = self._key(ticker, market)
        with self._lock_for(key):
            cached = self.cache.read(key, None)
            age = self.clock() - cached["fetched_ts"] if cached else None
            fresh = age is not None and age < self.ttl_seconds()
            # 수동 새로고침도 같은 종목은 1분에 한 번까지만 실제로 요청한다.
            if fresh and (not force or age < MIN_FORCE_SECONDS):
                return self._result(cached, stale=False, error=None)
            try:
                bars = self.provider.bars(ticker, market)
                if not bars:
                    raise ValueError("받은 가격 데이터가 비어 있어요 (종목코드 확인).")
            except Exception as exc:  # 인터넷·출처 오류: 이전 값이 있으면 '오래된 값'으로 표시
                msg = str(exc).strip().splitlines()[0][:160] if str(exc).strip() else type(exc).__name__
                if cached:
                    return self._result(cached, stale=True, error=msg)
                return {"ok": False, "error": msg, "source": SOURCES[market]}
            now = self.clock()
            entry = {
                "bars": bars,
                "fetched_ts": now,
                "fetched_at": datetime.fromtimestamp(now, KST).isoformat(timespec="seconds"),
                "source": SOURCES[market],
            }
            self.cache.write(key, entry)
            return self._result(entry, stale=False, error=None)

    @staticmethod
    def _result(entry: dict, stale: bool, error: str | None) -> dict:
        return {
            "ok": True,
            "quote": quote_from_bars(entry["bars"]),
            "source": entry["source"],
            "fetched_at": entry["fetched_at"],
            "stale": stale,
            "error": error,
        }

    def public_bars(self, ticker: str, market: str) -> tuple[list[Bar], dict]:
        """공개 시세 일봉만 (토스 현재가를 묻지 않음: 많은 종목을 훑을 때 호출 한도 보호)."""
        res = self._get_public(ticker, market)
        cached = self.cache.read(self._key(ticker, market), None) if res.get("ok") else None
        return (cached["bars"] if cached else []), res

    def bars(self, ticker: str, market: str) -> list[Bar]:
        self.get(ticker, market)
        cached = self.cache.read(self._key(ticker, market), None)
        return cached["bars"] if cached else []

    def history(self, ticker: str, market: str, years: int) -> dict:
        """백테스트용 긴 일봉. 하루 한 번만 받아 캐시한다. {"bars", "source", "fetched_at"}"""
        key = f"hist_{market}_{ticker}_{years}y"
        with self._lock_for(key):
            today = datetime.fromtimestamp(self.clock(), KST).date().isoformat()
            cached = self.cache.read(key, None)
            if cached and cached["fetched_at"][:10] == today:
                return cached
            try:
                if "days" in inspect.signature(self.provider.bars).parameters:
                    bars = self.provider.bars(ticker, market, days=int(years * 365.25) + 10)
                else:                      # 기간을 못 받는 제공자 (테스트용 등)
                    bars = self.provider.bars(ticker, market)
                if not bars:
                    raise ValueError("받은 과거 데이터가 비어 있어요 (종목코드 확인).")
            except Exception as exc:
                if cached:
                    return {**cached, "stale": True}
                msg = str(exc).strip().splitlines()[0][:160] if str(exc).strip() else type(exc).__name__
                raise ValueError(f"과거 데이터를 가져오지 못했어요: {msg}")
            now = self.clock()
            entry = {"bars": bars, "source": SOURCES[market], "stale": False,
                     "fetched_at": datetime.fromtimestamp(now, KST).isoformat(timespec="seconds")}
            self.cache.write(key, entry)
            return entry

    def get_many(self, items: list[tuple[str, str]], force: bool = False) -> dict[tuple[str, str], dict]:
        if self.live is not None and items:
            try:
                self.live.prefetch(items, force=force)     # 토스는 여러 종목을 한 번에 묻는다
            except Exception:
                pass
        # 동시에 최대 4개만 요청해서 출처에 부담을 주지 않는다.
        with ThreadPoolExecutor(max_workers=4) as pool:
            futures = {it: pool.submit(self.get, it[0], it[1], force) for it in items}
            return {it: f.result() for it, f in futures.items()}
