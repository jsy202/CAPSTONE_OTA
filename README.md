<div align="center">

<img src="docs/images/banner.jpg" alt="다중 ECU 환경에서의 OTA 소프트웨어 호환성 검증 및 자동 롤백 시스템" width="100%">

<h3>업데이트로 느려진 차는 스스로 되돌아가고,<br>되돌아갈 버전이 바꿔치기돼 있으면 스스로 고친다.</h3>

[![tests](https://github.com/jsy202/CAPSTONE_OTA/actions/workflows/tests.yml/badge.svg)](https://github.com/jsy202/CAPSTONE_OTA/actions/workflows/tests.yml) ![python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white) ![boards](https://img.shields.io/badge/Raspberry%20Pi%204B-×3-C51A4A?logo=raspberrypi&logoColor=white) ![can](https://img.shields.io/badge/CAN-500kbit%2Fs-1f6feb) ![qt](https://img.shields.io/badge/Qt%2FQML-cockpit-41CD52?logo=qt&logoColor=white) ![tests](https://img.shields.io/badge/tests-542%20passed-2ea44f)

[**시연 보기**](#-시연) · [**동작 원리**](#-동작-원리) · [**실보드 결과**](#-실보드-결과) · [**바로 실행**](#-바로-실행) · [**문서**](#-문서)

<img src="docs/images/demo-condition-a.gif" alt="조건 A 실보드 시연: 지연 발생 → 롤백 준비 → V1 감지 → 디버깅 포트 차단 → 롤백 완료" width="85%">

<sub>실제 보드 화면(2배속). 지도를 열자 계기판 지연이 100ms를 넘고 → 정차 → 슬롯 A의 V1을 잡아내 → 포트를 닫고 → 백업 V2로 롤백한다.</sub>

</div>

<br>

## ✨ 한눈에

<table>
<tr>
<td width="33%" valign="top">

### ⏱️ 지연을 잰다
검증 ECU(Pi3)가 CAN에서 계기판 **처리 응답 지연**을 직접 잰다. 100ms 초과가 10초 창 3번 연속이면 이상으로 확정한다.

</td>
<td width="33%" valign="top">

### ↩️ 스스로 되돌린다
이상이 확정되면 **차가 멈추기를 기다렸다가** 검증된 이전 버전(V2)으로 롤백한다. 사람 개입 없음.

</td>
<td width="33%" valign="top">

### 🛡️ 되돌릴 버전을 의심한다
롤백·확정 직전 슬롯의 **해시**를 확인한다. 취약 버전(V1)으로 바꿔치기돼 있으면 거부하고, 포트를 닫고, **읽기 전용 백업**으로 복구한다.

</td>
</tr>
</table>

> **왜 필요한가?** 업데이트가 계기판을 느리게 만들면 이전 버전으로 돌아가야 한다. 그런데 돌아갈 이미지가 이미 **보안 취약점이 있는 구버전으로 바뀌어 있다면**, 계기판을 살리는 과정에서 고쳤던 취약점까지 되살아난다.

<br>

## 🎬 시연

2026-11-30, **실제 보드 3대**에서 세 시나리오를 각 1회 실행해 녹화한 화면이다.

### 조건 A — 지연 발생 → 최종 **V2**

| ① 롤백 준비 | ② V1 감지 | ③ 디버깅 포트 차단 | ④ 롤백 완료 |
|:---:|:---:|:---:|:---:|
| <img src="docs/images/a-rollback-ready.jpg" width="220"> | <img src="docs/images/a-v1-detected.jpg" width="220"> | <img src="docs/images/a-port-closed.jpg" width="220"> | <img src="docs/images/a-rollback-done.jpg" width="220"> |
| 지연 확정, 정차 대기 | 슬롯 A 해시 불일치 | Pi2가 스스로 포트를 닫음 | 백업 V2로 복구 후 롤백 |

### 조건 B — 지연 없음 → 최종 **V3**

| ① V3 확정 직전 V1 감지 | ② 서명된 V2가 와도 거부 |
|:---:|:---:|
| <img src="docs/images/b-v1-detected.jpg" width="420"> | <img src="docs/images/b-v2-refused.jpg" width="420"> |
| 슬롯 A만 V2로 복구, 실행 중인 V3는 유지 | 버전 정책: 더 새로운 버전만 받는다 |

### 대조군 — 방어를 끄면?

<table>
<tr>
<td width="50%"><img src="docs/images/fail-v1-running.jpg"></td>
<td valign="middle">

복구 검사를 일부러 끈 장치에서는 롤백이 **바꿔친 V1을 그대로 실행**한다.
IVI가 V1 라디오 화면으로 바뀌고 계기판에 `공격 이미지 실행 중`이 뜬다.

→ 해시 확인이 없으면 롤백이 곧 공격 경로가 된다.

</td>
</tr>
</table>

<br>

## ⚙️ 동작 원리

<p align="center">
<img src="docs/images/poster-hardware.jpg" width="49%" alt="하드웨어 구성도">
<img src="docs/images/poster-slots.jpg" width="49%" alt="ECU별 역할과 슬롯 구성">
</p>

- **ECU1(Pi1)** 이 OTA 이미지를 받아 이더넷으로 ECU2에 전달하고, **ECU3(Pi3)** 가 CAN에서 계기판 지연을 판정한다.
- ECU2(Pi2)에는 슬롯 A·B와 **읽기 전용 백업 슬롯**이 있다. 백업은 갱신을 시작할 때만 쓰고 평소에는 쓰기를 막는다.

<table>
<tr>
<td width="50%" valign="top" align="center">
<img src="docs/images/poster-conditions.jpg"><br>
<b>V3 상태에 따른 처리</b>
</td>
<td width="50%" valign="top">

**공통 상황** — 리콜 정비 뒤 디버깅 포트가 열려 있고, 공격자가 슬롯 A의 V2를 **V1(보안 결함 버전)** 로 바꿔친다. 백업 슬롯의 V2는 그대로다.

**조건 A: 지연 발생**
V3가 계기판을 느리게 함 → Pi3가 확정 → 정차 → 롤백 직전 해시 확인 → V1 거부 · 포트 차단 · 백업 V2로 복구 → 롤백
➜ **최종 V2**

**조건 B: 지연 없음**
V3 정상 → 확정 직전 이전 슬롯 해시 확인 → V1 감지 · 슬롯 A만 V2로 복구 · V3 유지 → 이후 서명이 유효한 V2도 버전 정책으로 거부
➜ **최종 V3**

> 💡 "서명이 유효한가?"가 아니라 **"우리가 확정했던 바로 그것인가?"** 를 본다. 바꿔친 것이 정식 서명 릴리스여도 걸러진다.

</td>
</tr>
</table>

<details>
<summary><b>📐 데이터 흐름 자세히 보기</b></summary>

```mermaid
flowchart LR
  subgraph LAP["노트북"]
    SRV["릴리스 서버<br/>서명된 릴리스"]
  end
  subgraph P1["Pi1 Central"]
    GW["진단 게이트웨이 :7400"]
    RELAY["릴리스 중계"]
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

| 무엇 | 어떻게 | 경로 |
|---|---|---|
| 이미지(릴리스) | Pi1이 Ed25519 서명·해시를 검증·캐시한 뒤 HTTP로 Pi2에 전달 | 노트북 → Pi1 → Pi2 |
| 갱신 명령 | SSH로 `ivi-update` 실행(이미지는 나르지 않음) | Pi1 → Pi2 |
| 공격 이미지 | 게이트웨이(7400)가 받아 이더넷으로 정비 포트(7312)에 전달 | 노트북 → Pi1 → Pi2 |
| 지연 판정 | Pi3가 CAN을 직접 수신, Pi2 감독기가 SSH로 결과 조회 | Pi3 → Pi2 |

- **지연 계산:** Pi3가 자기 CAN 소켓에서 입력(`0x200`)과 응답(`0x300`)을 같은 카운터끼리 짝지어 커널 수신 시각 차로 잰다. 보드 간 시계 동기화가 필요 없다.
- **판정:** 10초 창, 5초 간격, 창 p99 ≤ 100ms가 주 기준. 같은 유형 위반이 3개 창 연속이면 확정. (100ms는 개발 기준이며 업계 표준이 아님)
- **부하:** V3의 지도를 열면 코어 수만큼 실시간 우선순위(`SCHED_RR`) 계산 워커가 돈다. 실제 지도 렌더링을 재현한 것은 아니다.
- **슬롯:** 앱 디렉터리 단위 A/B + 백업이다. OS 파티션·커널·부트로더 OTA가 아니다.
- **포트 차단:** 변조를 발견한 Pi2가 직접 닫고(`debug_port.closed`), Pi1 게이트웨이도 닫는다. 다시 열려면 정비 작업이 필요하다.

더 자세한 흐름과 방어 범위: [GATEWAY_INCIDENT_RESPONSE.md](docs/GATEWAY_INCIDENT_RESPONSE.md)

</details>

<br>

## 📊 실보드 결과

Pi3가 잰 계기판 처리 지연 평균(`delay-log.csv`, 약 0.5초마다 기록). 문제 시작은 조건 A·대조군은 지도를 연 순간, 조건 B는 공격 순간이다.

| 시나리오 | 문제 전 | 문제 중 | 문제 후 | 최종 |
|---|:---:|:---:|:---:|:---:|
| **조건 A** (지연 발생) | 🟢 8.5 ms | 🔴 **158.9 ms** | 🟢 16.5 ms | **V2** ✅ |
| **조건 B** (지연 없음) | 🟢 6.5 ms | 🟢 6.2 ms | 🟢 7.2 ms | **V3** ✅ |
| **대조군** (방어 끔) | 🟢 12.7 ms | 🔴 **160.2 ms** | 🟢 5.7 ms | **V1 실행** ❌ |

<details>
<summary>구간별 횟수·최댓값과 이전 측정</summary>

| 실행 | 구간 | 읽은 횟수 | 평균 | 최댓값 | 100ms 초과 |
|---|---|---:|---:|---:|---:|
| 조건 A | 전 / 중 / 후 | 14 / 23 / 16 | 8.5 / 158.9 / 16.5 ms | 16.7 / 172.0 / 145.2 ms | 0 / 23 / 1 |
| 조건 B | 전 / 중 / 후 | 21 / 96 / 25 | 6.5 / 6.2 / 7.2 ms | 14.5 / 13.7 / 13.2 ms | 0 / 0 / 0 |
| 대조군 | 전 / 중 / 후 | 16 / 29 / 19 | 12.7 / 160.2 / 5.7 ms | 101.6 / 197.9 / 7.9 ms | 1 / 27 / 0 |

조건 A "후"의 145ms는 롤백 직후 클러스터가 다시 뜨는 순간, 대조군 "전"의 101.6ms는 V3 설치 직후의 순간 값이다(원인 미조사).

**2026-11-05 시나리오 1 측정** ([결과 문서](docs/IVI_FIELD_MONITOR_RESULTS_2026-11-05.md)): 지도 닫힘 p99 9.8ms → 지도 열림·부하 1854ms → V2 롤백 후 17.2ms.

</details>

> [!NOTE]
> 학생 캡스톤 프로젝트이며 실차·양산 시스템이 아니다. 실보드 결과는 **각 1회 실행**이고 반복 측정이 아니다. 확인하지 못한 범위는 [KNOWN_ISSUES](docs/KNOWN_ISSUES.md)에 정리했다.

<br>

## 🚀 바로 실행

보드 없이 노트북 한 대로 흐름을 볼 수 있다. (Linux, Python 3.10+)

```bash
git clone https://github.com/jsy202/CAPSTONE_OTA.git && cd CAPSTONE_OTA
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,cockpit]'

.venv/bin/python -m demo.run --output .demo/virtual-run    # 슬롯 바꿔치기 → 백업으로 자동 복구
.venv/bin/python -m demo.local_cockpit_replay              # 계기판 화면 흐름(합성 데이터)
.venv/bin/python -m pytest -q                              # 542 passed, 35 skipped
```

<details>
<summary><b>🔧 실보드에서 실행하기</b></summary>

| 하고 싶은 것 | 명령 |
|---|---|
| 사전 점검(읽기 전용) | `python -m bench.preflight CONFIG` |
| 조건 A 시연 | `python -m bench.incident_field run CONFIG --output DIR --verdict real --screen --map-trigger pointer --scenario delay` |
| 조건 B 시연 | `... --scenario nodelay` (끝나면 V3가 확정돼 새 기준선 필요) |
| 대조군(방어 끔) | 위 명령에 `--vulnerable` (끝난 뒤 수동 복원 필요) |
| 영상 녹화 | `python -m bench.record_demo CONFIG --output DIR [--scenario nodelay] [--vulnerable]` |

`CONFIG`는 Git 밖의 JSON 설정 파일이다. Pi2에는 마우스·터치가 없어 `--map-trigger pointer`가 가상 포인터로 지도 타일을 누른다.
보드 설정은 [PI_SETUP](docs/PI_SETUP.md) · [THREE_BOARD_SETUP](docs/THREE_BOARD_SETUP.md), Qt 빌드는 [QT_CLUSTER](docs/QT_CLUSTER.md), CI는 [CI_CD](docs/CI_CD.md).

</details>

<br>

## 🗂️ 프로젝트 구조

```text
CAPSTONE_OTA
├─ capstone_ota/        핵심 로직
│   ├─ device.py        슬롯 A/B · 읽기 전용 백업 · 해시 확인 · 자동 복구
│   ├─ monitor/         Pi3 감시기: 프레임 짝 맞추기 · 창 지표 · 판정
│   ├─ probation.py     Pi2 시험 운영 감독 · 정차 대기
│   ├─ relay.py         Pi1 릴리스 중계 · 서명 검증
│   ├─ gateway.py       Pi1 진단 게이트웨이
│   └─ debug_port.py    정비 포트(공격 시험용, 변조 감지 시 닫힘)
├─ dashboard/           클러스터 · IVI · 통합 콕핏 화면 (Qt/QML)
├─ bench/               실보드 시연 · 지연 로그 · 영상 녹화
├─ demo/                노트북 단독 시연
└─ tests/               단위 · 통합 · 실보드 시험
```

<br>

## 📚 문서

| | |
|---|---|
| 🧭 **설계** | [GATEWAY_INCIDENT_RESPONSE](docs/GATEWAY_INCIDENT_RESPONSE.md) · [VERIFICATION_RUNBOOK](docs/VERIFICATION_RUNBOOK.md) · [TEST_CASES](docs/TEST_CASES.md) · [OS_LEVEL_AB_DESIGN](docs/OS_LEVEL_AB_DESIGN.md) |
| 📈 **결과** | [IVI_FIELD_MONITOR_RESULTS_2026-11-05](docs/IVI_FIELD_MONITOR_RESULTS_2026-11-05.md) |
| 🧪 **시행착오** | [11-05](docs/FAILURE_LOG_2026-11-05.md) · [11-12](docs/FAILURE_LOG_2026-11-12.md) · [11-17](docs/FAILURE_LOG_2026-11-17.md) · [11-19](docs/FAILURE_LOG_2026-11-19.md) |
| ⚠️ **한계** | [KNOWN_ISSUES](docs/KNOWN_ISSUES.md) |
| 🗄️ **옛 기록** | [THREE_BOARD_RESULTS](docs/THREE_BOARD_RESULTS_2026-11-03.md) · [VISUAL_MONITOR_RESULTS](docs/VISUAL_MONITOR_RESULTS_2026-11-04.md) · [VIRTUAL_COMPATIBILITY](docs/VIRTUAL_COMPATIBILITY.md) <sub>(삭제된 시나리오 포함, 현재 실행 안내 아님)</sub> |

<br>

<div align="center">

**Team SSG** · 국민대학교 미래자동차 COSS · WE-Meet

<sub>클러스터 화면 자체 제작 · 글꼴 DM Sans ([SIL OFL](dashboard/qt_cluster/fonts/dmsans-OFL.txt)) · 지도 데이터 © OpenStreetMap contributors (ODbL)</sub>

</div>
