# NoShut — 서버 장애 감지 및 단계별 자동 복구 시스템

큰 서버(호스트) 1대 안에 **웹 서버 · 파일 서버 · DB 서버** 3개를 Docker 컨테이너로 띄우고,
그 3개에서 생기는 장애를 감지하고 복구하는 프로젝트예요.

```
큰 서버 (호스트)
├─ 웹 서버   web (nginx) + web-app (Flask)  → "자료실" 사이트 (글 + 첨부파일)
├─ 파일 서버 file (file-api)                  → 첨부파일 저장 (용량 한도)
├─ DB 서버   db (MySQL 8.4)                   → 글과 파일 정보 저장
├─ 모니터링 Prometheus · Node Exporter · cAdvisor → 서비스·호스트·컨테이너 지표 수집
└─ Grafana · Alertmanager · 복구 서버             ← 추가 작업 예정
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

- `.env`의 비밀번호 세 개는 **서로 다르게**, `$` 문자는 쓰지 않기
- web, web-app, file, db가 `healthy`가 되면 브라우저에서 접속
- 80번 포트를 다른 프로그램이 쓰고 있으면 `.env`에서 `WEB_PORT=8000`으로 바꾸고 `http://localhost:8000`
- Prometheus UI는 서버 안에서 `http://127.0.0.1:9090`으로 접근 (원격 접속은 SSH 터널 사용)

| 명령 | 설명 |
|---|---|
| `docker compose down` | 끄기 (데이터 유지) |
| `docker compose up -d` | 다시 켜기 |
| `docker compose down -v` | 끄고 **DB·파일 데이터까지 삭제** (DB 구조가 바뀌었을 때만) |
| `docker compose logs --tail 30 web-app` | 최근 로그 보기 (web, file, db도 가능) |
| `docker stats --no-stream` | 서버별 CPU·메모리 |

## 모니터링

- Prometheus가 web-app, file, nginx-exporter, mysqld-exporter, Node Exporter, cAdvisor의 메트릭을 15초마다 수집합니다.
- Prometheus UI의 **Status → Targets**에서 각 수집 대상 상태를 확인할 수 있고, `up` 지표가 1이면 수집 성공, 0이면 실패입니다.
- Node Exporter는 호스트 네트워크를 사용하므로 서버 방화벽/클라우드 보안 그룹에서 **9100 포트를 외부에 허용하지 마세요**.
- cAdvisor는 Docker 및 호스트의 cgroup 정보를 읽기 위해 호스트 경로를 마운트하고 높은 권한으로 실행됩니다. 신뢰하는 서버에서만 사용하고, 8080 포트는 외부에 공개하지 마세요.
- Prometheus 데이터는 `prometheus-data` 볼륨에 저장되며 보관 기간은 15일, 최대 저장 크기는 2GB입니다.
- 서버 밖에서 Prometheus UI를 보려면 로컬 PC에서 SSH 포트 전달을 엽니다: `ssh -L 9090:127.0.0.1:9090 사용자@서버주소` 후 PC 브라우저에서 `http://127.0.0.1:9090`에 접속합니다.

## 화면

- **실시간 상태**: 웹·파일·DB 카드 3개 (5초마다 확인). 장애가 나면 카드가 반전되고, 원인 서버를 확인할 수 없으면 점선으로 표시
- **자료실**: 글 + 첨부파일(최대 10MB) 올리기·내려받기. 서버가 멈추면 상황별 안내 문구
- **구조**: "어디가 멈추면 무엇이 멈추는지" 표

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
| Node Exporter | 호스트 네트워크 `:9100/metrics` | Compose 포트 매핑 없음; 방화벽에서 외부 차단 |

Grafana·복구 서버는 같은 compose에 서비스로 추가하고 `networks: [back]`을 붙이면 위 주소로 접근돼요.
따로 띄우려면 외부 네트워크 `noshut_back`에 연결하세요.

### Prometheus 수집 대상 (문성준)
```yaml
scrape_configs:
  - job_name: web-app
    static_configs: [{ targets: ["web-app:5000"] }]
  - job_name: file
    static_configs: [{ targets: ["file:5000"] }]
  - job_name: nginx
    static_configs: [{ targets: ["nginx-exporter:9113"] }]
  - job_name: mysql
    static_configs: [{ targets: ["mysqld-exporter:9104"] }]
```
- **blackbox_exporter로 `http://web/health`를 확인**하세요. web 컨테이너의 Docker 헬스체크는 nginx 자체만 보기 때문에,
  앱이 죽어도 `healthy`로 보여요. 서비스 전체 상태는 `/health`가 기준이에요.
- 컨테이너별 CPU·메모리는 cAdvisor 추가를 추천해요.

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
./scripts/chaos.sh cpu 60         # 웹 앱 CPU 부하
./scripts/chaos.sh leak 300       # 웹 앱 메모리 누수
./scripts/chaos.sh slow 5000      # 웹 앱 응답 지연
./scripts/chaos.sh reset          # cpu / leak / slow 초기화
./scripts/chaos.sh break-nginx    # nginx 설정 오류 (재시작해도 안 살아남)
./scripts/chaos.sh fix-nginx      # 원상 복구
```

| 시나리오 | 화면 | `/health` | 기대하는 복구 |
|---|---|---|---|
| `stop web` | 사이트 접속 불가 | 응답 없음 | nginx 재시작 |
| `stop web-app` | 웹 카드 장애, 파일·DB 확인 불가 | 502 | 웹 앱 재시작 |
| `stop file` | 파일 카드 장애. 목록은 보이고 **첨부 없는 글만** 올라감, 다운로드 실패 | 503, `file: fail` | 파일 서버 재시작 |
| `fill` | 파일 카드 장애 "저장 공간 가득 참", 업로드만 실패 | 503, `file: fail`, 사용률 100% | **재시작 X → 디스크 정리** |
| `stop db` | DB 카드 장애, 목록·업로드·다운로드 실패 | 503, `db: fail` | DB 재시작 (웹 앱은 건드리지 않기) |
| `cpu` | 정상 (느려질 수 있음) | 200 | **알림만** |
| `leak` | 정상 | 200 | 임계치 넘으면 웹 앱 재시작 |
| `slow 5000` | 웹 카드 장애 (504) | 504 | 원인 확인 후 재시작 |
| `break-nginx` | 사이트 접속 불가 | 응답 없음 | 재시작 반복 실패 → **설정 롤백 또는 사람 호출** |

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
```

## TODO
- [ ] Grafana·Alertmanager 추가 (문성준)
- [ ] 복구 서버 추가 (duskwest)
- [ ] 호스팅
