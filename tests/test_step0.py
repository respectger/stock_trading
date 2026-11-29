"""0단계 테스트: 설정, 저장소, PIN 로그인, 화면 파일. 네트워크 없이 돈다."""
import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.store import Store
from core.web import create_app
from domains.stock.routes import register


@pytest.fixture
def client(tmp_path, monkeypatch):
    for k in ("APP_PIN", "APP_HOST", "APP_PORT"):
        monkeypatch.delenv(k, raising=False)
    env = tmp_path / ".env"
    env.write_text('APP_PIN="2468"\nAPP_PORT=8123\n', encoding="utf-8")
    settings = load_settings(env_path=env, data_dir=tmp_path / "app")
    return TestClient(create_app(settings, extensions=[lambda app: register(app, provider=object(), cache_dir=tmp_path / 'cache', journal_dir=tmp_path / 'journal', orders_dir=tmp_path / 'orders')]))


def test_settings_from_env_file(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    env = tmp_path / ".env"
    env.write_text("# 주석\nAPP_PIN='1234'\n", encoding="utf-8")
    s = load_settings(env_path=env, data_dir=tmp_path)
    assert s.app_pin == "1234" and s.host == "127.0.0.1" and s.port == 8000


def test_app_refuses_without_pin(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    s = load_settings(env_path=tmp_path / "none.env", data_dir=tmp_path)
    with pytest.raises(RuntimeError):
        create_app(s)


def test_store_roundtrip_and_name_check(tmp_path):
    store = Store(tmp_path)
    assert store.read("watchlist", []) == []
    store.write("watchlist", [{"ticker": "005930", "name": "삼성전자"}])
    assert store.read("watchlist")[0]["name"] == "삼성전자"
    with pytest.raises(ValueError):
        store.write("../escape", 1)


def test_api_requires_login(client):
    assert client.get("/api/health").status_code == 200
    assert client.get("/api/settings").status_code == 401
    assert client.get("/api/watchlist").status_code == 401


def test_login_flow(client):
    assert client.post("/api/login", json={"pin": "0000"}).status_code == 401
    assert client.get("/api/session").json() == {"logged_in": False}
    assert client.post("/api/login", json={"pin": "2468"}).status_code == 200
    assert client.get("/api/session").json() == {"logged_in": True}
    s = client.get("/api/settings").json()
    assert s["refresh_minutes"] == 3 and s["mock_capital_krw"] == 10_000_000 and s["fee_pct_kr"] == 0.0
    assert "2468" not in client.get("/api/settings").text
    client.post("/api/logout")
    assert client.get("/api/settings").status_code == 401


def test_lockout_after_five_fails(client):
    for _ in range(4):
        assert client.post("/api/login", json={"pin": "9999"}).status_code == 401
    assert client.post("/api/login", json={"pin": "9999"}).status_code == 429
    # 잠긴 동안에는 맞는 PIN도 거절
    assert client.post("/api/login", json={"pin": "2468"}).status_code == 429


def test_forged_cookie_rejected(client):
    client.cookies.set("st_session", "Zm9vLmJhcg==")
    assert client.get("/api/settings").status_code == 401


def test_static_pages(client):
    r = client.get("/")
    assert r.status_code == 200 and "내 주식" in r.text
    assert client.get("/sw.js").status_code == 200
    assert client.get("/static/manifest.webmanifest").status_code == 200
    assert client.get("/static/icon-192.png").status_code == 200
