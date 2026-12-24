# 맥미니 서버 운영 (launchd · Tailscale)

웹 서버(`python -m server`)를 맥미니에서 **로그인 없이, 부팅하면 자동으로** 띄우고 관리하는 방법입니다(roadmap 4-1).
명령은 모두 맥미니의 터미널에서 **본인 계정으로** 실행합니다(`sudo`가 필요한 단계는 스크립트가 암호를 묻습니다).

전제(이미 해 둔 것): 저장소 `~/source-code/nexus/prod`, 가상환경 `~/source-code/nexus/prod/.venv`, 데이터 `~/source-code/nexus/data`,
로그 `~/source-code/nexus/logs`, KIS 키 `~/.config/nexus-trading/kis`, 저장소 루트의 `.env`(`NEXUS_*_DIR`, `NEXUS_WEB_PASSWORD` 등),
`web/dist` 빌드, 터미널에서 직접 띄웠을 때 노트북에서 접속되는 것까지 확인.

| 파일 | 역할 |
|---|---|
| `com.nexus-trading.server.plist.template` | LaunchDaemon 틀. 직접 고치거나 설치하지 않습니다 |
| `com.nexus-trading.llm.plist.template` | 로컬 LLM(Ollama) LaunchDaemon 틀 (9장) |
| `install.sh` | 설치 · 제거 · 상태 · 재시작 (`install` / `uninstall` / `status` / `restart` / `render`), 로컬 LLM은 `llm-install` / `llm-uninstall` / `llm-status` / `llm-render` |
| `deploy.sh` | 업데이트: `git pull` → `pip install` → 웹 빌드 → 재시작 |

> 이 스크립트들은 Windows 개발 PC에서 launchd로 실행해 볼 수 없어, 문법 검사와 plist 렌더링 테스트까지만 확인된 상태입니다.
> 처음 설치할 때 아래 순서대로 하나씩 실행하면서 결과를 확인해 주세요.

---

## 1. 설치

```sh
# 1) 터미널에서 직접 띄운 서버가 있으면 먼저 끕니다 (Ctrl+C). 포트 8765를 쓰고 있으면 설치가 멈춥니다.

# 2) 설치 — plist를 만들어 /Library/LaunchDaemons/에 넣고 서버를 시작합니다.
cd ~/source-code/nexus/prod
deploy/macos/install.sh install

# 3) 확인
deploy/macos/install.sh status
curl -s http://127.0.0.1:8765/api/health        # {"ok":true,"loaded":...}
```

`install.sh`가 하는 일:

- 실행 계정(지금 로그인한 계정), 홈 폴더, 저장소 경로, 로그 폴더(`paths.py`가 `.env`에서 읽은 `NEXUS_LOG_DIR`)를 알아내
  틀을 채웁니다. **plist를 손으로 고칠 필요가 없습니다.**
- `plutil -lint`로 검사한 뒤 `/Library/LaunchDaemons/com.nexus-trading.server.plist`(root 소유, 644)로 설치하고
  `launchctl bootstrap system`으로 등록합니다. 이미 설치돼 있으면 내리고 다시 올립니다(여러 번 실행해도 됩니다).
- 30초 안에 `/api/health`가 응답하는지 확인합니다.

설치된 서비스의 동작:

- **LaunchDaemon**(시스템 영역)이라 부팅하면 아무도 로그인하지 않아도 시작합니다. `UserName`이 본인 계정이라
  root가 아니라 본인 권한으로 돌고, 터미널에서 띄울 때와 같은 `~/source-code/nexus` 폴더와 KIS 키를 씁니다.
- 프로세스가 죽으면 launchd가 다시 띄웁니다(`KeepAlive`, 최소 30초 간격 `ThrottleInterval`).
- 비밀번호 · API 키는 plist에 없습니다. 서버가 저장소 루트의 `.env`를 직접 읽습니다. **`.env`를 바꾼 뒤에는
  `deploy/macos/install.sh restart`** 로 다시 시작해야 반영됩니다.
- 매분 :00에 시세를 갱신하고(접속자가 없어도), **매일 04:30에** `portfolio.db` · `custom_settings.json` ·
  `app_settings.json`을 `~/source-code/nexus/data/archive/auto_<시각>/`에 백업합니다(최근 7개 보관, 수동 백업 폴더는 지우지 않음).
  서버를 시작할 때는 가장 새 백업이 24시간보다 오래됐을 때만 하나 만듭니다. `dart.db`(약 110 MB)는 따로 **주 1회** 압축해서 `archive/dart_<시각>.db.gz`(약 21 MB, 최근 4개, 약 85 MB)로 남깁니다.
  되살릴 때는 서버를 멈추고 `gunzip -c dart_<시각>.db.gz > dart.db`로 풀어 데이터 폴더에 둡니다.
  이 백업은 **같은 디스크 안의 사본**입니다 — 디스크 고장에 대비하려면 Time Machine이나 외부 복사가 따로 필요합니다.

## 2. 전원 설정 (`pmset`)

서버가 잠들지 않고, 정전 뒤 전기가 돌아오면 스스로 켜지게 합니다.

```sh
sudo pmset -a sleep 0 disksleep 0      # 시스템 · 디스크 잠자기 끔 (화면은 꺼져도 됩니다)
sudo pmset -a autorestart 1            # 정전 후 전원이 돌아오면 자동으로 켜짐
sudo pmset -a womp 1                   # 네트워크 접근 시 깨우기
sudo pmset -a powernap 0               # (선택) Power Nap 끔

pmset -g                               # 확인: sleep 0, autorestart 1, womp 1
```

- 시스템 설정 > 에너지(에너지 절약)의 "정전 후 자동으로 시작", "네트워크 접근 시 깨우기"와 같은 설정입니다.
- **FileVault는 꺼 둡니다**(결정 사항). 켜져 있으면 재부팅 후 디스크 잠금 해제 화면에서 멈춰 서버가 뜨지 않습니다.
  확인: `fdesetup status` → `FileVault is Off.`
- macOS 자동 업데이트가 밤에 재부팅해도 서버는 부팅과 함께 다시 뜹니다.

## 3. Tailscale

서버는 `127.0.0.1:8765`만 듣고, Tailscale이 그 앞에서 HTTPS로 내 기기들에게만 열어 줍니다(포트 포워딩 · Funnel 없음).

### 3-1. `tailscale serve` 고정

```sh
tailscale serve --bg 8765              # 백그라운드로 계속 유지 (재부팅 후에도 자동 복구)
tailscale serve status                 # https://<맥미니이름>.<tailnet>.ts.net → http://127.0.0.1:8765 인지 확인
```

- `--bg`로 설정한 serve는 끌 때까지 유지되고, 재부팅하거나 Tailscale을 다시 시작해도 자동으로 이어집니다
  (Tailscale 문서 "Tailscale Serve"). `--bg` 없이 실행한 것은 터미널을 닫으면 끝납니다.
- 끄기: `tailscale serve reset`(전체 초기화) 또는 `tailscale serve --https=443 off`.
- `.env`에 `NEXUS_WEB_SECURE_COOKIE=1`을 두면 로그인 쿠키가 HTTPS에서만 전송됩니다(권장).
- 노트북에서 확인: `curl -s https://<맥미니이름>.<tailnet>.ts.net/api/health`

### 3-2. 로그인 없이 Tailscale이 떠야 합니다 — 설치 종류 확인

서버는 로그인 없이 뜨지만, **Tailscale도 로그인 없이 떠야** 재부팅 직후 노트북에서 접속됩니다. macOS용 Tailscale은
세 종류이고, Tailscale 문서(kb/1065 "macOS variants")의 표는 이렇게 적고 있습니다.

| 종류 | 로그인 전 실행 | `tailscale` 명령 위치 |
|---|---|---|
| Mac App Store 앱 | **안 됨**(샌드박스) | `/Applications/Tailscale.app/Contents/MacOS/Tailscale` |
| Standalone 앱(tailscale.com에서 받은 pkg) | **안 됨** | 앱 설정 > CLI integration에서 설치 → `/usr/local/bin/tailscale` |
| 오픈소스 `tailscaled`(CLI만) | **됨** | Homebrew 설치 시 `tailscale` |

즉 앱(두 종류 모두)을 쓰고 있다면 **재부팅 뒤 누군가 맥미니에 로그인하기 전까지는 Tailscale이 꺼져 있어** 접속이 안 됩니다.
선택지는 둘입니다.

**(가) 자동 로그인 + 지금 쓰는 앱 유지** — 가장 간단합니다. 시스템 설정 > 사용자 및 그룹 > "다음 사용자로 자동 로그인"에
본인 계정을 지정하고(FileVault가 꺼져 있어야 선택 가능), Tailscale 앱의 "로그인 시 실행"을 켭니다. 부팅 → 자동 로그인 →
Tailscale 시작. 단점: 맥미니 앞에 앉은 사람은 암호 없이 로그인된 화면을 보게 됩니다(화면 잠금을 짧게 설정해 두면 완화).

**(나) 오픈소스 `tailscaled`로 교체** — 진짜로 로그인 없이 뜹니다. Tailscale 문서는 이 종류를 "숙련된 macOS 관리자의
무인 설치에만 권장"한다고 적고, 자동 업데이트와 GUI가 없으며 "테스트가 덜 됐다"고 합니다.

```sh
# 기존 앱 제거: Tailscale.app 삭제 → 휴지통 비우기 → 재부팅 (문서가 종류를 바꿀 때 안내하는 절차)
brew install --formula tailscale
sudo brew services start tailscale     # 시스템 데몬으로 등록 (부팅 시 시작)
sudo tailscale up                      # 브라우저로 인증
sudo tailscale set --operator=$USER    # 이후 sudo 없이 tailscale 명령 사용
tailscale serve --bg 8765
tailscale serve status
```

- 이 종류는 MagicDNS가 동작은 하지만 맥미니 자신의 DNS 설정은 바꾸지 않습니다(위키 "Tailscaled on macOS").
  노트북에서 맥미니로 들어오는 접속에는 영향이 없습니다.
- 기기가 바뀐 것으로 등록되면 `ts.net` 주소(기기 이름)가 달라질 수 있으니, 관리 콘솔에서 이름을 확인하고
  옛 기기는 지웁니다. 키 만료(기본 180일)가 오면 접속이 끊기므로 관리 콘솔에서 이 기기의 "Disable key expiry"를
  켜 두는 것이 좋습니다.

> 확인하지 못한 것: 앱과 `tailscaled`를 함께 설치했을 때의 동작, 앱에서 `tailscaled`로 바꾸는 공식 절차는 문서에
> 명시돼 있지 않습니다(위 제거 절차는 App Store ↔ Standalone 전환용 안내입니다). 또 이 절차는 이 맥미니에서
> 실행해 본 것이 아닙니다. 먼저 (가)로 운영하고, 자동 로그인이 꺼림칙하면 (나)로 옮기는 것을 권합니다.

**어느 쪽이든 마지막에 꼭 재부팅 시험을 합니다**: 맥미니를 재시동하고 **로그인하지 않은 채**(가의 경우 자동 로그인에 맡긴 채)
2~3분 뒤 노트북에서 `https://<맥미니이름>.<tailnet>.ts.net`이 열리는지 확인합니다.

## 4. 상태 · 로그 보기

```sh
deploy/macos/install.sh status                         # launchd 상태(state, pid, 마지막 종료 코드)와 /api/health
launchctl print system/com.nexus-trading.server        # 자세히

tail -f ~/source-code/nexus/logs/server.log                        # 서버 로그 (5 MB마다 교체, 5개 보관)
tail -n 50 ~/source-code/nexus/logs/server.stderr.log              # 시작 실패 · 경고 · 예외 (launchd가 받는 출력)
ls -lt ~/source-code/nexus/data/archive | head                     # 자동 백업
```

- `state = running`과 `pid`가 보이면 정상입니다. `last exit code`가 0이 아니고 `runs`가 계속 늘면
  시작하자마자 죽는 것이니 `server.stderr.log`를 봅니다.
- `server.stdout.log` / `server.stderr.log` / `llm.log`는 5 MB를 넘으면 서버가 마지막 5 MB를 `.1` 파일로 남기고 비웁니다
  (시작할 때와 1분마다). 따로 비울 필요가 없습니다.

## 5. 업데이트

Windows PC에서 `master`에 push한 뒤 맥미니에서:

```sh
cd ~/source-code/nexus/prod
deploy/macos/deploy.sh            # git pull --ff-only → pip install → npm ci && npm run build → 재시작
deploy/macos/deploy.sh --test     # 재시작 전에 테스트(pytest)까지
```

- 어느 단계든 실패하면 **시작 전 버전으로 되돌립니다**: 소스(커밋), `requirements.txt` 패키지, 웹 화면. 재시작 전에 실패하면
  돌고 있던 서버는 건드리지 않고, 새 서버가 30초 안에 응답하지 않으면 옛 버전으로 다시 시작합니다(sudo 암호를 다시 물을 수 있음).
  `NOT deployed. <옛 커밋> is back`이 나오면 복구가 끝난 것입니다. 원인을 고쳐 푸시한 뒤 다시 실행하면 됩니다.
- 되돌리지 않는 것: 데이터 폴더(`portfolio.db`, `dart.db`, `.env`). 새 버전이 `dart.db`의 형식을 올린 뒤 되돌아왔다면 옛 버전은
  그 파일을 쓰지 않으므로 고친 버전을 배포할 때까지 DART 수집이 멈춥니다.
- 배포 중에 저장소 파일을 직접 고쳤다면 덮어쓰지 않고, 되돌리는 명령을 알려 줍니다. 받을 새 커밋이 없던 실행은 되돌아갈 버전이 없습니다.
- `--test`는 `requirements-dev.txt`가 설치돼 있어야 합니다(`.venv/bin/python -m pip install -r requirements-dev.txt`).
- `deploy/macos/`의 틀이 바뀐 업데이트라면 `deploy/macos/install.sh install`을 한 번 더 실행합니다(다시 설치).
- 재시작 중 10~30초쯤 접속이 끊기고, 브라우저는 자동으로 다시 연결합니다. `.env`에 `NEXUS_WEB_SECRET`이 없으면
  재시작할 때마다 로그인이 풀리니 값을 정해 둡니다.

## 6. 제거

```sh
deploy/macos/install.sh uninstall      # 서버를 멈추고 plist 삭제. 데이터 · 로그 · 저장소는 그대로
tailscale serve reset                  # (원하면) serve 설정도 제거
```

## 7. 문제 해결

| 증상 | 확인 · 조치 |
|---|---|
| `install`이 "port 8765 is in use"로 멈춤 | 터미널에서 띄운 서버가 남아 있음 → 그 터미널에서 Ctrl+C. 무엇이 쓰는지: `lsof -nP -iTCP:8765 -sTCP:LISTEN` |
| `status`에서 `runs`가 계속 늘고 응답 없음 | `tail -n 50 ~/source-code/nexus/logs/server.stderr.log`. 흔한 원인: `.env` 오타(`NEXUS_*_DIR`가 가리키는 변수가 없으면 시작을 멈춤), 가상환경에 패키지 누락(`.venv/bin/python -m pip install -r requirements.txt`) |
| 로그인 화면에서 비밀번호가 안 먹힘 | `.env`의 `NEXUS_WEB_PASSWORD` 확인 → `install.sh restart`. 설정이 없으면 아무도 로그인할 수 없음(`server.log`에 경고) |
| 맥미니에서는 되는데 노트북에서 안 열림 | `tailscale status`(맥미니가 online인지), `tailscale serve status`(8765로 연결돼 있는지). 재부팅 직후라면 3-2(로그인 전에는 Tailscale 앱이 꺼져 있음) |
| 재부팅 직후 지수 2개만 보이고 하단에 "네트워크 연결 대기 중" · "불러오기 실패 … 다음 시도 hh:mm:ss" | 서버가 Wi-Fi · DNS보다 먼저 떴을 때입니다. 시작 시 DNS를 최대 3분 기다리고, 그 뒤에도 빠진 시장은 30초 → 1 · 2 · 4 · 5분 간격으로 될 때까지 다시 받습니다(네트워크가 돌아오면 저절로 채워짐). 지수 몇 개만 빠졌으면 "지수 일부 없음 … · 다음 시도 hh:mm:ss"로 표시되고 그 지수만 같은 간격으로 다시 받습니다. 상태: `curl -s localhost:8765/api/health`의 `retry`. 계속 실패하면 `server.log`의 `Universe load missed …` 줄과 `scutil --dns` · `ping -c1 m.stock.naver.com` |
| 화면은 뜨는데 시세가 비어 있음 | `server.log`에서 KIS · Naver 오류 확인. KIS 키 폴더(`~/.config/nexus-trading/kis`)와 권한(`chmod 600 kis_*.txt`) |
| "Operation not permitted"로 파일을 못 읽음 | 데이터를 `~/Documents` · `~/Desktop` · `~/Downloads` · iCloud 폴더에 두면 macOS 개인정보 보호(TCC)가 백그라운드 프로세스를 막습니다. `~/source-code/nexus`처럼 홈 바로 아래에 둡니다 |
| 재부팅 후 서버가 안 뜸 | `fdesetup status`(FileVault가 켜져 있으면 잠금 해제 전에는 뜨지 않음), `ls -l /Library/LaunchDaemons/com.nexus-trading.server.plist`(root:wheel, 644인지), `launchctl print-disabled system \| grep nexus`(disabled면 `sudo launchctl enable system/com.nexus-trading.server` 후 재설치) |
| 저장소 폴더를 옮겼거나 계정 이름을 바꿈 | plist에 옛 경로가 들어 있음 → 새 위치에서 `deploy/macos/install.sh install` |
| 장부 · 기업 정보가 "unable to open database file", KIS 자동 반영 · DART도 실패 | 열린 파일 수가 한도에 닿았을 때입니다(2026-12-19, docs/ui.md 8.202: 상대가 끊은 Naver 연결이 쌓임). `curl -s localhost:8765/api/health`의 `open_files`(지금 열린 수)와 `connections`(매분 정리한 수)를 봅니다. 한도는 plist의 `NumberOfFiles` 4096 — 바뀐 틀이므로 그 업데이트 뒤 `install.sh install`을 한 번 실행해야 적용됩니다. 무엇이 열려 있는지: `lsof -p $(pgrep -f "python -m server" \| head -1) -a -d 0-65535 \| awk 'NR>1{print $5}' \| sort \| uniq -c`. 당장은 `install.sh restart`로 풀립니다 |
| 직접 띄워서 오류를 보고 싶음 | `install.sh uninstall` 후 `cd ~/source-code/nexus/prod/src && ../.venv/bin/python -m server`. 끝나면 다시 `install` |

멈출 때의 동작: launchd가 SIGTERM을 보내면 서버(uvicorn)는 분 단위 갱신 · 백업 루프를 취소하고 끝냅니다. 그때 진행 중이던
네트워크 호출이 30초(`ExitTimeOut`) 안에 끝나지 않으면 launchd가 강제 종료합니다. 백업은 임시 폴더에 만든 뒤 이름을
바꾸므로 도중에 꺼져도 반쯤 쓴 백업이 남지 않습니다.

## 8. DART 수집을 서버로 옮기기 (데스크톱 제거 A · B단계)

서버의 DART 자동 수집은 2026-12-18부터 **기본으로 켜져** 있습니다(`.env`에 `NEXUS_DART_SYNC=0`이 있을 때만 꺼짐;
`false` · `off` · `no`도 같음). PC에서 화면을 보려고 띄우는 대역 서버는 반드시 `NEXUS_DART_SYNC=0`으로 띄웁니다.
규칙은 예전 데스크톱 앱과 같습니다: 19시 이후 하루 한 번, 밀린 것이 있으면 1분 뒤 이어서, 하루 한도(19,000건)를 다 쓰면
멈췄다가 자정 1분 뒤 다시. 오늘 쓴 호출 수는 `dart.db` 안(`api_usage`)에 있어서 **DB와 함께 옮겨 갑니다**. 그래서
원칙은 하나입니다: **양쪽 수집을 모두 끈 상태에서 사본을 만들고, 옮긴 쪽만 켭니다.**
데스크톱 앱은 2026-12-18(B단계)에 삭제되어, PC에서 master를 받은 뒤에는 PC에 자동 수집이 없습니다. 그때부터 이
전환을 마칠 때까지는 **어디서도 DART를 수집하지 않습니다**(밀린 공시는 서버를 켠 뒤 따라잡습니다). 두 곳이 동시에 켜져 있으면
서로의 사용량을 몰라 한 키의 한도를 넘길 수 있습니다.

사본은 파일 복사가 아니라 **SQLite 백업**으로 만듭니다. `dart.db`는 WAL 모드라 최근 기록이 `dart.db-wal`에 남아 있을
수 있고, 본체만 복사하면 그 기록이 빠집니다. 백업은 WAL까지 합친 한 파일을 만듭니다.

**PC → 맥미니 (처음 옮길 때)**

1. **PC 수집 끄기**: B단계 이전 버전의 데스크톱 앱이 아직 켜져 있으면 닫습니다(이전 버전을 다시 켤 일이 있으면
   `custom_settings.json`에 `"dart_auto_sync": false`). CLI(`tools/dart_sync.py`)나 예약 작업도 돌지 않게 합니다.
2. **PC에서 사본 만들기** (저장소 폴더에서, 수집이 멈춘 상태):
   ```powershell
   .\.venv\Scripts\python.exe -c "import sqlite3; s=sqlite3.connect('dart.db'); d=sqlite3.connect('dart_copy.db'); s.backup(d); d.close(); s.close()"
   ```
3. **맥미니 서버 멈추고 옮기기**: `deploy/macos/install.sh uninstall`. 맥미니에 이미 `~/source-code/nexus/data/dart.db`가 있으면
   지우지 말고 이름을 바꿔 둡니다(`mv dart.db dart.db.before-$(date +%Y%m%d)`, `dart.db-wal` · `-shm`이 있으면 함께).
   `dart_copy.db`를 `~/source-code/nexus/data/dart.db`로 복사합니다. 응답 캐시 `cache/dart/`는 옮기지 않아도 됩니다.
4. **맥미니 `.env`**: `DART_API_KEY=...`를 넣고(`NEXUS_DART_SYNC=0` 줄이 있으면 지움) `deploy/macos/install.sh install`.
5. **확인**: 웹 화면 오른쪽 위 "최근 갱신" 왼쪽에 `DART …` 줄이 보입니다(첫 Universe 로드 뒤 10초에 시작).
   마우스를 올리면 새 공시 · 호출 수 · 오늘 남은 한도가 나옵니다. `grep -i dart ~/source-code/nexus/logs/server.log | tail`.
6. **백업**: 서버가 주 1회 `archive/dart_<시각>.db.gz`(최근 4개)를 만듭니다(이미 동작 중).

**맥미니 → PC (되돌릴 때)** — 순서가 중요합니다. PC를 먼저 켜면 맥미니가 오늘 쓴 호출 수를 모르는 채로 수집합니다.
PC에는 데스크톱 앱이 없으므로 PC 쪽 수집은 CLI(`tools/dart_sync.py --auto`)로 합니다.

1. **맥미니 수집 끄기**: `.env`에 `NEXUS_DART_SYNC=0`을 넣고 `deploy/macos/install.sh restart`.
   `grep -i dart ~/source-code/nexus/logs/server.log | tail`로 수집이 멈췄는지 봅니다(진행 중이던 수집은 재시작으로 끝남).
2. **맥미니에서 사본 만들기** (`~/source-code/nexus/data`에서):
   ```sh
   ~/source-code/nexus/prod/.venv/bin/python -c "import sqlite3; s=sqlite3.connect('dart.db'); d=sqlite3.connect('dart_copy.db'); s.backup(d); d.close(); s.close()"
   ```
3. **PC로 옮기기**: PC에서 DART CLI가 돌고 있지 않은 상태에서 PC의 `dart.db`(와 `-wal` · `-shm`)를
   `dart.db.before-<날짜>`로 바꿔 두고, `dart_copy.db`를 `dart.db`로 둡니다.
4. **PC 수집**: 저장소 폴더에서 `.\.venv\Scripts\python.exe tools\dart_sync.py --auto`(필요하면 Windows 작업
   스케줄러에 저녁 7시 이후 하루 한 번으로 등록). 한도 · 사용량은 옮긴 `dart.db`의 `api_usage`를 그대로 따릅니다.

## 9. 로컬 LLM (Ollama) — `docs/dart_llm_plan.md`

DART 사업부 자료 정제에 쓰는 로컬 LLM입니다. 웹 서버와 같은 방식의 LaunchDaemon(`com.nexus-trading.llm`)으로,
로그인 없이 부팅 시 시작하고 꺼지면 다시 뜹니다. **`127.0.0.1:11434`에서만 받습니다**(외부 공개 설정 없음).
한 번에 모델 하나(`OLLAMA_MAX_LOADED_MODELS=1`) · 요청 하나(`OLLAMA_NUM_PARALLEL=1`), 쓰지 않으면 10분 뒤 메모리에서 내립니다.
로그는 `~/source-code/nexus/logs/llm.log`, 모델은 `~/.ollama`에 있습니다.

**설치** (한 번):

```sh
cd ~/source-code/nexus/prod
brew services list | grep ollama          # started면 먼저: brew services stop ollama (로그인해야 뜨는 방식이라 쓰지 않음)
                                          # 메뉴 막대의 Ollama 앱도 켜져 있으면 종료합니다 (같은 포트)
deploy/macos/install.sh llm-install       # plist 설치 · 시작, 127.0.0.1:11434 응답 확인
ollama list                               # qwen4:35b-a3b 가 없으면: ollama pull qwen4:35b-a3b
.venv/bin/python tools/llm_check.py       # 연결 · 모델 · 짧은 JSON 응답 · 시간 · ollama ps
```

**확인 · 관리**:

```sh
deploy/macos/install.sh llm-status        # launchd 상태, brew services 중복 경고, Ollama 응답
ollama ps                                 # 올라간 모델 · 메모리
tail -n 50 ~/source-code/nexus/logs/llm.log
deploy/macos/install.sh llm-uninstall     # 내리기 (모델 파일은 그대로)
```

**설정** (`.env`, 없으면 기본값): `NEXUS_LLM_URL`(기본 `http://127.0.0.1:11434`, 루프백 주소만 허용),
`NEXUS_LLM_MODEL`(기본 `qwen4:35b-a3b`), `NEXUS_LLM_CTX`(기본 16384), `NEXUS_LLM_TIMEOUT_S`(기본 300),
`NEXUS_LLM_THINK`(기본 `false`: 답 전에 추론하지 않음. 첫 파일럿에서 추론이 JSON 한 건에 최대 26,000토큰 · 290초를 썼다).

**1단계 도구** (dart.db에는 쓰지 않음, 결과는 `report/`):

```sh
.venv/bin/python tools/dart_gaps.py                     # 기업 정보에 안 나오는 원인별 건수 → report/dart_gaps_<날짜>.md
.venv/bin/python tools/llm_pilot_segments.py -n 30      # S1 · S2 30건 판독 → report/llm_pilot_<날짜>.md
.venv/bin/python tools/llm_pilot_segments.py --regression          # 규칙 ok 58건 회귀
.venv/bin/python tools/llm_pilot_segments.py -n 30 --model qwen3.8:27b-mlx   # 비교 모델
```

| 증상 | 할 일 |
|---|---|
| `llm-install`이 "brew services"에서 멈춤 | `brew services stop ollama` 후 다시 |
| "port 11434 is in use" | 메뉴 막대 Ollama 앱 종료, 터미널의 `ollama serve` 종료 |
| `llm_check.py`가 연결 실패 | `llm-status`, `tail ~/source-code/nexus/logs/llm.log` |
| 모델 없음 | `ollama pull qwen4:35b-a3b` (36 GB) |

## 10. 뉴스 제목 수집 — `docs/news_llm_plan.md` 10.3 · 10.5

국내 종목의 뉴스 제목을 KIS에서 매일 밤 01:00에 받아 `news.db`에 6개월 보관합니다. **기본은 켬**이고,
화면 오른쪽 위 `계정 ▾` → `뉴스 제목 수집`에서 켜고 끕니다(재시작 없음). `.env`에는 설정이 없습니다.

**처음 배포한 날 한 번**(01:00 전에): 이미 받아 둔 제목(`cache/news_pilot`)을 옮깁니다. 하지 않으면 3개월 치를 다시 받습니다.

```sh
cd ~/source-code/nexus/prod
.venv/bin/python tools/news_import.py
```

**확인**: 같은 메뉴의 아래 줄, 또는 `curl -s http://127.0.0.1:8765/api/health`의 `"news"`.

**AI 분류**: 수집이 끝나면 로컬 LLM(9장)이 새 제목을 나눕니다(`news.labels`). 첫날은 40분 안팎, 그 뒤로는 몇 분입니다.
`unavailable`이면 `install.sh llm-status`로 LLM을 확인합니다. 15분마다 다시 시도하고, 그동안 화면은 규칙대로 보입니다.
표본 확인은 `tools/news_labels.py`(`docs/news_llm_plan.md` 10.8).
이어서 같은 사건의 묶음을 합칩니다(`tools/news_stories.py`, 10.11; 첫날은 1시간 안팎). 분류와 동시에 돌릴 수 없습니다.

**끄기**: 수집 중이면 바로 멈추고 받은 제목은 남습니다. 끈 동안은 6개월 정리도 하지 않습니다. 받은 자료까지
없애려면 서버를 멈춘 뒤 `news.db*`와 `archive/news_*.db.gz`, `cache/news_pilot/`을 지웁니다.

| `last_run.status` | 뜻 |
|---|---|
| `done` | 모두 받음 |
| `partial` | 일부 남음(`waiting` 구간 수). 다음 밤에 이어 받음 |
| `stopped` | 호출 한도나 연속 실패로 멈춤. 15분 뒤 다시 시도, 이유는 `server.log` |
| `cancelled` | 서버가 종료됐거나 화면에서 끔. 밤이면 다시 켜진 뒤 이어 받음 |
