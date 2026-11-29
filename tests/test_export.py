"""내보내기·백업 테스트."""
import csv
import io
import zipfile

import pytest
from fastapi.testclient import TestClient

from core.config import load_settings
from core.web import create_app
from domains.stock.routes import register


class Fake:
    def bars(self, t, m):
        c = 50_000.0 if m == "KR" else 1400.0
        return [{"date": "2026-11-26", "open": c, "high": c, "low": c, "close": c, "volume": 1.0},
                {"date": "2026-11-27", "open": c, "high": c, "low": c, "close": c, "volume": 1.0}]

    def name(self, t, m):
        return "삼성전자"


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv("APP_PIN", raising=False)
    e = tmp_path / ".env"
    e.write_text("APP_PIN=2468\n", encoding="utf-8")
    app = create_app(load_settings(env_path=e, data_dir=tmp_path / "app"),
                     extensions=[lambda a: register(a, provider=Fake(), cache_dir=tmp_path / "cache",
                                                    journal_dir=tmp_path / "journal" / "signals",
                                                    orders_dir=tmp_path / "journal" / "orders")])
    c = TestClient(app)
    c.post("/api/login", json={"pin": "2468"})
    c.post("/api/watchlist", json={"ticker": "005930"})
    c.post("/api/signals/rules", json={"ticker": "005930", "market": "KR", "type": "price_above", "value": 1})
    c.get("/api/signals")
    c.post("/api/orders", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 2, "memo": "메모, 쉼표"})
    c.put("/api/order-settings", json={"whitelist": ["KR:005930"], "max_orders_per_day": 3})
    c.post("/api/order-requests", json={"ticker": "005930", "market": "KR", "side": "buy", "qty": 1,
                                        "stop": 48_000, "target": 55_000})
    return c, tmp_path


def read_csv(resp):
    assert resp.content.startswith("﻿".encode("utf-8"))           # 엑셀용 BOM
    return list(csv.reader(io.StringIO(resp.content.decode("utf-8-sig"))))


def test_csv_exports(env):
    c, _ = env
    sig = read_csv(c.get("/api/export/signals.csv"))
    assert sig[0][0] == "기록 시각" and sig[1][1] == "삼성전자"
    orders = c.get("/api/export/orders.csv")
    assert "attachment" in orders.headers["content-disposition"]
    rows = read_csv(orders)
    assert rows[1][1] == "매수" and "메모, 쉼표" in rows[1]
    req = read_csv(c.get("/api/export/requests.csv"))
    assert req[1][1] == "승인 대기" and req[1][11] == "2.5"
    assert c.get("/api/export/nope.csv").status_code == 404


def test_backup_zip_excludes_secrets(env):
    c, tmp = env
    (tmp / "app" / "session_secret.bin").write_bytes(b"x")
    z = zipfile.ZipFile(io.BytesIO(c.get("/api/backup.zip").content))
    names = z.namelist()
    assert any(n.endswith("watchlist.json") for n in names)
    assert any(n.endswith(".jsonl") and "orders" in n for n in names)
    assert any(n.endswith(".jsonl") and "signals" in n for n in names)
    assert not any("session_secret" in n or n.endswith(".env") for n in names)
    assert "BACKUP_README.txt" in names


def test_export_requires_login(env):
    c, _ = env
    c.post("/api/logout")
    assert c.get("/api/backup.zip").status_code == 401
    assert c.get("/api/export/orders.csv").status_code == 401
