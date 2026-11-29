# 내 주식 MVP 실행 안내 (Windows + 휴대폰)

> v1 범위: 관심종목 가격, 내 조건 신호, 모의 주문 기록. 실제 계좌 연결·실제 주문·자동매매·종목 추천은 없음.
> 지금은 **0단계(앱 뼈대)** 까지 들어 있습니다.

## 1. 처음 한 번만

| 순서 | 할 일 |
|---|---|
| 1 | [python.org](https://www.python.org/downloads/) 에서 Python 3.11 이상 설치. 설치 첫 화면의 **Add python.exe to PATH** 체크 |
| 2 | 이 저장소를 PC에 내려받기 (GitHub Desktop 또는 `git clone`) |
| 3 | 폴더의 `start.bat` 더블클릭 → `.env` 파일이 메모장으로 열림 |
| 4 | `APP_PIN=` 뒤에 4자리 이상 PIN을 적고 저장 (예: `APP_PIN=482915`). 이 파일은 GitHub에 올라가지 않음 |
| 5 | `start.bat` 다시 더블클릭 → 브라우저에 `http://localhost:8000` 이 열리면 PIN 입력 |

이후에는 `start.bat` 더블클릭만 하면 됩니다. 검은 창을 닫으면 앱이 꺼집니다.

## 2. 휴대폰에서 보기 (Tailscale, 밖에서도 가능)

Tailscale은 내 기기끼리만 연결되는 사설망입니다. 인터넷에 포트를 열지 않습니다.

| 순서 | 할 일 |
|---|---|
| 1 | PC에 [Tailscale](https://tailscale.com/download) 설치 후 로그인 (Google 계정 등) |
| 2 | 휴대폰에 Tailscale 앱 설치 후 **같은 계정**으로 로그인, 연결 켜기 |
| 3 | PC에서 앱을 켠 상태로, 명령 프롬프트(cmd)에 `tailscale serve --bg 8000` 입력 |
| 4 | 처음이면 HTTPS 사용을 허용하라는 링크가 나옴 → 열어서 허용 후 3번 다시 실행 |
| 5 | 표시된 주소 `https://PC이름.xxxx.ts.net` 을 휴대폰 브라우저에서 열고 PIN 입력 |
| 6 | 홈 화면에 추가: 아이폰은 Safari 공유 → **홈 화면에 추가**, 안드로이드는 Chrome 메뉴 → **앱 설치** |

- `tailscale serve` 설정은 한 번 해두면 PC를 껐다 켜도 유지됩니다. 해제하려면 `tailscale serve reset`.
- PC가 꺼져 있거나 `start.bat` 창이 닫혀 있으면 휴대폰에서도 열리지 않습니다.

## 3. 비밀 값 관리

| 값 | 위치 | GitHub |
|---|---|---|
| APP_PIN, 각종 API 키 | `.env` | 올라가지 않음 (`.gitignore`) |
| 로그인 서명 값, 관심종목·모의 주문 기록 | `data/app/` | 올라가지 않음 |

PIN을 바꾸면 기존 로그인은 모두 풀리고 새 PIN으로 다시 들어가야 합니다.
PIN을 5번 틀리면 5분간 잠깁니다.

## 4. 문제 해결

| 증상 | 확인 |
|---|---|
| "Python을 찾지 못했어요" | Python 설치 시 PATH 체크했는지, 설치 후 창을 새로 열었는지 |
| "APP_PIN 을 … 설정하세요" | `.env` 의 `APP_PIN=` 뒤에 4자리 이상 적었는지 |
| 8000번 포트 사용 중 오류 | `.env` 에서 `APP_PORT=8001` 로 바꾸고 Tailscale도 `tailscale serve --bg 8001` |
| 휴대폰에서 안 열림 | 휴대폰 Tailscale 연결이 켜져 있는지, PC에서 앱이 실행 중인지 |

## 개발용

```
python -m pip install -r requirements-dev.txt
python -m pytest -q
```
