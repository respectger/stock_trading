#!/usr/bin/env bash
# Codespaces 에서 앱 켜기. PIN은 Codespaces 비밀 값(APP_PIN) 또는 직접 입력 → .env (저장소에 올라가지 않음)
set -e
cd "$(dirname "$0")/.."

has_pin() {
  [ "${#APP_PIN}" -ge 4 ] && return 0
  [ -f .env ] && grep -Eq '^APP_PIN=.{4,}' .env
}

if ! has_pin; then
  if [ -t 0 ]; then
    echo "앱 로그인에 쓸 PIN(숫자 4자리 이상)을 정해 입력하세요. 화면에 보이지 않아요."
    read -rs PIN; echo
    if [ "${#PIN}" -lt 4 ]; then echo "4자리 이상이어야 해요. 다시 실행: bash scripts/codespace_start.sh"; exit 1; fi
    [ -f .env ] || cp env.example .env
    grep -v '^APP_PIN=' .env > .env.tmp || true
    echo "APP_PIN=$PIN" >> .env.tmp && mv .env.tmp .env && chmod 600 .env
    unset PIN
  else
    echo "[설정 필요] PIN이 없어요. 아래 터미널에 입력하세요:  bash scripts/codespace_start.sh"
    exit 0
  fi
fi

if curl -s -o /dev/null "http://127.0.0.1:8000/api/health"; then
  echo "앱이 이미 켜져 있어요. 왼쪽 아래(또는 메뉴) '포트' 탭에서 8000번 주소를 여세요."
  exit 0
fi
echo "앱을 켭니다. 잠시 뒤 '포트' 탭의 8000번 주소(https://…app.github.dev)를 휴대폰 브라우저로 여세요."
exec python run.py
