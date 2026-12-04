# canada-tracker-data

캐나다 이민·난민 트래커 앱이 읽는 **공개 처리기간 데이터**를 매일 모아 정적 파일로 내려줍니다.
개인 정보는 다루지 않습니다.

- 데이터: `https://jintaelim.github.io/canada-tracker-data/v1/data.json`
- 기한 규칙: `https://jintaelim.github.io/canada-tracker-data/v1/deadline-rules.json`

| 항목 | 출처 |
|---|---|
| 영주권 카드 등 | IRCC processing times (non-country) |
| Express Entry·초청·시민권, 신청월별 남은 기간 | IRCC forward-looking processing times |
| LMIA 종류별 처리기간 | ESDC LMIA processing times |
| 방문·슈퍼비자·스터디·워크 퍼밋(해외) 나라별 처리기간 | IRCC processing times (country) |
| Express Entry 초청 회차 (약 2년치) | IRCC Express Entry rounds |
| 난민 심사(RPD) 출신국별 결정 결과 (올해·작년) | IRB statistics — Claims by Country of Alleged Persecution |
| 이민 뉴스 (`v1/news.json`, 최근 60일, 행사 안내 제외) | Government of Canada News API — IRCC (IRB는 이 피드에 올리지 않음) |

## 처리기간 기록 (`v1/history.json`, `v1/history/<키>.json`)
- IRCC가 값을 바꿀 때마다 한 줄씩 쌓아요. 나라별은 `<프로그램키>__<국가코드>` (예: `wp_outland__KR`).
- 사이트가 매번 통째로 바뀌기 때문에, 수집기는 **지난번에 올린 history.json을 먼저 받아서** 이어 써요.
  - 처음(파일 없음)이면 빈 기록부터 시작.
  - 받다가 다른 오류가 나면 실행을 멈춰요 → 이전 사이트가 그대로 남아 기록이 지워지지 않아요.
- 앱은 보는 계열 파일 하나만 받아요.

매일 14:00 UTC에 GitHub Actions가 `collect.py`를 실행합니다.

## 수집이 실패할 때

출처를 못 받아도(시간 초과, 페이지 형식 변경) 그 출처는 **이미 배포된 값 그대로** 다시 올리고, 받은 출처만 갱신한 뒤 작업은 성공으로 끝납니다. 배포본을 아예 읽지 못하면 파일을 쓰지 않고 실패해서, 빈 데이터로 덮어쓰지 않습니다.

`v1/data.json`의 `fetchStatus`에 출처마다 마지막 시도·마지막 성공 시각·오류가 있습니다. 각 `sources.*`에는 `fetchedAt`(받아 온 시각)과 `stale`(이번엔 못 받아서 이전 값)이 더해집니다. `updated`는 그대로 공식 페이지의 갱신일입니다. `generatedAt`은 파일을 만든 시각이라 일부만 오래됐어도 바뀝니다. 뉴스 파일(`v1/news.json`)도 같은 `fetchStatus`를 가집니다.

2026-11-28부터 GitHub에서 호스트하는 러너는 `www.canada.ca` 본문을 받지 못하고 시간 초과했습니다. 그때 IRCC·LMIA·Express Entry는 `stale: true`로 이전 값이 유지됩니다. 뉴스 API와 IRB는 다른 호스트라 갱신될 수 있습니다. 호스트 러너에서 처리기간이 계속 막히면, canada.ca가 응답하는 네트워크(집 IP의 self-hosted runner 등)가 필요합니다.
