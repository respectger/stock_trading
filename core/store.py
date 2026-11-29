"""저장 계층. 앱의 모든 파일 읽기/쓰기는 여기를 거친다.

지금은 JSON 파일로 저장하고, 데이터가 많아지면 이 파일만 DB 방식으로 바꾼다.
"""
from __future__ import annotations

import json
import os
import tempfile
import threading
from pathlib import Path
from typing import Any

_lock = threading.Lock()


class Store:
    def __init__(self, base_dir: Path):
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def _path(self, name: str) -> Path:
        if not name.replace("_", "").replace("-", "").isalnum():
            raise ValueError(f"잘못된 저장 이름: {name!r}")
        return self.base_dir / f"{name}.json"

    def read(self, name: str, default: Any = None) -> Any:
        path = self._path(name)
        if not path.exists():
            return default
        with _lock:
            return json.loads(path.read_text(encoding="utf-8"))

    def write(self, name: str, value: Any) -> None:
        """임시 파일에 쓴 뒤 바꿔치기해서, 쓰는 도중 꺼져도 파일이 깨지지 않게 한다."""
        path = self._path(name)
        data = json.dumps(value, ensure_ascii=False, indent=2)
        with _lock:
            fd, tmp = tempfile.mkstemp(dir=self.base_dir, suffix=".tmp")
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(tmp, path)
            except BaseException:
                if os.path.exists(tmp):
                    os.remove(tmp)
                raise

    def append_jsonl(self, name: str, record: Any) -> None:
        """한 줄에 하나씩 기록을 덧붙인다 (기록·감사 로그용, 지우거나 고치지 않음)."""
        path = self.base_dir / f"{self._path(name).stem}.jsonl"
        line = json.dumps(record, ensure_ascii=False)
        with _lock:
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")
