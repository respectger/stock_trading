"""백업: 앱 데이터와 기록을 zip 한 파일로 묶는다 (내 기기 보관용).

- 포함: data/app/*.json (관심종목, 조건, 신호, 모의 주문, 승인 요청, 설정), journal/**/*.jsonl
- 제외: 로그인 서명 값(session_secret.bin), .env(키·PIN), 가격 캐시
되돌리기: 앱을 끈 뒤 zip 안의 폴더를 저장소 폴더에 그대로 덮어쓰면 된다.
"""
from __future__ import annotations

import io
import zipfile
from datetime import datetime
from pathlib import Path

EXCLUDE = {"session_secret.bin", "vapid_private.pem", "push_subscriptions.json"}


def make_zip(app_dir: Path, journal_dir: Path, root: Path) -> tuple[bytes, list[str]]:
    buf = io.BytesIO()
    names: list[str] = []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for base, pattern in ((Path(app_dir), "*.json"), (Path(journal_dir), "**/*.jsonl")):
            if not base.exists():
                continue
            for f in sorted(base.glob(pattern)):
                if f.name in EXCLUDE or not f.is_file():
                    continue
                try:
                    arc = f.resolve().relative_to(Path(root).resolve()).as_posix()
                except ValueError:
                    arc = f"{base.name}/{f.relative_to(base).as_posix()}"
                z.write(f, arc)
                names.append(arc)
        z.writestr("BACKUP_README.txt",
                   f"내 주식 MVP 백업 ({datetime.now().isoformat(timespec='seconds')})\n"
                   "되돌리기: 앱을 끈 뒤 이 안의 data, journal 폴더를 저장소 폴더에 덮어쓰기.\n"
                   "키·PIN(.env)과 로그인 서명 값은 들어 있지 않습니다. 외부에 공유하지 마세요.\n")
    return buf.getvalue(), names
