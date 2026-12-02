# 샘플 CSV

한국 증권사 앱의 해외주식 거래내역 내보내기를 흉내 낸 **합성 데이터**다 (실제 계좌 아님).
증권사 내보내기가 보통 그렇듯 **CP949(EUC-KR) 인코딩**이라 GitHub 미리보기와 UTF-8 편집기에서는
한글이 깨져 보이는 게 정상이다 — 가져오기 파이프라인(`app/services/importer/`)이 인코딩을 감지해 읽는다.

- `sample_trades_kr.csv` — 여러 종목(AMD·AAPL·META·NVDA·PLTR·TSLA) 매매 29건. 첫 사용 안내의 기본 샘플
- `sample_ionq_kr.csv` — IONQ 한 종목 매매. 데모 DB 스크립트(`scripts/demo_ionq.py`)가 쓴다

컬럼: 거래일자, 종목명, 매매구분, 체결단가, 체결수량, 수수료, 제세금 (`presets.py`의 `generic` 매핑으로 가져옴)
