# 한국 52주 신고가 × 삼박자 × 수급 자동 업데이터 (GitHub Actions)

이 폴더를 GitHub 저장소에 그대로 올리면 **평일 장 마감 후(한국시간 16:10)** 자동으로 아래 항목을 수집해 `data/kr_52w_latest.csv` 파일에 덮어씁니다.

- 52주 신고가권 종목 (KRX KOSPI / KOSDAQ, 스팩·ETF·우선주 제외)
- 현재가, 등락률, 시가총액(억), PER (`pykrx`)
- 외국인 / 기관 연속 순매수 일수 (`pykrx`)
- 영업이익률(최근 3년 평균 · 최근 결산 · 최근 분기), 부채비율, 유보율, 매출액증가율 (`OpenDART`)

## 설치 4단계

1. **OpenDART 무료 API 키 발급**
   - [OpenDART](https://opendart.fss.or.kr) 회원가입 → 인증키 신청/관리 → API 키(40자리) 복사
2. **GitHub 저장소 생성 및 파일 업로드**
   - 새 **Public** 저장소 생성 (Private 저장소는 Raw URL에 인증이 필요하므로 HTML에서 바로 읽으려면 Public 권장)
   - 이 압축을 푼 모든 파일(`update_screener.py`, `requirements.txt`, `.github/workflows/daily_update.yml`, `data/`)을 업로드
3. **GitHub Secret 등록**
   - 저장소 → `Settings` → `Secrets and variables` → `Actions` → `New repository secret`
   - Name: `OPENDART_API_KEY` / Secret: 복사한 40자리 키 붙여넣기
   - `Actions` 탭 → `Daily KR 52w Sambakja Update` → `Run workflow` 클릭으로 첫 실행 확인
4. **HTML 스크리너 연결**
   - 생성된 `data/kr_52w_latest.csv` 파일을 열고 `Raw` 버튼을 눌러 주소 복사
   - 예: `https://raw.githubusercontent.com/<내아이디>/<저장소명>/main/data/kr_52w_latest.csv`
   - HTML 상단의 **자동연동 설정**에 붙여넣고 저장 → 다음부터는 **오늘 업데이트** 버튼만 누르면 매일 최신 데이터로 갱신됩니다.

## 유의사항
- `OPENDART_API_KEY` 없이도 `pykrx` 기반 가격·시총·PER·52주 신고가·외국인/기관 연속매수 일수는 정상 수집됩니다.
- OpenDART 호출량과 지연을 줄이기 위해 기본값으로 `시총 2,000억↑` 및 `PER 0~20배` 1차 필터를 통과한 종목만 재무제표를 조회합니다.
- 이 코드는 투자 교육 및 데이터 정리 목적이며, 특정 종목의 매수·매도를 권유하지 않습니다.
