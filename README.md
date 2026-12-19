# NoShut — 서버 장애 감지 및 단계별 자동 복구 시스템

큰 서버(호스트) 1대 안에 **웹 서버 · 파일 서버 · DB 서버** 3개를 Docker 컨테이너로 띄우고,
그 3개에서 생기는 장애를 감지하고 복구하는 프로젝트예요.

```
큰 서버 (호스트)
├─ 웹 서버   web (nginx) + web-app (Flask)  → 운영 대시보드와 자료실 API
├─ 파일 서버 file (file-api)                  → 첨부파일 저장 (용량 한도)
├─ DB 서버   db (MySQL 8.4)                   → 글과 파일 정보 저장
├─ 모니터링 Prometheus · Node Exporter · cAdvisor → 서비스·호스트·컨테이너 지표 수집
├─ Blackbox Exporter → 서비스별 응답과 웹 전체 경로 확인
├─ Grafana → 서비스·자원·복구 대시보드
└─ Prometheus 경보 → Alertmanager → recovery → 조치 결과 기록
```

```
사용자 ──:80──▶ [web: nginx] ──▶ [web-app: Flask] ──┬──▶ [file: file-api]  (첨부파일)
                                                   └──▶ [db: MySQL]       (글·파일 정보)
```

| 담당 | 역할 |
|---|---|
| 김동혁 | 웹·파일·DB 서버 구축, Compose 통합, 장애 시나리오 |
| 문성준 | Prometheus·Grafana 수집·시각화 |
| duskwest | 감지·복구 코드 |

## 실행 (Windows cmd 기준)

```cmd
copy .env.example .env
notepad .env
docker compose up -d --build
docker compose ps
```

- `.env`의 DB 비밀번호 3개와 Grafana 비밀번호는 최초 실행 전 **서로 다르게**, `$` 문자는 쓰지 않기
- web, web-app, file, db가 `healthy`가 되면 브라우저에서 접속
- 80번 포트를 다른 프로그램이 쓰고 있으면 `.env`에서 `WEB_PORT=8000`으로 바꾸고 `http://localhost:8000`
- Prometheus UI는 서버 안에서 `http://127.0.0.1:9090`으로 접근 (원격 접속은 SSH 터널 사용)
- [Grafana 대시보드](http://127.0.0.1:3000/d/noshut)는 최초 계정 `admin`과 `GRAFANA_ADMIN_PASSWORD`로 로그인합니다. 기존 `.env`에도 이 값을 추가하세요. 최초 실행 후에는 Grafana에서 비밀번호를 관리합니다.
- [Alertmanager](http://127.0.0.1:9093)에서 현재 경보를 확인합니다.

| 명령 | 설명 |
|---|---|
| `docker compose down` | 끄기 (데이터 유지) |
| `docker compose up -d` | 다시 켜기 |
| `docker compose down -v` | 끄고 **DB·파일 데이터까지 삭제** (DB 구조가 바뀌었을 때만) |
| `docker compose logs --tail 30 web-app` | 최근 로그 보기 (web, file, db도 가능) |
| `docker stats --no-stream` | 서버별 CPU·메모리 |

## 자동 복구 켜기

기본 실행은 **기록 전용**입니다. 복구 서버는 경보와 이력을 저장합니다.
실제 조치를 시연할 때만 아래 명령으로 실행하세요. 추가 설정은 recovery에 Docker 호스트 제어 권한을 부여합니다. 신뢰하는 실습 환경에서만 사용하세요.

```cmd
docker compose -f docker-compose.yml -f compose.recovery.yml up -d --build
docker compose logs -f recovery
```

기록 전용으로 돌아가려면 `docker compose up -d recovery`를 실행하세요. 같은 경보를 다시 받아도 과거 조치를 재실행하지 않으므로 모드 전환 후 새 장애로 시험하세요.
계획 정비 전에는 기록 전용으로 전환하세요. 자동 복구가 켜져 있으면 수동으로 중단한 서비스도 재시작됩니다.

### 복구 판정 및 확인

1. Prometheus가 15초마다 수집·평가합니다. Blackbox Exporter는 Nginx 첫 화면, 웹 앱·파일 서버의 `/livez`, DB TCP, Nginx를 거친 `/health`를 독립적으로 점검합니다.
2. 서비스 중단, 저장 한도 도달, 통합 응답 4초 초과는 30초 지속 시 경보가 발생합니다. 웹 앱 RSS 256 MiB 초과는 1분, CPU 1분 평균 0.8코어 초과는 30초가 기준입니다. 임계치를 바꿀 때는 `prometheus/alerts.yml`과 `recovery/actions.py`를 함께 확인하세요.
3. Alertmanager는 최초 그룹 대기 5초 뒤 내부 `POST /alerts`로 전달합니다. 복구 서버가 SQLite에 저장하고 별도 작업 스레드에서 실제 증상을 재확인합니다. 대기 중인 건은 DB, 파일, 웹 앱, Nginx 순으로 처리합니다.
4. 중단·메모리·지연은 해당 서비스만 최대 2회 재시작합니다. 저장 공간은 시연용 `.junk`만 정리합니다. CPU, 통합 상태 실패, 수집 실패는 알림만 기록합니다.
5. 같은 경보 ID와 시작 시각은 한 번만 처리합니다. 조치 후 5분 내 같은 서비스의 추가 조치는 차단합니다. 실패 또는 차단 시 `ManualIntervention` 경보를 확인하고 담당자가 직접 조치하세요. 외부 메신저 전송은 설정되어 있지 않습니다.

다음 명령으로 웹 장애 중에도 최근 100건을 확인합니다. `resolved`는 Alertmanager의 해제 통보 시각(Unix 초)이며 복구 직후에는 비어 있을 수 있습니다. 해제된 기록은 30일 뒤 다음 수신 때 정리합니다.

```cmd
docker compose exec -T recovery python -c "import requests; print(requests.get('http://127.0.0.1:8080/events').json())"
```

| 결과 | 의미 |
|---|---|
| `pending`, `running` | 대기, 처리 중 |
| `dry_run`, `notify`, `skipped` | 기록 전용, 알림 전용, 증상 해소 등으로 생략 |
| `restarted`, `cleaned` | 재시작 후 재확인 성공, 시연용 파일 정리 성공 |
| `cooldown`, `escalated` | 반복 조치 차단, 자동 조치 실패 또는 중단 |

### 테스트와 시연

Docker와 Python 3 환경에서 `python scripts/check.py`로 Compose 설정, Prometheus 규칙, Alertmanager 설정, 복구 단위 테스트를 검사합니다.
실제 시연은 자동 복구 모드에서 `docker compose stop db`로 시작하세요. 1~2분 동안 Grafana와 복구 로그에서 DB 장애와 `restarted`를 확인한 뒤 `curl http://localhost/health`에서 `db: ok`를 확인합니다. 웹 포트를 바꿨다면 해당 포트로 접속하세요.

## 모니터링

- Prometheus가 web-app, file, nginx-exporter, mysqld-exporter, Node Exporter, cAdvisor의 메트릭을 15초마다 수집합니다.
- Prometheus UI의 **Status → Targets**에서 각 수집 대상 상태를 확인할 수 있고, `up` 지표가 1이면 수집 성공, 0이면 실패입니다.
- Node Exporter는 내부 네트워크에서만 수집합니다. Docker Desktop에서는 Linux VM의 자원과 데이터 디스크를 표시합니다. 네트워크 지표는 컨테이너 기준입니다.
- cAdvisor는 Docker 및 호스트의 cgroup 정보를 읽기 위해 호스트 경로를 마운트하고 높은 권한으로 실행됩니다. 신뢰하는 서버에서만 사용하고, 8080 포트는 외부에 공개하지 마세요.
- Prometheus 데이터는 `prometheus-data` 볼륨에 저장되며 보관 기간은 15일, 최대 저장 크기는 2GB입니다.
- 서버 밖에서 Prometheus UI를 보려면 로컬 PC에서 SSH 포트 전달을 엽니다: `ssh -L 9090:127.0.0.1:9090 사용자@서버주소` 후 PC 브라우저에서 `http://127.0.0.1:9090`에 접속합니다.

## 화면

- **서버 운영 대시보드**에서 호스트, Nginx, 웹 앱, 파일, DB 상태를 15초마다 갱신합니다.
- **Grafana**에서 웹 서비스가 중단되어도 독립적으로 경보와 지표를 확인할 수 있습니다.
- **자료실 API**는 `/api/posts`와 `/api/files/<file_id>`로 게시물과 첨부파일을 다룹니다.

## 팀원용 연동 정보

### 컨테이너 주소 (`back` 네트워크)
| 서비스 | 내부 주소 | 외부 노출 |
|---|---|---|
| web | `web:80`, 상태: `web:8080/stub_status` | `:80`(또는 `WEB_PORT`)만 |
| web-app | `web-app:5000` | 없음 |
| file | `file:5000` | 없음 |
| db | `db:3306` | 없음 |
| nginx-exporter | `nginx-exporter:9113/metrics` | 없음 |
| mysqld-exporter | `mysqld-exporter:9104/metrics` | 없음 |
| Prometheus | `prometheus:9090` | `127.0.0.1:9090` (서버 로컬만) |
| cAdvisor | `cadvisor:8080/metrics` | 없음 |
| Node Exporter | `node-exporter:9100/metrics` | 없음 |
| Blackbox Exporter | `blackbox:9115/probe` | 없음 |
| Grafana | `grafana:3000` | 로컬 3000 |
| Alertmanager | `alertmanager:9093` | 로컬 9093 |
| recovery | `recovery:8080` | 없음 |

전체 수집 설정은 `prometheus/prometheus.yml`에 있습니다. Docker의 web 헬스체크는 nginx만 확인하며, 통합 상태는 Blackbox Exporter가 `http://web/health`로 확인합니다.

### 헬스체크
| 경로 | 설명 |
|---|---|
| `GET /health` (외부 가능) | 웹·파일·DB 통합 상태. 정상 200, 하나라도 실패 503. **2초 캐시** |
| `GET file:5000/health` (내부) | 파일 서버 쓰기 가능 여부 + 사용량. 가득 차면 503 |
| `GET web-app:5000/livez`, `file:5000/livez` (내부) | 프로세스 생존만 확인 |

```json
{"status":"ok","web":"ok","file":"ok","db":"ok",
 "file_latency_ms":3.1,"db_latency_ms":1.8,"file_disk_used_pct":12.4}
```
판단 기준: **응답 없음 → nginx 문제 / 502·504 → 웹 앱 문제 / 503 + `file`·`db` 값 → 해당 서버 문제**.
내부 오류 원문은 외부에 보여주지 않고 각 서버 로그에만 남겨요.

### 메트릭
| 메트릭 | 위치 | 설명 |
|---|---|---|
| `noshut_http_requests_total{method,endpoint,status}` | web-app | 요청 수 |
| `noshut_http_request_seconds{endpoint}` | web-app | 응답 시간 |
| `noshut_dependency_up{target="db"\|"file"}` | web-app | 웹 앱이 본 의존 서버 상태 (1/0) |
| `noshut_uploads_total{result}` | web-app | 업로드 결과 (`ok`, `storage_full`, `file_server_down`, `db_down` …) |
| `noshut_file_storage_used_bytes` / `_limit_bytes` | file | 저장 공간 사용량 / 한도 → **사용률 경고 규칙에 사용** |
| `noshut_file_writable` | file | 쓰기 가능 여부 (1/0) |
| `noshut_file_count` | file | 저장된 파일 수 |
| `noshut_fault_*` | web-app | 장애 유발 상태 (시연 확인용) |

### 복구 서버 참고 (duskwest)
- 감시 대상 4개 컨테이너는 **`restart: "no"`** (Docker가 알아서 살리지 않음). 복구 서버는 `unless-stopped`로 두세요.
- 서버 사이에 `depends_on`이 없어서 **어떤 순서로 재시작해도 서로를 죽이지 않아요.**
  nginx는 앱이 꺼져 있어도 시작되고, 앱이 살아나면 자동으로 다시 연결돼요. 권장 복구 순서: **DB → 파일 → 웹 앱 → nginx**
- 디스크 정리 조치: 시연용 쓰레기 파일은 `POST file:5000/debug/reset`으로 정리돼요.
- 로그 위치: nginx는 `./logs/nginx/`, 나머지는 `docker compose logs <서비스>`
- 롤백용 설정 파일: `web/nginx.conf`, `db/conf/my.cnf`

## 장애 시나리오 (`scripts/chaos.sh`, Windows는 Git Bash에서 실행)

```bash
./scripts/chaos.sh stop file      # 서비스 중단 (web | web-app | file | db)
./scripts/chaos.sh start file     # 다시 시작
./scripts/chaos.sh fill 300       # 파일 서버 저장 공간 채우기 (한도까지만)
./scripts/chaos.sh clean          # 채운 공간 정리
./scripts/chaos.sh cpu 120        # 웹 앱 CPU 부하
./scripts/chaos.sh leak 300       # 웹 앱 메모리 누수
./scripts/chaos.sh slow 5000      # 웹 앱 응답 지연
./scripts/chaos.sh reset          # cpu / leak / slow 초기화
./scripts/chaos.sh break-nginx    # nginx 설정 오류 (재시작해도 안 살아남)
./scripts/chaos.sh fix-nginx      # 원상 복구
```

| 시나리오 | 영향 | `/health` | 기대하는 복구 |
|---|---|---|---|
| `stop web` | 사이트 접속 불가 | 응답 없음 | nginx 재시작 |
| `stop web-app` | 대시보드 연결 끊김 | 502 | 웹 앱 재시작 |
| `stop file` | 파일 카드 장애. 목록은 보이고 **첨부 없는 글만** 올라감, 다운로드 실패 | 503, `file: fail` | 파일 서버 재시작 |
| `fill` | 파일 카드 장애, 저장 공간 100%, 업로드만 실패 | 503, `file: fail`, 사용률 100% | **재시작 X → 디스크 정리** |
| `stop db` | DB 카드 장애, 목록·업로드·다운로드 실패 | 503, `db: fail` | DB 재시작 (웹 앱은 건드리지 않기) |
| `cpu` | 정상 (느려질 수 있음) | 200 | **알림만** |
| `leak` | 정상 | 200 | 임계치 넘으면 웹 앱 재시작 |
| `slow 5000` | 응답 지연 | 200 가능 (nginx 제한 6초) | 지연 재확인 후 웹 앱 재시작 |
| `break-nginx` | 사이트 접속 불가 | 응답 없음 | 재시작 반복 실패 → **담당자 경보 후 수동 fix-nginx** |

## 보안 메모

- 외부 노출은 웹 포트 하나. web-app·file·db·exporter는 내부망 전용
- `/debug`, `/metrics`, `/livez`는 nginx에서 외부 차단. 시연이 끝나면 `.env`에서 `DEBUG_ENDPOINTS=false`
- nginx 요청 제한: API 초당 10회, 글 올리기 분당 6회, `/health` 초당 2회 (IP 기준, 초과 시 429)
- 첨부파일은 항상 **다운로드로만** 제공 (`attachment` + `nosniff`) → 업로드한 HTML·스크립트가 브라우저에서 실행되지 않음
- 파일 ID는 32자리 16진수만 허용 → 경로 조작(`../`) 차단
- DB 저장에 실패하면 파일 서버에 올린 파일도 되돌려서 고아 파일이 남지 않음
- 계정 분리: 앱 계정은 `noshut` DB만, exporter 계정은 조회 권한만. MySQL 헬스체크는 비밀번호를 쓰지 않음
- 장애 유발 기능에는 상한이 있음 (메모리 1024MB, CPU 300초, 지연 30초, 디스크는 한도까지만)
- `.env`는 git에 올리지 않기

## 폴더 구조

```
docker-compose.yml
.env.example
web/nginx.conf            리버스 프록시, 요청 제한, 내부 경로 차단
web/html/index.html       프론트엔드
web-app/app.py            자료실 API, 통합 헬스체크, 메트릭, 장애 유발
file/file_api.py          파일 저장 API, 용량 한도, 헬스체크, 메트릭, 디스크 채우기
db/init/01-schema.sql     posts 테이블
db/init/02-exporter-user.sh
db/conf/my.cnf
scripts/chaos.sh
recovery/                 경보 처리, 복구, 이력
prometheus/               수집 대상, 서비스 점검과 경보 규칙
alertmanager/             경보 전송
grafana/                  자동 등록할 대시보드와 데이터 소스
scripts/check.py          설정과 복구 테스트
```

## TODO
- [x] Grafana·Alertmanager 추가 (문성준)
- [x] 복구 서버 추가 (duskwest)
- [ ] 호스팅
