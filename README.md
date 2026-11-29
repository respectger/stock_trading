# stock_trading
단기, 스윙 주식 매매로 수익 창출

## 앱 (v1 MVP)
관심종목 가격, 내 조건 신호, 모의 주문 기록을 PC와 휴대폰에서 보는 웹앱입니다.
실행 방법은 [docs/RUN.md](docs/RUN.md) 를 보세요. Windows는 `start.bat` 더블클릭.
PC 없이 휴대폰만으로 테스트하려면 GitHub Codespaces 를 씁니다 (RUN.md 9절).

| 폴더 | 내용 |
|---|---|
| `core/` | 공통 틀: 설정, PIN 로그인, 저장 계층(store), 웹 서버 |
| `domains/stock/` | 주식 기능: 가격(`prices.py`), 조건 신호(`conditions.py`, `signals.py`), 모의 주문(`mock.py`) |
| `web/static/` | 화면 (휴대폰 우선, 홈 화면 앱 설치 지원) |
| `tests/` | 네트워크 없이 도는 테스트 |

