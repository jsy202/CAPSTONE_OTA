# CAPSTONE_OTA

**다중 ECU 환경에서의 OTA 소프트웨어 호환성 검증 및 자동 롤백 시스템**

[![tests](https://github.com/jsy202/CAPSTONE_OTA/actions/workflows/tests.yml/badge.svg)](https://github.com/jsy202/CAPSTONE_OTA/actions/workflows/tests.yml)

차량용 소프트웨어를 무선으로 갱신(OTA)했을 때, 새 앱이 **실행은 되는데 같은 보드의 다른 기능을 느리게 만드는**
문제를 잡아내 이전 버전으로 되돌리는 Raspberry Pi 3대짜리 프로젝트다. 학생 캡스톤이며 실차·양산 시스템이 아니다.

## 한눈에 보기

| | 조건 A: 지연 발생 | 조건 B: 지연 없음 |
|---|---|---|
| **상황** | V3(지도 추가 시험 버전)가 클러스터 응답을 늦춘다. 그 사이 공격자가 정비 포트로 슬롯 A의 V2를 V1(취약 버전)로 바꾼다 | V3는 정상이다. 공격자는 같은 방법으로 슬롯 A를 V1으로 바꾼다 |
| **누가 잡나** | **Pi3**가 CAN에서 지연을 재 이상으로 확정하고, Pi2가 롤백 직전 슬롯 A의 **해시**를 확인한다 | Pi2가 V3를 확정하기 직전 슬롯 A의 **해시**를 확인한다 |
| **어떻게 막나** | 해시가 다르면 V1을 거부하고, 포트를 닫고, **읽기 전용 백업의 V2**로 슬롯 A를 되살린 뒤 롤백한다. **최종 V2** | 슬롯 A만 V2로 되살리고 실행 중인 V3는 유지한다. 이후 서명이 유효한 V2가 와도 버전 정책으로 거부한다. **최종 V3** |
| **사람 개입** | 없음(자동) | 없음(자동) |

2026-11-30에 실제 보드 3대에서 **각 1회씩** 실행해 영상으로 남겼다(아래 [실보드 결과](#실보드-결과)). 반복 측정이 아니며, 확인하지 못한 범위는 [알려진 한계](docs/KNOWN_ISSUES.md)에 있다.

## 목차

[구조](#구조) · [데이터가 오가는 길](#데이터가-오가는-길) · [시나리오 1](#시나리오-1-ivi의-cpu-경합과-자동-롤백) · [시나리오 2](#시나리오-2-롤백-경로-공격과-자동-복구) · [실보드 결과](#실보드-결과) · [직접 실행](#직접-실행해-보기) · [코드 지도](#코드-지도) · [문서](#문서)

## 구조

```mermaid
flowchart LR
  subgraph LAP["노트북"]
    SRV["릴리스 서버<br/>서명된 릴리스"]
  end
  subgraph P1["Pi1 Central"]
    GW["진단 게이트웨이 :7400"]
    RELAY["릴리스 중계 · 포트 차단"]
    DRV["주행 입력 송신"]
  end
  subgraph P2["Pi2 Cockpit"]
    MP["정비 포트 :7312"]
    CL["디지털 클러스터"]
    IVI["IVI 앱 슬롯 A/B<br/>+ 읽기 전용 백업"]
  end
  subgraph P3["Pi3 Verifier"]
    MON["지연·끊김 판정"]
  end
  SRV -- "HTTP 릴리스" --> RELAY
  RELAY -- "HTTP 이미지 + SSH 명령" --> IVI
  GW -- "이더넷" --> MP
  DRV -- "CAN 0x200 차량 입력" --> CL
  DRV -. "CAN 0x200" .-> MON
  CL -- "CAN 0x300 처리 응답" --> MON
  MON -- "판정 조회 SSH" --> IVI
```

- Raspberry Pi 3대, MCP2515 HAT, `can0` 500kbit/s. 파일은 LAN으로, 차량 입력과 처리 응답은 CAN으로 오간다.
- **갱신·롤백 대상은 IVI**다. Pi2의 IVI와 클러스터는 한 Linux 보드에서 도는 별개의 앱이며, 물리적으로 분리된 두 ECU가 아니라 통합 콕핏의 공유 자원 환경을 흉내 낸 것이다.
- **슬롯은 앱 디렉터리 A·B와 읽기 전용 백업**이다. 백업은 갱신을 시작할 때만 쓰고 평소에는 쓰기를 막는다(OS 파티션·커널·부트로더 OTA가 아니다).
- 릴리스는 `release.json`, `release.sig`, `app.tar.gz`. Ed25519 서명, 파일 해시, 복구 앱 트리 해시를 검사한다.

### 데이터가 오가는 길

| 무엇 | 어떻게 | 경로 |
|---|---|---|
| 이미지(릴리스) | **HTTP 직접**: Pi1이 서명을 검증·캐시한 뒤 자기 HTTP로 Pi2에 내준다. 실제 바이트가 전송된다 | 노트북 → Pi1 → Pi2 |
| 갱신 **명령** | **SSH**: `ivi-update` 실행. 이미지는 나르지 않는다 | Pi1 → Pi2 |
| 공격 이미지 | TCP: 게이트웨이(7400)가 받아 이더넷으로 Pi2 정비 포트(7312)에 전달 | 노트북 → Pi1 → Pi2 |
| 지연 판정 | Pi3가 CAN을 직접 수신, Pi2 감독기가 SSH로 결과 조회 | Pi3 → Pi2 |

시연에서 다운로드·설치 막대가 천천히 차는 것은 보여 주기 위해 단계를 늦춘 것(`demo_pace`)이며 전송 자체는 실제다.

## 시나리오 1: IVI의 CPU 경합과 자동 롤백

```mermaid
flowchart LR
  A["V2 정상<br/>클러스터가 CAN 입력을 처리"] --> B["V3 시험 설치<br/>지도가 닫혀 있으면 부하 작음"]
  B --> C["지도 열림<br/>CPU 워커를 코어 수만큼 실행"]
  C --> D["클러스터 응답 지연"]
  D --> E["Pi3가 이상 확정<br/>p99 100ms 초과 3개 창 연속"]
  E --> F["정차 대기"]
  F --> G["V2로 롤백"]
  B -. "시험 120초 동안 지연 없음" .-> H["V3 확정<br/>되돌릴 수 없음"]
```

### 무엇을 어떻게 재나

| 항목 | 내용 |
|---|---|
| 입력 | Pi1의 `0x200`: 속도·RPM·기어·카운터·CRC |
| 응답 | Pi2의 `0x300`: Qt 모델 반영 직후의 속도·카운터·CRC |
| 지연 계산 | Pi3가 **자기 CAN 소켓**에서 두 프레임을 받아 같은 카운터끼리 짝지어 커널 수신 시각 차이로 계산. 보드 사이 시계 동기화나 SSH 왕복 시간은 쓰지 않는다 |
| 판정 창 | 10초 창, 5초 간격 |
| 주 기준 | **창 p99 지연 ≤ 100ms**. 어긴 상태가 같은 유형으로 3개 창 연속이면 확정(100ms는 CAN 한 주기 안에 처리한다는 개발 기준이며 업계 표준이 아님) |
| 보조 기준 | 정상 기준선 대비 p99, CUSUM, 드리프트, 응답 끊김·누락, 입력 주기 이상. 2개 이상 동시 발화와 지속을 요구한다(같은 지연 데이터에서 계산한 통계라 독립된 증거는 아님) |

측정 대상은 **클러스터 소프트웨어의 처리 응답 지연**이다. 화면 픽셀이 그려진 시간이 아니다.

**부하의 정체:** 직접 만든 Python 다중 프로세스 반복 계산(Linux `SCHED_RR` 우선순위 10, 코어 수만큼)이다. 실제 지도 타일 디코딩을 측정해 재현한 것이 아니며
지도 렌더링 자체가 지연 원인이라는 주장도 아니다. 일반 우선순위 부하에서는 문제가 재현되지 않아 전 코어 실시간 부하를 택했다.

롤백 뒤 복구한 V2를 다시 감시하는 기능(`recheck`)은 있지만, 현장 시연 스크립트는 2026-11-23부터 이를 끄고 롤백 완료로 끝낸다.

## 시나리오 2: 롤백 경로 공격과 자동 복구

리콜 정비용 진단 포트가 열려 있다고 가정하고, 공격자가 **슬롯 A의 V2를 V1(보안 결함 버전)로 바꿔치기**한다. 백업 슬롯의 V2는 그대로다.

```mermaid
sequenceDiagram
  autonumber
  actor ATK as 공격자 노트북
  participant GW as Pi1 게이트웨이
  participant P2 as Pi2
  ATK->>GW: 슬롯 A에 V1 이미지 전송 7400
  GW->>P2: 이더넷으로 전달 7312
  Note over P2: 슬롯 A 해시가 커밋 기록과 다르다
  Note over P2: 읽기 전용 백업의 V2로 슬롯 A를 되살린다
  P2-->>GW: 결과(복구됨)
  Note over GW: 디버깅 포트를 닫는다
  ATK->>GW: 같은 공격 다시 시도
  GW-->>ATK: ERROR gateway closed
```

| 조건 | 흐름 | 최종 |
|---|---|---|
| **A. 지연 발생** | Pi3가 100ms 초과 구간 3개 연속을 확정한다 → 정차를 기다린다 → 롤백 직전 슬롯 A 해시 확인 → V1이면 거부, 포트 차단, 백업 V2로 슬롯 A 복구 → 롤백 | **V2** |
| **B. 지연 없음** | V3 확정 직전 슬롯 A 해시 확인 → V1이면 감지, 슬롯 A만 V2로 복구, V3는 유지 → 이후 서명이 유효한 V2가 제시되어도 버전 정책으로 거부 | **V3** |

- "서명이 유효한가"가 아니라 "우리가 커밋했던 바로 그것인가"를 본다. 바꿔친 것이 정식 서명 릴리스여도 막힌다(이미지가 써지는 것 자체를 막는 것은 아니다).
- 백업도 맹신하지 않는다. 복원한 사본의 해시가 커밋 기록과 같을 때만 쓰고, 다르면 복구를 멈추고 정비를 요청한다(`recovery_failed`).
- 사람이 승인하는 단계는 없다. (이전의 관제 서버 승인 방식은 2026-11-30에 포스터 시나리오에 맞춰 없앴다.)

### 계기판 팝업과 지연 로그

세 시나리오 모두 Pi2 화면 위쪽에 팝업이 순서대로 뜬다. 실행마다 Pi3가 잰 처리 지연을 **문제 전·중·후**로 나눠 `delay-log.csv`에 남긴다.

| 시나리오 | 팝업 순서 |
|---|---|
| 조건 A | 롤백 준비 → V1 감지 → 디버깅 포트 차단 → 롤백 완료 |
| 조건 B | 업데이트 시작 → 설치 완료 → 업데이트 완료 → V1 감지 → 디버깅 포트 차단 → V2 거부 |
| 방어 실패 | 롤백 준비 → 공격 이미지 실행 중 (V1 라디오 화면이 켜짐) |

그 밖에, Pi2→Pi3 검증 결과를 SSH 응답이 아닌 **HMAC으로 서명한 CAN 프레임**으로 받는 기능이 있다(와이파이 방해·SSH 응답 위조로 가짜 PASS를 만들 수 없게 하기 위함, 가상 CAN `vcan0` 시험으로만 확인).
자세한 흐름·실행 명령·방어 범위는 [GATEWAY_INCIDENT_RESPONSE.md](docs/GATEWAY_INCIDENT_RESPONSE.md)에 있다.

## 실보드 결과

**시나리오 1** — [2026-11-05 실보드 결과](docs/IVI_FIELD_MONITOR_RESULTS_2026-11-05.md)의 **1회 실행 측정값**이다(반복 실험 아님).

| 구간 | 처리 지연 p99 | 최대 끊김 | 누락 |
|---|---:|---:|---:|
| V3 설치 후 지도 닫힘 | 9.8ms | 113ms | 0% |
| V3 지도 열림·실시간 워커 부하 | 1854ms | 2012ms | 15% |
| IVI V2 롤백 후 | 17.2ms | 154ms | 0% |

정차 중 롤백했고 V2를 약 62초 재검증해 `rolled_back`으로 끝났다. 이 표는 롤백 뒤 재검증이 있던 이전 스크립트의 결과다.

**포스터 시나리오(2026-11-30, 실보드 3대, 각 1회)** — Pi3가 잰 클러스터 처리 지연(`delay-log.csv`, 약 0.5초마다 한 번 읽음)이다. 문제 시작은 조건 A·방어 실패에서는 지도를 연 순간, 조건 B에서는 공격 순간이다.

| 실행 | 구간 | 읽은 횟수 | 평균 | 최댓값 | 100ms 초과 | 결과 |
|---|---|---:|---:|---:|---:|---|
| **조건 A** (지연 발생) | 문제 전 | 14 | 8.5ms | 16.7ms | 0 | 슬롯 A의 V1 감지, 포트 차단, 백업 V2로 복구, 롤백. 최종 **V2** |
| | 문제 중 | 23 | 158.9ms | 172.0ms | 23 | |
| | 문제 후 | 16 | 16.5ms | 145.2ms | 1 | |
| **조건 B** (지연 없음) | 문제 전 | 21 | 6.5ms | 14.5ms | 0 | 확정 직전 V1 감지, 슬롯 A만 복구, V3 유지, 이후 V2 제시는 버전 정책으로 거부. 최종 **V3** |
| | 문제 중 | 96 | 6.2ms | 13.7ms | 0 | |
| | 문제 후 | 25 | 7.2ms | 13.2ms | 0 | |
| **방어 실패** (복구 검사를 끈 시연용 장치) | 문제 전 | 16 | 12.7ms | 101.6ms | 1 | 공격이 성공해 V1 화면이 켜짐 |
| | 문제 중 | 29 | 160.2ms | 197.9ms | 27 | |
| | 문제 후 | 19 | 5.7ms | 7.9ms | 0 | |

조건 A의 "문제 후" 최댓값 145ms는 롤백 직후 클러스터가 V2로 돌아오는 순간의 값이다. 방어 실패의 "문제 전" 최댓값 101.6ms는 V3 설치 직후의 순간 값이다. 둘 다 원인을 따로 조사하지 않았다. 영상 3개와 지연 로그 3개는 작성자의 `캡스톤/영상` 폴더에 있다(저장소에는 올리지 않았다).

## 직접 실행해 보기

Linux, Python 3.10+. 보드 없이 시나리오 흐름을 볼 수 있다.

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e '.[dev,cockpit]'

# 전체 시험 (실보드 시험은 --hardware-config를 줄 때만 실행됨)
.venv/bin/python -m pytest -q

# 시나리오 2(슬롯 바꿔치기 → 백업으로 자동 복구)를 노트북 한 대에서
.venv/bin/python -m demo.run --output .demo/virtual-run

# 계기판 화면 흐름만 합성 데이터로 보기 (실제 OTA·CAN·CPU 부하는 실행하지 않음)
.venv/bin/python -m demo.local_cockpit_replay
```

| 하고 싶은 것 | 방법 |
|---|---|
| 최근 시험 결과 | **542개 통과, 35개 건너뜀, 합계 577개** (2026-11-30, 약 3분). 건너뛴 시험은 실보드 전용·컴파일된 Qt 앱·`vcan0`가 필요한 것이고 CI는 Qt·vcan 시험이 건너뛰어지지 않게 감시한다 |
| 실보드 시연 | `python -m bench.incident_field run CONFIG --output DIR --verdict real --screen --map-trigger pointer --scenario delay` (조건 A) 또는 `--scenario nodelay`(조건 B, 지도를 열지 않음. 끝나면 V3가 확정돼 새 기준선이 필요하다). `CONFIG`는 Git 밖 JSON. Pi2에는 마우스·터치가 없어 `pointer`가 가상 포인터(uinput)로 V3 화면의 지도 타일을 대신 누른다 |
| 방어 실패 시나리오 | 위 명령에 `--vulnerable`. Pi2의 복구 검사를 일부러 꺼서 공격이 성공하고 V1이 켜진다(시연용, 끝난 뒤 수동 복원 필요) |
| 시연 영상 녹화 | `python -m bench.record_demo CONFIG --output DIR [--scenario nodelay] [--vulnerable]` (Pi2 가상 화면을 보드에서 직접 녹화) |
| 실보드 사전 점검 | `python -m bench.preflight CONFIG` (읽기 전용). 보드 설정은 [PI_SETUP.md](docs/PI_SETUP.md), [THREE_BOARD_SETUP.md](docs/THREE_BOARD_SETUP.md), Qt 빌드는 [QT_CLUSTER.md](docs/QT_CLUSTER.md) |
| CI | 정적 검사·시험·Qt 빌드·서명 릴리스 생성은 [CI_CD.md](docs/CI_CD.md). 실보드 검증은 자동화에 포함하지 않았다 |

## 코드 지도

```text
CAPSTONE_OTA
├─ dashboard/              화면
│   ├─ ivi/                IVI 앱 (실행·지도 활성화·CPU 워커, V2/V3 조립)
│   ├─ qt_cluster/         클러스터 Qt/QML (CAN 수신 · 모델 반영 · 0x300 응답)
│   └─ cockpit/            Pi2 통합 모니터링 화면 (Cockpit.qml)
├─ capstone_ota/           핵심 로직
│   ├─ monitor/            Pi3 감시기: 프레임 짝 맞추기 · 창 지표 · 판정
│   ├─ probation.py        Pi2 시험 운영 감독 · 정차 대기
│   ├─ device.py · ivi.py  앱 A/B 상태 · 읽기 전용 백업 · 복구 · 트리 해시 검사
│   ├─ relay.py · bundle.py        Central 중계 · 서명 · 해시 검사
│   ├─ gateway.py · incident_responder.py   Pi1 게이트웨이 · 변조 감지 시 포트 차단
│   ├─ can_verdict.py      Pi2↔Pi3 판정을 CAN으로 인증 전달
│   └─ debug_port.py       정비 포트용 무인증 슬롯 쓰기 서비스 (공격 시험용)
├─ bench/                  실보드 시험 · 부하 측정 · 사전 점검(preflight) · 시연 오케스트레이션(incident_field)
├─ demo/                   노트북 단독 시연 (가상 호환성·슬롯 바꿔치기, 화면 재생)
├─ tests/                  단위 · 통합 · 실보드 시험
├─ docs/                   설계 · 결과 · 시행착오 기록
└─ legacy/                 초기 MQTT 구현 (보존용)
```

## 문서

| 종류 | 문서 |
|---|---|
| **설계·결과** | [GATEWAY_INCIDENT_RESPONSE](docs/GATEWAY_INCIDENT_RESPONSE.md) · [IVI_FIELD_MONITOR_RESULTS_2026-11-05](docs/IVI_FIELD_MONITOR_RESULTS_2026-11-05.md) · [VERIFICATION_RUNBOOK](docs/VERIFICATION_RUNBOOK.md) · [TEST_CASES](docs/TEST_CASES.md) · [OS_LEVEL_AB_DESIGN](docs/OS_LEVEL_AB_DESIGN.md) |
| **시행착오 기록** (실패와 수정 과정) | [11-05](docs/FAILURE_LOG_2026-11-05.md) · [11-12](docs/FAILURE_LOG_2026-11-12.md) · [11-17](docs/FAILURE_LOG_2026-11-17.md) · [11-19](docs/FAILURE_LOG_2026-11-19.md) |
| **알려진 한계·미해결** | [KNOWN_ISSUES](docs/KNOWN_ISSUES.md) |
| **역사적 기록** (삭제된 시나리오 설명이 섞여 있어 현재 실행 안내로 쓰면 안 됨) | [THREE_BOARD_RESULTS_2026-11-03](docs/THREE_BOARD_RESULTS_2026-11-03.md) · [VISUAL_MONITOR_RESULTS_2026-11-04](docs/VISUAL_MONITOR_RESULTS_2026-11-04.md) · [VIRTUAL_COMPATIBILITY](docs/VIRTUAL_COMPATIBILITY.md) · [architecture.html](docs/architecture.html) |

---

클러스터 화면은 자체 제작(`dashboard/qt_cluster/Cluster.qml`)이다. 글꼴 DM Sans는 SIL OFL
([`dashboard/qt_cluster/fonts/dmsans-OFL.txt`](dashboard/qt_cluster/fonts/dmsans-OFL.txt)).
지도 데이터: © OpenStreetMap contributors (ODbL), Overpass API로 받은 서울시청 일대 도로망.
