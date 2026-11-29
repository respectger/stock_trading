"""웹 서버. 화면 파일을 내보내고 /api/* 요청은 PIN 로그인 후에만 받는다."""
from __future__ import annotations

from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from core.auth import COOKIE_NAME, SESSION_DAYS, PinAuth
from core.config import ROOT, Settings
from core.store import Store

STATIC_DIR = ROOT / "web" / "static"
KST = ZoneInfo("Asia/Seoul")
VERSION = "0.4.0"

# 로그인 없이 열 수 있는 API
PUBLIC_API = {"/api/health", "/api/login", "/api/logout", "/api/session"}


class LoginBody(BaseModel):
    pin: str


def create_app(settings: Settings, extensions=()) -> FastAPI:
    """extensions: 도메인 모듈의 register(app) 함수들. 공통 틀은 도메인을 모른다."""
    if not settings.pin_ok:
        raise RuntimeError(".env 의 APP_PIN 을 4자리 이상으로 설정하세요.")

    app = FastAPI(title="Stock Trading MVP", version=VERSION, docs_url=None, redoc_url=None)
    app.state.settings = settings
    app.state.store = Store(settings.data_dir)
    auth = PinAuth(settings.app_pin, Path(settings.data_dir) / "session_secret.bin")
    app.state.auth = auth

    @app.middleware("http")
    async def require_login(request: Request, call_next):
        path = request.url.path
        if path.startswith("/api/") and path not in PUBLIC_API:
            if not auth.verify_token(request.cookies.get(COOKIE_NAME)):
                return JSONResponse({"detail": "로그인이 필요합니다."}, status_code=401)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "no-referrer")
        return response

    @app.get("/api/health")
    def health():
        return {"ok": True, "version": VERSION, "time": datetime.now(KST).isoformat(timespec="seconds")}

    @app.get("/api/session")
    def session(request: Request):
        return {"logged_in": auth.verify_token(request.cookies.get(COOKIE_NAME))}

    @app.post("/api/login")
    def login(body: LoginBody, request: Request):
        wait = auth.locked_seconds()
        if wait:
            return JSONResponse({"detail": f"너무 많이 틀렸어요. {wait}초 후에 다시 시도하세요."}, status_code=429)
        if not auth.check_pin(body.pin):
            wait = auth.locked_seconds()
            msg = f"너무 많이 틀렸어요. {wait}초 후에 다시 시도하세요." if wait else "PIN이 맞지 않아요."
            return JSONResponse({"detail": msg}, status_code=429 if wait else 401)
        resp = JSONResponse({"ok": True})
        resp.set_cookie(
            COOKIE_NAME,
            auth.make_token(),
            max_age=SESSION_DAYS * 86400,
            httponly=True,
            samesite="strict",
            secure=request.url.scheme == "https",
        )
        return resp

    @app.post("/api/logout")
    def logout():
        resp = JSONResponse({"ok": True})
        resp.delete_cookie(COOKIE_NAME)
        return resp

    @app.get("/api/settings")
    def get_settings():
        # 화면에 보여줄 설정만. PIN 같은 비밀 값은 절대 내보내지 않는다.
        saved = app.state.store.read("app_settings", {}) or {}
        return {
            "refresh_minutes": saved.get("refresh_minutes", 3),
            "mock_capital_krw": saved.get("mock_capital_krw", 10_000_000),
            "fee_pct_kr": saved.get("fee_pct_kr", 0.0),
            "tax_pct_kr_sell": saved.get("tax_pct_kr_sell", 0.0),
            "fee_pct_us": saved.get("fee_pct_us", 0.0),
        }

    for register in extensions:
        register(app)

    # 화면 파일 (index.html, js, css, PWA 파일)
    @app.get("/")
    def index():
        return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})

    @app.get("/sw.js")
    def service_worker():
        # 서비스 워커는 최상위 경로에서 내보내야 앱 전체에 적용된다.
        return FileResponse(STATIC_DIR / "sw.js", media_type="text/javascript",
                            headers={"Cache-Control": "no-cache"})

    app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
    return app
