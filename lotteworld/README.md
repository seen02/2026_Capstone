# 롯데월드 매직아일랜드

이 폴더는 아쿠아리움과 별도로 실행하는 Python 3.11 이상 프로젝트다. 추가 Python 패키지는 필요하지 않으며 아쿠아리움 코드·설정·화면을 불러오지 않는다.

체크리스트 1–8번에서 시나리오·설정 분리, 3D 지도·시설 표시, 연속 유입·개인 체류·퇴장, 물리적 대기열과 승하차 보행, 회차·차량 운행, 방문객 선호와 반복 이용, 연속 시연 화면과 운영 지표를 구현했다. 안내도 배치를 참고한 섬·성·다리와 여섯 시설의 입체 모형 위에 엔진의 보행·대기열·시설 운영 상태와 QR 캐릭터를 표시한다.

로컬 서버는 선호 시설 전체의 추천 코스와 보상 유무 비교를 제공한다. 시뮬레이션 기본 화면에는 시간 표시·재생바 없이 3D 지도를 배치한다. 진행 상태는 [체크리스트](../docs/implementation-checklist.md)를 따른다.

## 실행

이 폴더에서 다음 명령을 사용한다. 배포 전 로컬 개발과 시연에는 기본 포트 `3000`을 사용한다.

```powershell
./run.ps1
python -m lotteworld_sim.server --port 3000
python -m lotteworld_sim.server --validate-only
python -m lotteworld_sim.cli --validate-only --output output/scenario-metadata.json
python -m unittest discover -s tests -v
```

[매직아일랜드 지도](http://127.0.0.1:3000)를 열면 3D 지도가 화면 대부분을 채운다. 브라우저 전체 화면 버튼으로 큰 화면에 띄울 수 있다. **전체 보기**와 **위에서 보기**로 지도 시점을 바꾼다. 지도 위 시설 모형이나 이름표를 고르면 상세 패널이 열린다. 키보드로는 Tab 키로 이름표에 초점을 맞추고 Enter 키를 누른다. 패널의 **시설 가까이 보기**로 선택한 시설을 확대하고, 닫기 버튼이나 Esc 키로 상세를 닫는다.

왼쪽 드래그는 회전, 오른쪽 드래그는 이동, 휠은 확대·축소다. 터치는 한 손가락 회전, 두 손가락 확대·이동이다. 지도 위 집계는 현재 체류와 QR 참여를 보여 준다. 시뮬레이션 시설 상세에서는 운행 상태·대기 인원·예상 대기·탑승 인원을 확인한다. 누적 입장·퇴장은 운영자 대시보드의 방문객 흐름에, 누적 회차·합류 전 인원·차량별 상태는 대시보드의 시설 상세에 표시한다. QR 캐릭터를 선택하면 진행 상태와 추천 경로를 확인할 수 있다. [시뮬레이션 웹 요구사항](../docs/simulation-web.md)

서버를 시작하면 배경 방문객의 유입·보행·대기·퇴장과 여섯 시설의 회차 운행이 자동으로 진행되며 Ctrl+C로 종료한다. `GET /api/meta`는 지도 준비 상태 `map_ready: true`와 배경 순환 상태 `status: continuous_running`, `runnable: true`를 반환한다. 아래 명령으로 인원·대기열과 아트란티스 차량을 확인할 수 있다.

```powershell
$state = Invoke-RestMethod http://127.0.0.1:3000/api/state
$state.background | Select-Object target_people, entered_total, present_people, exited_total
$state.background.queues
$state.rides.atlantis.vehicles
$state.qr.characters
```

`configs/continuous.json`을 수정하고 서버를 재시작하면 연속 시연 인원·체류·배속을 바꿀 수 있다. 서버와 CLI에서 `--config 경로`로 별도 연속 시연 설정을 지정할 수 있다. 발표 중에는 `--no-reload`로 Python 저장에 따른 자동 재시작을 끈다. CLI의 `--validate-only`는 설정 메타데이터를 출력한다. [설정과 상태 계약](docs/configuration.md#연속-시연-설정과-상태)

## QR 사용자 진입과 선호 입력

서버를 실행하고 [공통 QR 진입 주소](http://127.0.0.1:3000/user?sign_id=magic-island-west)를 연다. QR에는 `http://<접속 가능한 서버 주소>:3000/user?sign_id=magic-island-west`를 넣는다. 같은 네트워크의 휴대폰에서 시험할 때는 PC의 LAN 주소를 사용하고 서버에 `--host 0.0.0.0`을 넘긴다.

```powershell
python -m lotteworld_sim.server --host 0.0.0.0 --port 3000
```

QR을 열면 **Magic Pass**에서 원하는 놀이기구와 선호 순서를 고른다. 시뮬레이션 대기열과 향후 도착을 반영한 추천 코스를 확인하고 마스코트 굿즈 하나를 선택한다. 출발 뒤 캐릭터는 시설을 순서대로 이용한다. 코스를 완주하면 시연용 굿즈 보상을 획득한다. 취소를 확정하면 보상 없이 첫 화면으로 돌아간다. [코스 알고리즘과 화면](../docs/user-web.md)

PC 운영자 탭 `/operator`에서 기존 지도와 앱·보상 제공을 비교한다. 방문객 규모별 유효 점유 구역, 최혼잡 구역 집중도와 1인당 대기 절감 그래프를 보고, 규모를 선택해 시설과 굿즈 집계를 확인한다. [실험 설정과 지표](../docs/simulation-web.md#군중-분산과-굿즈-선택-비교)

같은 탭의 **12시설 배치 실험**에서 입구와 시설 점을 옮겨 가상 보행 그래프를 구성한다. 계산한 배치를 비교 그래프에서 선택할 수 있다. [실행 방법과 여섯 배치 검증 결과](../docs/simulation-web.md#12시설-배치-실험)

연속 시연은 [0% 비교 화면](http://127.0.0.1:3000/?adoption=0)과 [100% 비교 화면](http://127.0.0.1:3000/?adoption=100)에서 실행한다. [시연 조작과 실험 조건](../docs/simulation-web.md#매직패스-도입-효과-비교)

| HTTP | 입력과 결과 |
| --- | --- |
| `POST /api/user/session` | JSON에 `contract_version: "recommendation.v1"`과 `sign_id: "magic-island-west"`를 넣어 브라우저 세션을 발급하거나 복구한다. |
| `GET /api/user/itinerary` | 세션 쿠키로 캐릭터·코스·굿즈를 조회한다. 진행·완주 세션의 쿠키는 6시간, 출발 전에는 5분 동안 유효하다. |
| `POST /api/user/itinerary/plan` | 공통 계약 버전과 선택 순서의 `facility_ids`를 보내 코스를 계산한다. |
| `POST /api/user/itinerary/start` | 공통 계약 버전과 `route_id`, `reward_id`로 코스를 시작한다. 동일 코스와 굿즈로 재요청하면 기존 상태를 반환한다. |
| `POST /api/user/itinerary/cancel` | 공통 계약 버전과 `route_id`로 준비·진행 중인 코스를 취소하고 첫 상태를 반환한다. |
| `POST /api/user/itinerary/reset` | 공통 계약 버전과 `route_id`로 완주를 확인한 뒤 새 코스를 시작할 상태로 돌아간다. |
| `GET /api/operator/crowd` | 기존 지도와 앱·보상 비교, 규모별 `scenarios`와 반복 이득 범위, 조건별 공간 지표 평균 `spatial_average`, 굿즈 목록 및 QR 집계를 제공한다. `without_reward`는 지도만 이용하는 조건이며 수락은 0명이다. `?refresh=1`로 현재 초기 대기열을 다시 읽는다. |
| `GET /api/operator/adoption` | 조건별 추천 제공·수락 인원, 최장 예상 대기, 혜성특급 최대 대기 인원과 1인당 평균 코스·총 대기 시간을 반환한다. |
| `GET /api/operator/layout` · `POST /api/operator/layout` | 테스트 평면의 크기·좌표·프리셋을 읽는다. POST는 입구를 포함한 점 13개의 `points` 배열을 받아 간선, 12곳 예시 코스 및 여섯 수요 규모의 비교 결과를 반환한다. |

기존 단일 시설 추천 API는 [공통 데이터 계약 v1](../docs/contracts/recommendation-v1.md)에서 확인한다. 모바일 흐름은 이 폴더에서 `node tests/verify_user_entry.cjs`로 검증한다. 개발용 Playwright와 Chrome이 필요하다.

## 설정과 개발 범위

- `configs/map.json`: 6개 시설의 독립 ID·1회 탑승 정원, 가상 좌표·구획·연결 그래프·대기 자리 배치 규칙. 1회 정원의 2.5배 이상을 몸체·간격·회전 여백까지 검사하며 이 배치를 런타임 예약에도 사용한다.
- `configs/continuous.json`은 연속 시연에 적용할 초기·목표 인원, 보충 간격, 개인 체류 범위와 배속을 정의한다.
- `configs/preferences.json`은 시설별 가중치와 0–5의 유형별 선호 점수, 대기 허용 시간 범위, 재탑승 감점을 설정한다. [행동 설정과 상태 필드](docs/configuration.md#방문객-선호와-반복-이용)

세부 계약은 [설정 계약](docs/configuration.md), 개발 기준은 [명세](../docs/design.md), 다음 작업은 [체크리스트](../docs/implementation-checklist.md)를 따른다. 두 폴더를 동시에 실행해도 아쿠아리움 기본 포트8765와 겹치지 않는다.

## 대기줄과 보행 광장

6개 시설에 반원 회전부와 이탈 게이트가 있는 접힌 대기줄을 표시한다. 방문객은 초록 입구부터 대기 자리에 합류하고 앞자리가 나면 황금색 탑승 진입점 쪽으로 전진한다. 만석이면 다른 시설로 향한다. 하차 보행이 시작되면 빨간 출구를 한 명씩 1 내부 초 간격으로 통과한 뒤 공공 보행로에 합류한다. 대기열 집계는 `/api/state`에서 확인할 수 있다. 지도 라벨과 시설 상세에는 자리 수를 표시하지 않는다. [물리적 대기열 검증](../docs/verification/magic-island-physical-queues-and-boarding.md)

## 지도 검증

[3D 지도 검증 기록](../docs/verification/magic-island-map3d.md)에 검사 범위와 결과를 정리했다. 전용 Python 검사, `node tests/route.test.mjs`, `node tests/verify_map3d.cjs`를 사용한다. 브라우저 검사는 개발용 Playwright와 설치된 Chrome이 필요하며 임시 포트의 검증 서버를 자동 시작·종료한다. `MAGIC_MAP_URL`을 지정하면 실행 중인 서버를 사용하고, `PLAYWRIGHT_CHANNEL`로 Chrome 외 채널을 선택할 수 있다. 자동 서버의 Python 경로는 `PYTHON`으로 지정할 수 있다. 런타임 서버에는 Node·Playwright·외부 CDN이 필요하지 않으며 Three.js는 로컬 사본을 제공한다. [재사용·라이선스](docs/reuse.md)를 참고한다.

PowerShell이 `run.ps1`을 차단하면 실행 정책 변경 없이 다음 명령을 이 폴더에서 사용한다.

```powershell
& "C:/Users/admin/.cache/codex-runtimes/codex-primary-runtime/dependencies/python/python.exe" -m lotteworld_sim.server --port 3000
```

`node tests/navigation.test.mjs`로 접힌 대기줄·광장 경로·장애물 우회를 검사한다.

## 저장 후 새로고침

기본 실행은 개발 자동 반영 모드다. HTML·CSS·JavaScript를 저장한 뒤 브라우저를 새로고침하면 최신 화면을 읽는다. 설정 조회도 JSON의 최신 내용을 읽으며 유효하지 않은 설정은 HTTP 422로 알린다. Python 파일을 저장하면 같은 포트에서 새 서버 프로세스를 시작한다.

`map.json`의 해안이나 식재를 바꾼 경우 서버를 한 번 재시작한 뒤 두 웹을 새로고침한다. `/api/state`의 지도·연속 시연·시설 운행 설정은 서버 시작 때 읽으며, 재시작하면 시연과 QR 세션도 새로 시작된다. `--no-reload`에서도 정적 파일은 새로고침으로 반영된다. `--validate-only`는 설정과 보행 경로를 검증한 뒤 종료한다.

통합 운영 앱, QR 관람객 화면과 영상 기반 분석·추천 서버의 역할은 최종 소프트웨어 계획에 정리했다. [최종 소프트웨어 계획](../docs/software-plan.md)
