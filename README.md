# NoShut — 모니터링 대상 서비스 (웹 · 앱 · DB)

Prometheus·Grafana 기반 서버 장애 감지 및 단계별 자동 복구 시스템에서 **감시당하는 쪽**이에요.
방명록 서비스 하나를 웹(nginx) → 앱(Flask) → DB(MySQL) 3계층으로 띄웁니다.

```
사용자 ──:80──▶ [web: nginx] ──▶ [app: Flask :5000] ──▶ [db: MySQL :3306]
                     │                  │                      │
              nginx-exporter:9113   /metrics            mysqld-exporter:9104
```

## 실행

```bash
cp .env.example .env        # 비밀번호 바꾸기
docker compose up -d --build
docker compose ps           # 전부 healthy인지 확인
```

브라우저에서 `http://localhost` → 방명록이 뜨면 성공.

처음부터 다시 하려면 (DB 데이터까지 삭제): `docker compose down -v`

## 팀원용 연동 정보

### 컨테이너 / 네트워크
| 서비스 | 컨테이너 내부 주소 | 외부 노출 | 네트워크 |
|---|---|---|---|
| web | `web:80`, 상태: `web:8080/stub_status` | `:80`만 | front, back |
| app | `app:5000` | 없음 | back |
| db | `db:3306` | 없음 | back |
| nginx-exporter | `nginx-exporter:9113/metrics` | 없음 | back |
| mysqld-exporter | `mysqld-exporter:9104/metrics` | 없음 | back |

Prometheus·Grafana·복구 서버는 **`back` 네트워크에 붙이면** 위 주소로 전부 접근할 수 있어요.
같은 compose 파일에 서비스로 추가하면 됩니다 (`networks: [back]`).

### Prometheus 수집 대상 (문성준)
```yaml
scrape_configs:
  - job_name: app
    static_configs: [{ targets: ["app:5000"] }]
  - job_name: nginx
    static_configs: [{ targets: ["nginx-exporter:9113"] }]
  - job_name: mysql
    static_configs: [{ targets: ["mysqld-exporter:9104"] }]
```
blackbox_exporter로 전체 경로를 확인하려면 `http://web/health`를 찌르면 됩니다 (web → app → db).
컨테이너별 CPU·메모리는 cAdvisor를 추가하는 걸 추천해요.

### 헬스체크 엔드포인트
| 경로 | 용도 | 응답 |
|---|---|---|
| `GET /health` (web 경유 가능) | 앱 + DB 상태 | 정상 `200`, DB 실패 `503` |
| `GET /livez` (내부 전용) | 앱 프로세스 생존 | `200` |

`/health` 응답 예시:
```json
{ "status": "ok", "app": "ok", "db": "ok", "db_latency_ms": 1.8 }
{ "status": "fail", "app": "ok", "db": "fail", "db_latency_ms": 2003.4, "db_error": "..." }
```
→ **응답이 아예 없으면 web 또는 app 문제, 503 + `db: fail`이면 DB 문제**로 구분할 수 있어요.

### 앱 메트릭 (`app:5000/metrics`)
| 메트릭 | 설명 |
|---|---|
| `noshut_http_requests_total{method,endpoint,status}` | 요청 수 |
| `noshut_http_request_seconds{endpoint}` | 응답 시간 히스토그램 |
| `noshut_db_up` | 마지막 헬스체크 기준 DB 상태 (1/0) |
| `noshut_fault_*` | 장애 유발 상태 (시연 확인용) |

### 로그 위치 (duskwest — 재시작 전 로그 수집용)
| 서비스 | 위치 |
|---|---|
| web | `./logs/nginx/access.log`, `./logs/nginx/error.log` |
| app | `docker compose logs app` |
| db | `docker compose logs db`, 느린 쿼리: 컨테이너 안 `/var/lib/mysql/slow.log` |

### 재시작 방식
모든 서비스에 **`restart: "no"`** 를 걸어뒀어요. Docker가 알아서 살리면 우리 복구 시스템이 할 일이 없어지기 때문이에요.
복구 서버는 `docker compose restart <서비스>` 또는 Docker API로 재시작하면 됩니다.
설정 롤백용 설정 파일: `web/nginx.conf`, `db/conf/my.cnf`

## 장애 유발 (시연·테스트용)

```bash
./scripts/chaos.sh stop app       # 서비스 중단
./scripts/chaos.sh cpu 60         # CPU 부하 60초
./scripts/chaos.sh leak 300       # 메모리 300MB 점유
./scripts/chaos.sh slow 5000      # 응답 5초 지연
./scripts/chaos.sh reset          # cpu/leak/slow 초기화
./scripts/chaos.sh break-nginx    # 설정 오류 → 재시작해도 안 살아남
./scripts/chaos.sh fix-nginx      # 원상 복구
```

| 시나리오 | 기대 동작 |
|---|---|
| `stop app` | `/health` 무응답 → 재시작으로 복구 |
| `stop db` | `/health` 503, `db: fail` → 앱이 아니라 **DB를 재시작**해야 함 |
| `leak` 반복 | 메모리 증가 → 임계치 넘으면 재시작 |
| `cpu` | CPU만 높고 서비스 정상 → **알림만** (재시작 X) |
| `break-nginx` | 재시작 실패 반복 → 설정 롤백 또는 사람 호출 |

## 보안 메모
- 외부 노출은 web `:80` 하나. app·db·exporter는 내부망 전용
- `/debug`, `/metrics`, `/livez`는 nginx에서 외부 차단
- 시연 끝나면 `.env`에서 `DEBUG_ENDPOINTS=false`
- DB 계정 분리: 앱 계정은 `noshut` DB만, exporter 계정은 조회 권한만
- `.env`는 git에 올리지 않기

## TODO
- [ ] 디스크 가득 참 시나리오 (호스트 디스크를 채우지 않도록 크기 제한 볼륨으로 구현 필요)
- [ ] DNS 서버를 넣을지 팀에서 결정
- [ ] Prometheus·Grafana·복구 서버를 같은 compose에 합치기
