# ClassControl

학원 및 교육용 Windows PC의 프로그램 실행과 웹사이트 접근을 일정에 따라 제한하는 관리 도구입니다.

Python 기반의 관리 서버와 Windows Service로 동작하는 Agent, 설치 및 서비스 관리를 위한 Manager로 구성됩니다. 별도의 데이터베이스 없이 서버에서 그룹별 정책을 관리할 수 있습니다.

![ClassControl 운영 화면](docs/dashboard.png)

---

## 소개

프로그래밍 실습과 같이 PC 사용이 필요한 수업에서는 학습에 필요한 프로그램과 웹사이트를 허용하면서 게임 등 수업과 관계없는 활동을 제한해야 하는 경우가 있습니다.

ClassControl은 교사가 직접 관리하는 차단 목록과 수업 일정을 여러 PC에 적용하기 위해 제작되었습니다. 학생의 인터넷 사용 이력을 분석하거나 화면을 감시하는 대신, 관리자가 지정한 정책을 클라이언트에서 적용하는 방식으로 동작합니다.

주요 목표:

* 수업 일정 및 그룹에 따른 PC 이용 제한
* 웹 관리 페이지를 통한 차단 목록 및 정책 관리
* Windows Service 기반의 자동 실행
* 서버 연결 장애 시 제한을 해제하는 Fail-open 설계
* 학생의 검색 기록, 방문 기록 및 화면을 수집하지 않는 구조


---

## 목차

1. [주요 특징](#주요-특징)
2. [사용 기술](#사용-기술)
3. [설치 및 실행 방법](#설치-및-실행-방법)
4. [사용 방법](#사용-방법)
5. [아키텍처 및 동작 방식](#아키텍처-및-동작-방식)
6. [프로젝트 구조](#프로젝트-구조)
7. [데이터 및 보안](#데이터-및-보안)
8. [알려진 한계](#알려진-한계)
9. [교육 환경에서의 사용에 관한 고려 사항](#교육-환경에서의-사용에-관한-고려-사항)
10. [개발 및 검증](#개발-및-검증)
11. [Credits & License](#credits--license)

---

## 주요 특징

* **프로그램 실행 제한:** 실행 파일 이름을 기준으로 지정된 프로세스를 종료합니다.
* **웹사이트 접근 제한:** Windows Hosts 파일을 이용하여 지정된 호스트명에 대한 신규 접근을 제한합니다.
* **카테고리 관리:** 게임, 커뮤니티 등 운영자가 정의한 분류별로 프로그램과 웹사이트 목록을 관리합니다.
* **그룹별 정책:** 그룹별 인증 토큰을 통해 서로 다른 PC 그룹에 다른 일정을 적용합니다.
* **주간 반복 일정:** 요일 및 시간에 따라 제한 카테고리를 적용합니다. 겹치는 일정의 제한 목록은 합산됩니다.
* **일시 허용:** 휴식 시간 등에 특정 그룹의 전체 또는 일부 카테고리 제한을 일정 시간 해제합니다.
* **전체 이용 허용:** 관리 페이지에서 모든 그룹의 일정 제한을 해제할 수 있습니다.
* **설치 패키지 생성:** 서버에 등록한 Agent와 Manager 실행 파일을 그룹별 설정 파일과 함께 ZIP으로 제공합니다.
* **장애 대응:** Agent가 서버와 정상적으로 통신하지 못하여 유효한 Lease를 잃으면 제한을 해제하도록 설계되었습니다.

---

## 사용 기술

### Client (Windows)

* C++20 / Win32 API
* Windows Service Control Manager (SCM)
* WinHTTP (HTTPS 통신)
* nlohmann/json (JSON 처리)
* Visual Studio / MSVC

### Server

* Python 3.13 (표준 라이브러리 기반 HTTP 서버)
* JSON 파일 기반 설정 및 정책 관리
* HTML / CSS / Vanilla JavaScript

### Infra (배포 환경)

* Linux / Podman (Rootless Container)
* systemd / Quadlet (선택)
* HTTPS 리버스 프록시 또는 Cloudflare Tunnel (별도 구성)

---

## 설치 및 실행 방법

서버는 Linux 컨테이너 환경, 클라이언트는 Windows x64 환경을 기준으로 설명합니다. 서버와 클라이언트의 실제 운영 환경에서 호환성을 먼저 확인하세요.

### 1. 서버 이미지 빌드

저장소를 다운로드하거나 클론한 뒤 서버 디렉터리에서 실행합니다.

```bash
cd ClassControl.Server
podman build -t localhost/classcontrol:1.1.0 .
```

### 2. 최초 서버 설정

```bash
mkdir -p ~/.config/classcontrol
chmod 700 ~/.config/classcontrol
umask 077
cp .env.example ~/.config/classcontrol/server.env
chmod 600 ~/.config/classcontrol/server.env
vi ~/.config/classcontrol/server.env
```

위 복사 명령은 **신규 설치용**입니다. 기존 운영 설정이 있다면 덮어쓰지 마세요.

환경 파일의 주요 설정은 다음과 같습니다. 예시 URL과 비밀번호는 실제 운영 환경에 맞게 변경하세요.

```dotenv
PUBLIC_URL=https://classcontrol.example.com
ADMIN_USER=admin
ADMIN_PASSWORD=REPLACE_WITH_YOUR_OWN_RANDOM_PASSWORD
COOKIE_SECURE=1
```

신규 설치에서는 기존 호환용 `CLIENT_TOKEN`을 별도로 지정할 필요가 없습니다. 그룹별 토큰은 관리 페이지에서 생성합니다.

### 3. 컨테이너 실행

```bash
podman run -d --name classcontrol \
  -p 127.0.0.1:7604:8080 \
  --env-file "$HOME/.config/classcontrol/server.env" \
  -v classcontrol-data:/data:Z,U \
  localhost/classcontrol:1.1.0

curl -fsS http://127.0.0.1:7604/health
```

외부 HTTPS 주소를 사용하려면 리버스 프록시 또는 터널을 `http://127.0.0.1:7604`에 연결합니다. 관리 페이지와 Agent API의 HTTPS 접근이 가능해야 합니다. 예시 도메인은 실제 서비스 주소가 아닙니다.

자동 시작이 필요한 경우 제공된 [`classcontrol.container`](ClassControl.Server/deploy/classcontrol.container)를 사용할 수 있습니다. 수동 실행과 Quadlet 실행을 중복하지 마세요.

### 4. Windows 클라이언트 준비

저장소의 Client Release 디렉터리에 제공된 Agent와 Manager 실행 파일을 사용하거나, 아래 절차에 따라 소스코드를 직접 빌드할 수 있습니다.

1. Visual Studio에서 `ClassControl.Client/ClassControl.slnx`를 엽니다.
2. `Release / x64` 구성으로 Agent와 Manager를 빌드합니다.
3. 관리 페이지의 서버 설정에서 Agent와 Manager 실행 파일을 한 쌍으로 등록합니다.
4. PC 그룹을 생성하고 해당 그룹의 설치 ZIP을 다운로드합니다.

설치 ZIP은 다음 세 파일로 구성됩니다.

```text
ClassControl.Agent.exe
ClassControl.Manager.exe
installconfig.ini
```

`installconfig.ini`에는 서버 주소와 그룹 인증 토큰이 포함됩니다. 공개 배포용 파일이 아니므로 대상 PC에만 전달하세요.

### 5. 클라이언트 설치 및 제거

대상 Windows PC에서 설치 ZIP을 압축 해제한 후 Manager를 관리자 권한으로 실행합니다.

![ClassControl Manager](docs/screenshots/client-manager.png)

Manager를 통해 Agent 서비스의 설치, 시작, 중지 및 제거를 수행할 수 있습니다. 설치된 Agent는 Windows 부팅 시 자동 실행되도록 등록됩니다.

| 항목 | 위치 |
| --- | --- |
| 서비스 이름 | `ClassControlAgent` |
| 실행 파일 | `C:\Program Files\ClassControl\` |
| 설정 파일 | `C:\ProgramData\ClassControl\config.ini` |
| 로그 | `C:\ProgramData\ClassControl\logs\` |

Chrome 및 Edge의 DNS 관련 정책이 설치 과정에서 변경됩니다. 기존 브라우저를 재시작해야 할 수 있습니다. 제거 시 ClassControl이 관리하는 해당 정책 값이 삭제되므로, 다른 관리 시스템에서 같은 값을 사용하는 PC에는 사전 검토 없이 설치하지 마세요.

---

## 사용 방법

### 1. 그룹 및 서버 설정

서버 설정에서 실제 HTTPS 주소를 확인하고 PC 그룹을 생성합니다. 그룹 토큰은 해당 그룹의 정책을 선택하는 데 사용됩니다. 설치 파일을 등록한 뒤 그룹별 설치 ZIP을 생성합니다.

![그룹 및 서버 설정](docs/screenshots/server-settings.png)

### 2. 카테고리 및 차단 목록 관리

카테고리를 추가하고 제한할 실행 파일 이름과 호스트명을 등록합니다. 예를 들어 `example-game.exe`, `games.example.com`과 같이 입력합니다. 실제 제한 대상은 수업 목적에 맞게 운영자가 선정합니다.

![카테고리 및 차단 목록](docs/screenshots/categories.png)

### 3. 주간 일정 설정

요일, 시작·종료 시각, 적용할 카테고리 및 대상 그룹을 지정합니다. 일정은 한국 표준시(KST)를 기준으로 합니다. 자정을 넘는 일정은 두 날짜로 나누어 등록합니다.

설정을 저장한 뒤 일정 제한을 활성화합니다. 기본 상태는 이용 허용(OPEN)이며, 그룹에 배정되지 않은 일정은 실행되지 않습니다.

### 4. 운영 상태 확인 및 일시 허용

운영 화면에서 연결된 PC와 정책 revision 동기화 상태를 확인합니다. 휴식 시간에는 대상 그룹을 선택하여 전체 또는 일부 카테고리를 일시 허용할 수 있습니다. 필요하면 전체 이용 허용 기능을 사용하여 일정 제한을 끕니다.

![일시 허용 설정](docs/screenshots/temporary-allow.png)

정책 변경 및 해제는 Agent의 다음 통신과 로컬 적용에 따라 반영됩니다. 동기화 표시는 Agent가 보고한 정책 revision의 일치 여부이며, 실제 브라우저나 프로세스의 제어 성공을 서버가 직접 검사한 결과는 아닙니다.

---

## 아키텍처 및 동작 방식

```mermaid
flowchart LR
    Admin[관리자 브라우저] -->|HTTPS| Server[ClassControl Server]
    Server <--> Data[(JSON 설정 / 배포 파일)]
    Agent1[Windows Agent - 그룹 A] -->|Register / Heartbeat / Policy| Server
    Agent2[Windows Agent - 그룹 B] -->|Register / Heartbeat / Policy| Server
    Manager[Windows Manager] -->|설치 / 서비스 관리| Agent1
    Agent1 --> Local1[프로세스 / Hosts]
    Agent2 --> Local2[프로세스 / Hosts]
```

### 구성 요소

| 구성 요소 | 역할 |
| --- | --- |
| Server | 관리자 인증, 그룹·카테고리·일정 관리, 정책 계산 및 배포 |
| Agent | 서버 등록, Heartbeat, 정책 수신 및 Windows 로컬 제한 적용 |
| Manager | Agent 설치 및 제거, Windows Service 관리 |

### 통신 및 장애 대응

| API | 역할 |
| --- | --- |
| `POST /api/v1/register` | PC 등록 및 Lease 발급 |
| `POST /api/v1/heartbeat` | Lease 갱신 및 정책 revision 확인 |
| `GET /policy.json` | 현재 그룹 정책 조회 |
| `GET /health` | 서버 상태 확인 |

Agent는 기본 15초 간격으로 Heartbeat를 전송하고 정책 revision 변경을 확인합니다. 정책 API는 그룹 토큰에 따라 schema 1 정책을 반환합니다. Lease TTL은 60초입니다.

서버 장애 또는 네트워크 연결 문제로 Lease가 만료되면 Agent는 제한을 해제하도록 설계되어 있습니다. 인증 실패나 유효한 정책을 확보하지 못한 경우에도 Fail-open을 지향합니다. 서버 복구 후에는 다시 등록하여 현재 정책을 적용합니다.

이는 Agent가 정상적으로 실행되며 로컬 정리 작업에 성공한다는 전제의 동작입니다. Agent 자체가 비정상 종료되고 서비스 복구까지 실패하면 Hosts 변경 사항이 남을 수 있습니다.

---

## 프로젝트 구조

```text
classroom-control/
├── ClassControl.Client/
│   ├── ClassControl.slnx
│   ├── ClassControl.Agent/       # Windows Service 및 정책 적용
│   └── ClassControl.Manager/     # 설치 및 서비스 관리 GUI
├── ClassControl.Server/
│   ├── app.py                    # HTTP 서버 및 정책 관리
│   ├── recover.py                # 오프라인 계정·토큰 복구
│   ├── Containerfile
│   ├── .env.example
│   ├── admin.env.example
│   ├── deploy/                   # Quadlet 설정
│   ├── static/                   # 웹 관리 페이지
│   └── tests/                    # 서버 및 UI 테스트
├── docs/
├──Client Release/                # 클라이언트 릴리즈
├── .gitignore
└── README.md
```

---

## 데이터 및 보안

* 서버는 설정 및 정책을 `/data` 볼륨에 JSON 파일로 저장합니다. 업데이트 전 볼륨과 운영 설정을 백업하세요.
* 관리형 관리자 계정의 비밀번호는 PBKDF2-HMAC-SHA256(600,000회 반복, 무작위 Salt)으로 저장합니다. 최초 설정용 환경 파일에는 평문 비밀번호가 있을 수 있으므로 접근 권한을 제한하고, 관리형 계정 전환 후 서버 가이드에 따라 정리하세요.
* 그룹 토큰은 설치 설정 생성에 필요하므로 서버에 원문으로 보관됩니다. 토큰과 설치 ZIP은 비밀정보로 취급합니다. 그룹 토큰은 개별 PC의 강한 신원 인증을 제공하지 않습니다.
* 서버는 등록된 PC의 별칭, MAC 기반 Client ID 및 정책 동기화 상태 등 운영에 필요한 정보를 처리합니다. 학생의 검색어, 브라우저 방문 기록, 화면, 키 입력을 수집하는 기능은 제공하지 않습니다.
* 운영 설정 파일, 토큰, 설치 ZIP, 데이터 볼륨 및 백업은 공개 저장소에 포함하지 마세요. 스크린샷에도 실제 인증 정보와 PC 식별 정보가 나타나지 않도록 주의합니다.
* 관리 페이지 접근을 제한하고 HTTPS를 사용하세요. 설치 ZIP과 API 응답이 외부 캐시에 저장되지 않도록 프록시 설정을 확인합니다.

---

## 알려진 한계

### 이미 연결된 세션 및 로딩 완료된 콘텐츠

Hosts 기반 제한은 주로 호스트명 해석 단계에서 동작합니다. 이미 수립된 TCP/UDP 연결, 브라우저의 DNS 캐시 및 기존 연결은 정책 변경만으로 즉시 종료되지 않을 수 있습니다.

* **진행 중인 온라인 게임:** 매칭이 완료되어 게임 서버 또는 다른 플레이어와 P2P/PvP 세션을 유지하고 있다면, 로그인·매칭 도메인을 차단하더라도 진행 중인 게임이 종료되지 않을 수 있습니다. 해당 실행 파일 자체가 제한 대상이면 프로세스 종료 방식은 별도로 적용됩니다.
* **정적 웹 게임:** HTML, CSS, JavaScript, Canvas, WebGL, WebAssembly 등으로 구현된 게임은 필요한 리소스를 이미 내려받았다면 추가 네트워크 요청 없이 계속 실행될 수 있습니다. 사이트 접근을 차단해도 이미 로딩된 페이지의 실행을 중지하지는 않습니다.
* **기존 브라우저 연결:** 캐시나 연결 재사용에 따라 정책 반영이 지연될 수 있습니다. 필요에 따라 브라우저 재시작이 요구될 수 있습니다.

따라서 웹사이트 제한은 가능한 한 수업 시작 전 적용하여 신규 접속 단계에서 제한하는 용도로 사용하는 것이 적절합니다.

### 차단 목록 방식의 한계

* 등록되지 않은 사이트, 대체 도메인 및 하위 도메인은 별도 제한이 필요합니다. Hosts 방식은 URL 경로 단위나 와일드카드 차단을 제공하지 않습니다.
* 프로세스 제한은 실행 파일 이름을 기준으로 하므로 이름 변경이나 다른 실행 경로에 대한 완전한 통제를 보장하지 않습니다.
* Chrome 및 Edge의 DNS 정책을 변경하지만 모든 브라우저와 네트워크 애플리케이션의 DNS 동작을 제어하지는 않습니다.
* 스마트폰, 개인 태블릿 및 Agent가 설치되지 않은 기기는 통제 대상이 아닙니다.
* Agent의 비정상 종료와 서비스 복구 실패가 동시에 발생하면 로컬 제한이 남을 수 있습니다. 운영자는 서비스 상태와 Hosts 파일을 확인할 수 있어야 합니다.
* 기존 조직의 브라우저 DNS 정책과 충돌할 수 있으며, 제거 시 이전 정책 값을 자동 복원하지 않습니다.

---

## 교육 환경에서의 사용에 관한 고려 사항

ClassControl은 수업과 관계없는 활동에 대한 접근을 제한하기 위해 제작되었지만, **접근을 차단하는 것과 학생이 수업에 집중하는 것은 서로 다른 문제입니다.**

특정 게임이나 웹사이트를 차단하더라도 학생은 다른 사이트나 스마트폰을 이용할 수 있으며, 제한 자체가 학습 동기나 이해도를 높여 주지는 않습니다. 학생의 자율성, 수업 방식, 과제 난이도 및 학습 환경을 함께 고려해야 합니다.

이러한 통제 방식이 해당 교육 환경에서 적절한 방법인지 운영자와 교사가 판단한 후 사용하기 바랍니다. 제한 목적과 범위를 학생에게 설명하고, 수업에 필요한 자료가 잘못 차단되었을 때 해제할 수 있는 절차를 마련하는 것을 권장합니다.

관리 권한이 있는 교육용 PC에 한하여 사용하고, 관련 법령과 기관의 개인정보 보호 및 기기 이용 정책을 준수하세요. 학생의 과거 방문 기록을 일괄 추출하기보다는 공개 사이트 목록이나 교사가 수업 중 직접 확인한 정보를 바탕으로 필요한 제한 목록을 관리하는 방식을 권장합니다.

---

## 개발 및 검증

서버 테스트는 `ClassControl.Server` 디렉터리에서 실행합니다.

```bash
python -m py_compile app.py recover.py tests/*.py
python tests/smoke.py
python tests/release.py
node --check static/app.js
node tests/ui_logic.js
node tests/server_ui_logic.js
```

브라우저 자동화 테스트는 별도의 Playwright 및 Chromium 환경이 필요합니다. 실제 Windows 설치·제거, 재부팅, 정책 적용 및 장애 복구는 테스트 PC에서 별도로 확인하세요.

---

## Credits & License

* [nlohmann/json](https://github.com/nlohmann/json) — MIT License, C++ JSON 처리 라이브러리
* [Python](https://www.python.org/) — 서버 런타임
* [Podman](https://podman.io/) — 컨테이너 실행 환경

본 프로젝트는 [MIT License](./LICENSE)에 따라 배포됩니다.

외부 라이브러리 및 구성 요소에는 각각의 라이선스가 적용됩니다.
