"""설정 읽기. 값은 .env 에서만 읽고 화면·로그에 출력하지 않는다."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


@dataclass(frozen=True)
class Settings:
    app_pin: str
    host: str
    port: int
    data_dir: Path

    @property
    def pin_ok(self) -> bool:
        return len(self.app_pin) >= 4


def load_settings(env_path: Path | None = None, data_dir: Path | None = None) -> Settings:
    file_values = _load_env_file(env_path or ROOT / ".env")

    def get(key: str, default: str = "") -> str:
        # 실제 환경변수가 .env 보다 우선
        return os.environ.get(key, file_values.get(key, default))

    return Settings(
        app_pin=get("APP_PIN"),
        host=get("APP_HOST", "127.0.0.1"),
        port=int(get("APP_PORT", "8000") or 8000),
        data_dir=data_dir or ROOT / "data" / "app",
    )


def get_secret(key: str, env_path: Path | None = None) -> str:
    """.env(또는 실제 환경변수)에서 비밀 값을 읽는다. 값은 절대 출력·기록하지 않는다."""
    return os.environ.get(key) or _load_env_file(env_path or ROOT / ".env").get(key, "")
