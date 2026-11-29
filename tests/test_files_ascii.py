"""pip 는 requirements.txt 를 Windows 기본 인코딩(한글 Windows는 cp949)으로 읽으므로 ASCII 만 써야 한다."""
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_requirements_is_ascii():
    for name in ("requirements.txt",):
        data = (ROOT / name).read_bytes()
        assert data.isascii(), f"{name} 에 한글 등 ASCII 밖 글자가 있어요 (cp949 PC에서 pip 설치 실패)"
