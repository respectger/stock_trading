"""앱 실행: python run.py  (Windows는 start.bat 더블클릭)"""
import sys
from functools import partial

import uvicorn

from core.config import load_settings
from core.web import create_app
from domains.stock.routes import register as register_stock


def main() -> int:
    settings = load_settings()
    if not settings.pin_ok:
        print("[설정 필요] .env 파일의 APP_PIN 을 4자리 이상으로 정한 뒤 다시 실행하세요.")
        return 1
    app = create_app(settings, extensions=[partial(register_stock, background=True)])
    print(f"앱 주소: http://localhost:{settings.port}  (끄려면 Ctrl+C)")
    if settings.host not in ("127.0.0.1", "localhost"):
        print(f"[주의] APP_HOST={settings.host} 이라 같은 네트워크의 다른 기기에서도 접속을 시도할 수 있어요.")
    uvicorn.run(app, host=settings.host, port=settings.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
