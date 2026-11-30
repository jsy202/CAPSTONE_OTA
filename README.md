<div align="center">

<img src="docs/images/banner.jpg" alt="다중 ECU 환경에서의 OTA 소프트웨어 호환성 검증 및 자동 롤백 시스템" width="100%">

<h3>업데이트 후 계기판이 느려지면 알아서 이전 버전으로 돌아가고,<br>돌아갈 버전이 조작돼 있으면 알아서 복구합니다.</h3>

[![tests](https://github.com/jsy202/CAPSTONE_OTA/actions/workflows/tests.yml/badge.svg)](https://github.com/jsy202/CAPSTONE_OTA/actions/workflows/tests.yml) ![python](https://img.shields.io/badge/python-3.10%2B-3776AB?logo=python&logoColor=white) ![boards](https://img.shields.io/badge/Raspberry%20Pi%204B-×3-C51A4A?logo=raspberrypi&logoColor=white) ![can](https://img.shields.io/badge/CAN-500kbit%2Fs-1f6feb) ![qt](https://img.shields.io/badge/Qt%2FQML-cockpit-41CD52?logo=qt&logoColor=white) ![tests](https://img.shields.io/badge/tests-542%20passed-2ea44f)

[**시연 보기**](#-시연) · [**동작 원리**](#-동작-원리) · [**실보드 결과**](#-실보드-결과) · [**바로 실행**](#-바로-실행) · [**문서**](#-문서)

<img src="docs/images/demo-condition-a.gif" alt="조건 A 실보드 시연: 지연 발생 → 롤백 준비 → V1 감지 → 디버깅 포트 차단 → 롤백 완료" width="85%">

<sub>실제 보드 화면을 2배속으로 줄였습니다. 지도를 열면 계기판 지연이 100ms를 넘고, 차가 멈추면 슬롯 A의 V1을 찾아내 포트를 닫은 뒤 백업의 V2로 롤백합니다.</sub>

</div>

<br>

## ✨ 핵심 기능

<table>
<tr>
<td width="33%" valign="top">

### ⏱️ 응답 지연 감지
Pi3가 CAN 신호로 계기판의 **응답 시간**을 측정합니다. 100ms를 넘는 구간이 10초 단위로 3번 연속 나오면 이상으로 판단합니다.

</td>
<td width="33%" valign="top">

### ↩️ 자동 롤백
이상이 확인되면 **차가 멈출 때까지 기다린 뒤** 검증된 이전 버전(V2)으로 되돌립니다. 사람이 손댈 필요가 없습니다.

</td>
<td width="33%" valign="top">

### 🛡️ 복구 이미지 검증
되돌리기 직전에 이미지의 **해시**를 확인합니다. 취약한 구버전(V1)으로 바뀌어 있으면 실행을 막고, 디버깅 포트를 닫은 뒤 **읽기 전용 백업**으로 복구합니다.

</td>
</tr>
</table>

> **왜 필요할까요?**
> 업데이트 후 계기판이 느려지면 이전 버전으로 돌아가야 합니다. 그런데 돌아갈 이미지가 누군가에 의해 **취약한 구버전으로 바뀌어 있다면**, 계기판은 살아나도 이미 고쳐 둔 보안 취약점이 다시 살아납니다.

<br>

## 🎬 시연

2026년 11월 30일, 실제 보드 3대에서 세 가지 경우를 한 번씩 실행하며 녹화한 화면입니다.

### 조건 A: 지연이 생긴 경우 (최종 V2)

| ① 롤백 준비 | ② V1 감지 | ③ 디버깅 포트 차단 | ④ 롤백 완료 |
|:---:|:---:|:---:|:---:|
| <img src="docs/images/a-rollback-ready.jpg" width="220"> | <img src="docs/images/a-v1-detected.jpg" width="220"> | <img src="docs/images/a-port-closed.jpg" width="220"> | <img src="docs/images/a-rollback-done.jpg" width="220"> |
| 지연이 확인돼 정차를 기다림 | 슬롯 A의 해시가 맞지 않음 | Pi2가 직접 포트를 닫음 | 백업의 V2로 복구한 뒤 롤백 |

### 조건 B: 지연이 없는 경우 (최종 V3)

| ① V3 확정 직전 V1 감지 | ② 서명된 V2도 거부 |
|:---:|:---:|
| <img src="docs/images/b-v1-detected.jpg" width="420"> | <img src="docs/images/b-v2-refused.jpg" width="420"> |
| 슬롯 A만 V2로 복구하고 V3는 계속 실행 | 지금보다 낮은 버전은 받지 않음 |

### 비교: 방어 기능을 끄면

<table>
<tr>
<td width="50%"><img src="docs/images/fail-v1-running.jpg"></td>
<td valign="middle">

복구 검사를 일부러 끈 상태에서는 롤백할 때 **바꿔치기된 V1이 그대로 실행**됩니다.
IVI 화면이 V1의 라디오 화면으로 바뀌고, 계기판에는 `공격 이미지 실행 중`이 뜹니다.

해시를 확인하지 않으면 롤백 기능이 그대로 공격 통로가 되는 셈입니다.

</td>
</tr>
</table>

<br>

## ⚙️ 동작 원리

<p align="center">
<img src="docs/images/poster-hardware.jpg" width="49%" alt="하드웨어 구성도">
<img src="docs/images/poster-slots.jpg" width="49%" alt="ECU별 역할과 슬롯 구성">
</p>

- **ECU1(Pi1)** 은 OTA 이미지를 받아 이더넷으로 ECU2에 넘겨 주고, **ECU3(Pi3)** 는 CAN 신호를 보고 계기판이 느려졌는지 판단합니다.
- ECU2(Pi2)에는 슬롯 A, 슬롯 B와 **읽기 전용 백업 슬롯**이 있습니다. 백업은 업데이트를 시작할 때만 기록하고, 그 외에는 쓰지 못하게 막아 둡니다.

<table>
<tr>
<td width="50%" valign="top" align="center">
<img src="docs/images/poster-conditions.jpg"><br>
<b>V3 상태에 따른 처리</b>
</td>
<td width="50%" valign="top">

**공통 상황**
리콜 정비 후 디버깅 포트가 열린 채로 남아 있고, 공격자가 이 포트로 슬롯 A의 V2를 **보안 결함이 있는 V1**으로 바꿔 놓습니다. 백업 슬롯의 V2는 건드리지 못합니다.

**조건 A: 지연이 생긴 경우**
V3 때문에 계기판이 느려집니다. Pi3가 이를 확인하면 차가 멈추기를 기다렸다가 롤백을 시작합니다. 롤백 직전에 슬롯 A의 해시를 확인해 V1이면 실행을 막고, 포트를 닫고, 백업의 V2로 복구한 다음 롤백합니다.
➜ **최종 V2**

**조건 B: 지연이 없는 경우**
V3가 정상이라 그대로 확정합니다. 확정 직전에 이전 슬롯의 해시를 확인해 V1을 찾아내고, 슬롯 A만 V2로 복구합니다. V3는 계속 실행합니다. 이후 서명이 정상인 V2가 들어와도 지금보다 낮은 버전이라 받지 않습니다.
➜ **최종 V3**

> 💡 서명만 확인하면 정식으로 서명된 구버전은 걸러 낼 수 없습니다. 그래서 **우리가 확정했던 그 이미지와 똑같은지**를 해시로 비교합니다.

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

| 무엇을 | 어떻게 | 어디로 |
|---|---|---|
| 업데이트 이미지 | Pi1이 Ed25519 서명과 해시를 확인해 보관한 뒤 HTTP로 Pi2에 보냄 | 노트북 → Pi1 → Pi2 |
| 업데이트 명령 | SSH로 `ivi-update`를 실행 (이미지는 이 경로로 보내지 않음) | Pi1 → Pi2 |
| 공격 이미지 | 게이트웨이(7400)가 받아서 이더넷으로 정비 포트(7312)에 넘김 | 노트북 → Pi1 → Pi2 |
| 지연 판정 | Pi3가 CAN을 직접 받아 판정하고, Pi2가 SSH로 결과를 가져감 | Pi3 → Pi2 |

- **지연 측정:** Pi3가 자기 CAN 소켓으로 입력(`0x200`)과 응답(`0x300`)을 받아, 카운터가 같은 것끼리 짝지은 뒤 수신 시각 차이를 잽니다. 그래서 보드끼리 시계를 맞출 필요가 없습니다.
- **판정 기준:** 10초 구간을 5초마다 보면서, 구간의 p99 지연이 100ms 이하인지 확인합니다. 같은 종류의 위반이 3구간 연속이면 이상으로 확정합니다. 100ms는 이 프로젝트에서 정한 기준이고 업계 표준은 아닙니다.
- **부하 방식:** V3에서 지도를 열면 코어 수만큼 실시간 우선순위(`SCHED_RR`) 계산 작업이 돕니다. 실제 지도 렌더링을 재현한 것은 아닙니다.
- **슬롯 단위:** 앱 폴더 단위의 A/B와 백업입니다. OS 파티션, 커널, 부트로더를 바꾸는 OTA는 아닙니다.
- **포트 차단:** 변조를 찾아낸 Pi2가 직접 포트를 닫고(`debug_port.closed`), Pi1 게이트웨이도 닫습니다. 다시 열려면 정비 작업이 필요합니다.

자세한 흐름과 방어 범위는 [GATEWAY_INCIDENT_RESPONSE.md](docs/GATEWAY_INCIDENT_RESPONSE.md)에 정리해 두었습니다.

</details>

<br>

## 📊 실보드 결과

Pi3가 약 0.5초마다 기록한 계기판 처리 지연의 평균입니다(`delay-log.csv`). "문제 시작" 시점은 조건 A와 비교 실행에서는 지도를 연 순간, 조건 B에서는 공격한 순간입니다.

| 경우 | 문제 전 | 문제 중 | 문제 후 | 최종 |
|---|:---:|:---:|:---:|:---:|
| **조건 A** (지연 발생) | 🟢 8.5 ms | 🔴 **158.9 ms** | 🟢 16.5 ms | **V2** ✅ |
| **조건 B** (지연 없음) | 🟢 6.5 ms | 🟢 6.2 ms | 🟢 7.2 ms | **V3** ✅ |
| **비교** (방어 끔) | 🟢 12.7 ms | 🔴 **160.2 ms** | 🟢 5.7 ms | **V1 실행** ❌ |

<details>
<summary>구간별 측정 횟수와 최댓값, 이전 측정</summary>

| 실행 | 구간 | 측정 횟수 | 평균 | 최댓값 | 100ms 초과 |
|---|---|---:|---:|---:|---:|
| 조건 A | 전 / 중 / 후 | 14 / 23 / 16 | 8.5 / 158.9 / 16.5 ms | 16.7 / 172.0 / 145.2 ms | 0 / 23 / 1 |
| 조건 B | 전 / 중 / 후 | 21 / 96 / 25 | 6.5 / 6.2 / 7.2 ms | 14.5 / 13.7 / 13.2 ms | 0 / 0 / 0 |
| 비교 | 전 / 중 / 후 | 16 / 29 / 19 | 12.7 / 160.2 / 5.7 ms | 101.6 / 197.9 / 7.9 ms | 1 / 27 / 0 |

조건 A의 "후" 구간 최댓값 145ms는 롤백 직후 클러스터가 다시 켜지는 순간에, 비교 실행의 "전" 구간 101.6ms는 V3를 설치한 직후에 한 번 찍힌 값입니다. 두 값 모두 원인은 아직 조사하지 않았습니다.

**2026-11-05 시나리오 1 측정** ([결과 문서](docs/IVI_FIELD_MONITOR_RESULTS_2026-11-05.md)): 지도를 닫았을 때 p99 9.8ms, 지도를 열고 부하가 걸렸을 때 1854ms, V2로 롤백한 뒤 17.2ms.

</details>

> [!NOTE]
> 학생 캡스톤 프로젝트이며 실제 차량이나 양산용 시스템이 아닙니다. 실보드 결과는 **각각 한 번 실행한 값**이고, 반복 측정한 결과가 아닙니다. 확인하지 못한 부분은 [KNOWN_ISSUES](docs/KNOWN_ISSUES.md)에 정리해 두었습니다.

<br>

## 🚀 바로 실행

보드가 없어도 노트북 한 대로 전체 흐름을 볼 수 있습니다. (Linux, Python 3.10 이상)

```bash
git clone https://github.com/jsy202/CAPSTONE_OTA.git && cd CAPSTONE_OTA
python3 -m venv .venv && .venv/bin/pip install -e '.[dev,cockpit]'

.venv/bin/python -m demo.run --output .demo/virtual-run    # 슬롯 바꿔치기 → 백업으로 자동 복구
.venv/bin/python -m demo.local_cockpit_replay              # 계기판 화면 흐름(합성 데이터)
.venv/bin/python -m pytest -q                              # 542 passed, 35 skipped
```

<details>
<summary><b>🔧 실보드에서 실행하기</b></summary>

| 하고 싶은 일 | 명령 |
|---|---|
| 사전 점검(읽기만 함) | `python -m bench.preflight CONFIG` |
| 조건 A 시연 | `python -m bench.incident_field run CONFIG --output DIR --verdict real --screen --map-trigger pointer --scenario delay` |
| 조건 B 시연 | `... --scenario nodelay` (끝나면 V3가 확정되므로, 다시 하려면 새 기준 버전을 올려야 함) |
| 비교 실행(방어 끔) | 위 명령에 `--vulnerable` 추가 (끝난 뒤 직접 원래대로 되돌려야 함) |
| 영상 녹화 | `python -m bench.record_demo CONFIG --output DIR [--scenario nodelay] [--vulnerable]` |

`CONFIG`는 Git에 올리지 않는 JSON 설정 파일입니다. Pi2에는 마우스나 터치가 없어서, `--map-trigger pointer`가 가상 포인터로 지도 버튼을 대신 누릅니다.
보드 설정은 [PI_SETUP](docs/PI_SETUP.md)과 [THREE_BOARD_SETUP](docs/THREE_BOARD_SETUP.md), Qt 빌드는 [QT_CLUSTER](docs/QT_CLUSTER.md), CI는 [CI_CD](docs/CI_CD.md)를 참고하세요.

</details>

<br>

## 🗂️ 프로젝트 구조

```text
CAPSTONE_OTA
├─ capstone_ota/        핵심 로직
│   ├─ device.py        슬롯 A/B · 읽기 전용 백업 · 해시 확인 · 자동 복구
│   ├─ monitor/         Pi3 감시기: 프레임 짝 맞추기 · 구간 지표 · 판정
│   ├─ probation.py     Pi2 시험 운행 감독 · 정차 대기
│   ├─ relay.py         Pi1 업데이트 중계 · 서명 확인
│   ├─ gateway.py       Pi1 진단 게이트웨이
│   └─ debug_port.py    정비 포트(공격 시험용, 변조를 찾으면 닫힘)
├─ dashboard/           클러스터 · IVI · 통합 콕핏 화면 (Qt/QML)
├─ bench/               실보드 시연 · 지연 로그 · 영상 녹화
├─ demo/                노트북 한 대로 하는 시연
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
| 🗄️ **옛 기록** | [THREE_BOARD_RESULTS](docs/THREE_BOARD_RESULTS_2026-11-03.md) · [VISUAL_MONITOR_RESULTS](docs/VISUAL_MONITOR_RESULTS_2026-11-04.md) · [VIRTUAL_COMPATIBILITY](docs/VIRTUAL_COMPATIBILITY.md) <sub>(지금은 없는 시나리오가 섞여 있어 실행 안내로 쓰면 안 됨)</sub> |

<br>

<div align="center">

**Team SSG** · 국민대학교 미래자동차 COSS · WE-Meet

<sub>클러스터 화면 직접 제작 · 글꼴 DM Sans ([SIL OFL](dashboard/qt_cluster/fonts/dmsans-OFL.txt)) · 지도 데이터 © OpenStreetMap contributors (ODbL)</sub>

</div>
