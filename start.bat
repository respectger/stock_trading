@echo off
rem 내 주식 MVP 실행 (더블클릭)
chcp 65001 >nul
rem 한글 Windows(cp949)에서도 파일을 UTF-8로 읽도록
set "PYTHONUTF8=1"
cd /d "%~dp0"

where py >nul 2>nul && (set "PY=py -3") || (set "PY=python")

if not exist ".venv\Scripts\python.exe" (
  echo [1/3] 처음 실행: 가상환경을 만드는 중...
  %PY% -m venv .venv || goto :nopython
)

echo [2/3] 필요한 패키지 확인 중...
".venv\Scripts\python.exe" -m pip install -q --disable-pip-version-check -r requirements.txt || goto :fail

if not exist ".env" (
  copy /y env.example .env >nul
  echo.
  echo [설정 필요] .env 파일을 만들었어요. 메모장에서 APP_PIN= 뒤에 PIN을 적고 저장한 뒤 다시 실행하세요.
  notepad .env
  pause
  exit /b 1
)

echo [3/3] 앱을 시작합니다. 브라우저에서 http://localhost:8000 을 여세요.
start "" http://localhost:8000
".venv\Scripts\python.exe" run.py
pause
exit /b 0

:nopython
echo [오류] Python을 찾지 못했어요. https://www.python.org 에서 3.11 이상을 설치하고
echo        설치 화면의 "Add python.exe to PATH" 를 체크한 뒤 다시 실행하세요.
pause
exit /b 1

:fail
echo [오류] 패키지 설치에 실패했어요. 인터넷 연결을 확인한 뒤 다시 실행하세요.
pause
exit /b 1
