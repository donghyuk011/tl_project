"""NoShut 웹 서버의 애플리케이션 (자료실).

웹 서버 = nginx(앞단) + 이 Flask 앱. 글은 DB 서버에, 첨부파일은 파일 서버에 저장합니다.

- GET  /api/posts           : 글 목록
- POST /api/posts           : 글 + 첨부파일 올리기 (multipart/form-data)
- GET  /api/files/<file_id> : 첨부파일 내려받기
- GET  /health              : 웹·파일·DB 서버 통합 상태 (2초 캐시)
- GET  /livez               : 앱 프로세스 생존 확인 (Docker healthcheck용)
- GET  /metrics             : Prometheus 메트릭
- /debug/*                  : 시연용 장애 유발 (DEBUG_ENDPOINTS=true일 때만, 외부 차단)
"""
import logging
import math
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import pymysql
import requests
from flask import Flask, Response, g, jsonify, request, stream_with_context
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("noshut-web")

DB_CONFIG = dict(
    host=os.getenv("DB_HOST", "db"),
    port=int(os.getenv("DB_PORT", "3306")),
    user=os.getenv("DB_USER", ""),
    password=os.getenv("DB_PASSWORD", ""),
    database=os.getenv("DB_NAME", ""),
    connect_timeout=2,
    read_timeout=3,
    write_timeout=3,
    charset="utf8mb4",
    cursorclass=pymysql.cursors.DictCursor,
    autocommit=True,
    init_command="SET time_zone = '+00:00'",   # UTC로 주고받고 브라우저가 한국 시간으로 표시
)
FILE_URL = os.getenv("FILE_SERVER_URL", "http://file:5000")
PROMETHEUS_URL = os.getenv("PROMETHEUS_URL", "http://prometheus:9090").rstrip("/")
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_MB", "10")) * 1024 * 1024
DEBUG_ENABLED = os.getenv("DEBUG_ENDPOINTS", "false").lower() == "true"
ID_RE = re.compile(r"^[a-f0-9]{32}$")

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_FILE_BYTES + 1024 * 1024   # 본문(글) 여유분 1MB

# ───────────── Prometheus 메트릭 ─────────────
REQUESTS = Counter("noshut_http_requests_total", "HTTP 요청 수", ["method", "endpoint", "status"])
LATENCY = Histogram("noshut_http_request_seconds", "HTTP 응답 시간(초)", ["endpoint"])
DEP_UP = Gauge("noshut_dependency_up", "웹 서버가 본 의존 서버 상태 (1=정상)", ["target"])
UPLOADS = Counter("noshut_uploads_total", "첨부파일 업로드 결과", ["result"])
FAULT_LEAK_BYTES = Gauge("noshut_fault_leak_bytes", "장애 유발로 점유 중인 메모리(바이트)")
FAULT_SLOW_MS = Gauge("noshut_fault_slow_ms", "장애 유발로 추가된 응답 지연(ms)")
FAULT_CPU_ACTIVE = Gauge("noshut_fault_cpu_active", "CPU 부하 장애 유발 중 여부")


def db_conn():
    return pymysql.connect(**DB_CONFIG)


def err(code, status):
    """프론트가 상황별 안내를 보여줄 수 있도록 오류 코드만 돌려줌 (내부 오류 원문은 숨김)."""
    return jsonify(error=code), status


@app.errorhandler(413)
def too_large(_):
    return err("file_too_large", 413)


@app.before_request
def _before():
    g.start = time.perf_counter()
    if _slow_ms and request.path.startswith("/api/"):
        time.sleep(_slow_ms / 1000)


@app.after_request
def _after(resp):
    endpoint = request.url_rule.rule if request.url_rule else "unknown"
    if endpoint != "/metrics":
        REQUESTS.labels(request.method, endpoint, resp.status_code).inc()
        LATENCY.labels(endpoint).observe(time.perf_counter() - g.get("start", time.perf_counter()))
    return resp


# ───────────── 자료실 API ─────────────
@app.get("/api/posts")
def list_posts():
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, content, file_id, file_name, file_size, created_at "
                "FROM posts ORDER BY id DESC LIMIT 50"
            )
            rows = cur.fetchall()
    except pymysql.MySQLError as e:
        log.error("글 목록 조회 실패: %s", e)
        return err("db_down", 503)
    for r in rows:
        r["created_at"] = r["created_at"].isoformat() + "Z"
    return jsonify(rows)


def clean_filename(raw):
    """경로 부분과 제어 문자를 없앤 표시용 파일 이름 (한글은 유지)."""
    name = os.path.basename((raw or "").replace("\\", "/"))
    name = re.sub(r"[\x00-\x1f\x7f]", "", name).strip()
    return name[:200] or "file"


@app.post("/api/posts")
def create_post():
    name = (request.form.get("name") or "").strip()
    content = (request.form.get("content") or "").strip()
    if not (1 <= len(name) <= 30 and 1 <= len(content) <= 500):
        return err("invalid_input", 400)

    upload = request.files.get("file")
    file_id = file_name = file_size = None

    if upload and upload.filename:
        upload.stream.seek(0, os.SEEK_END)
        file_size = upload.stream.tell()
        upload.stream.seek(0)
        if file_size == 0:
            return err("empty_file", 400)
        if file_size > MAX_FILE_BYTES:
            return err("file_too_large", 413)

        file_id = uuid.uuid4().hex
        file_name = clean_filename(upload.filename)
        try:
            r = requests.put(f"{FILE_URL}/files/{file_id}", data=upload.stream,
                             headers={"Content-Length": str(file_size)}, timeout=(2, 30))
        except requests.RequestException as e:
            log.error("파일 서버 연결 실패: %s", e)
            UPLOADS.labels("file_server_down").inc()
            return err("file_server_down", 503)
        if r.status_code == 507:
            UPLOADS.labels("storage_full").inc()
            return err("storage_full", 507)
        if r.status_code != 201:
            log.error("파일 서버 저장 실패: HTTP %s", r.status_code)
            UPLOADS.labels("file_server_error").inc()
            return err("file_server_error", 502)

    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "INSERT INTO posts (name, content, file_id, file_name, file_size) "
                "VALUES (%s, %s, %s, %s, %s)",
                (name, content, file_id, file_name, file_size),
            )
            post_id = cur.lastrowid
    except pymysql.MySQLError as e:
        log.error("글 저장 실패: %s", e)
        if file_id:   # DB에 못 남겼으면 파일 서버에 올린 파일도 되돌림 (고아 파일 방지)
            try:
                requests.delete(f"{FILE_URL}/files/{file_id}", timeout=3)
            except requests.RequestException:
                log.error("고아 파일 정리 실패: %s", file_id)
        UPLOADS.labels("db_down").inc()
        return err("db_down", 503)

    if file_id:
        UPLOADS.labels("ok").inc()
    return jsonify(id=post_id, file_id=file_id), 201


@app.get("/api/files/<file_id>")
def download(file_id):
    if not ID_RE.match(file_id):
        return err("not_found", 404)
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT file_name FROM posts WHERE file_id = %s", (file_id,))
            row = cur.fetchone()
    except pymysql.MySQLError as e:
        log.error("파일 정보 조회 실패: %s", e)
        return err("db_down", 503)
    if not row:
        return err("not_found", 404)

    try:
        r = requests.get(f"{FILE_URL}/files/{file_id}", stream=True, timeout=(2, 30))
    except requests.RequestException as e:
        log.error("파일 서버 연결 실패: %s", e)
        return err("file_server_down", 503)
    if r.status_code != 200:
        r.close()
        return err("not_found" if r.status_code == 404 else "file_server_error",
                   404 if r.status_code == 404 else 502)

    # 업로드된 파일은 항상 "다운로드"로만 제공 (브라우저에서 HTML·스크립트가 실행되지 않도록)
    fname = row["file_name"]
    ascii_name = re.sub(r"[^A-Za-z0-9._-]", "_", fname) or "file"
    headers = {
        "Content-Disposition": f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(fname)}",
        "X-Content-Type-Options": "nosniff",
    }
    if "Content-Length" in r.headers:
        headers["Content-Length"] = r.headers["Content-Length"]
    return Response(stream_with_context(r.iter_content(64 * 1024)),
                    mimetype="application/octet-stream", headers=headers)


# ───────────── 통합 헬스체크 ─────────────
_pool = ThreadPoolExecutor(max_workers=2)
_health_lock = threading.Lock()
_health_cache = {"at": 0.0, "body": None, "status": 200}
HEALTH_TTL = 2.0   # 방문자가 많아도 DB·파일 서버 점검은 2초에 한 번만


def check_db():
    started = time.perf_counter()
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
        ok = True
    except pymysql.MySQLError as e:
        log.warning("헬스체크: DB 실패: %s", e)
        ok = False
    return ok, round((time.perf_counter() - started) * 1000, 1)


def check_file():
    started = time.perf_counter()
    disk = None
    try:
        r = requests.get(f"{FILE_URL}/health", timeout=2)
        ok = r.status_code == 200
        try:
            disk = r.json().get("disk_used_pct")
        except ValueError:
            pass
        if not ok:
            log.warning("헬스체크: 파일 서버 이상 HTTP %s", r.status_code)
    except requests.RequestException as e:
        log.warning("헬스체크: 파일 서버 연결 실패: %s", e)
        ok = False
    return ok, round((time.perf_counter() - started) * 1000, 1), disk


@app.get("/health")
def health():
    body, status = _health_snapshot()
    return jsonify(body), status


def _health_snapshot():
    if _slow_ms:
        time.sleep(_slow_ms / 1000)

    with _health_lock:
        if time.time() - _health_cache["at"] < HEALTH_TTL:
            return _health_cache["body"], _health_cache["status"]

        db_future = _pool.submit(check_db)
        file_future = _pool.submit(check_file)
        db_ok, db_ms = db_future.result()
        file_ok, file_ms, disk = file_future.result()
        DEP_UP.labels("db").set(1 if db_ok else 0)
        DEP_UP.labels("file").set(1 if file_ok else 0)

        # 오류 원문은 로그에만 남기고, 외부에는 상태만 공개
        body = {
            "status": "ok" if (db_ok and file_ok) else "fail",
            "web": "ok",
            "file": "ok" if file_ok else "fail",
            "db": "ok" if db_ok else "fail",
            "file_latency_ms": file_ms,
            "db_latency_ms": db_ms,
            "file_disk_used_pct": disk,
        }
        status = 200 if (db_ok and file_ok) else 503
        _health_cache.update(at=time.time(), body=body, status=status)
        return body, status


_dashboard_pool = ThreadPoolExecutor(max_workers=8)
_SERVICE_IDS = ("web", "web-app", "file", "db")


def _prometheus_query(expression):
    try:
        response = requests.get(
            f"{PROMETHEUS_URL}/api/v1/query",
            params={"query": expression},
            timeout=(1, 3),
        )
        response.raise_for_status()
        payload = response.json()
        if payload.get("status") != "success":
            return []
        return payload.get("data", {}).get("result", [])
    except (requests.RequestException, ValueError) as e:
        log.debug("Prometheus 조회 실패: %s", e)
        return []


def _sample_value(row):
    try:
        value = float(row["value"][1])
        return value if math.isfinite(value) else None
    except (KeyError, IndexError, TypeError, ValueError):
        return None


def _first_value(rows):
    return _sample_value(rows[0]) if rows else None


def _service_metric_values(rows):
    values = {}
    for row in rows:
        labels = row.get("metric", {})
        service = labels.get("container_label_com_docker_compose_service")
        if service not in _SERVICE_IDS:
            name = labels.get("name", "").strip("/")
            service = next(
                (sid for sid in _SERVICE_IDS
                 if re.search(r"(?:^|[-/])" + re.escape(sid) + r"-\d+$", name)),
                None,
            )
        value = _sample_value(row)
        if service in _SERVICE_IDS and value is not None:
            values[service] = values.get(service, 0.0) + value
    return values


@app.get("/api/dashboard")
def dashboard():
    health_body, _ = _health_snapshot()

    # Docker Desktop may expose its data disk without a root filesystem metric.
    def disk_query(field):
        metric = f"node_filesystem_{field}_bytes"
        return (
            f'sum({metric}{{job="host",mountpoint="/",fstype!~"tmpfs|overlay"}}) or '
            f'max({metric}{{job="host",mountpoint="/mnt/docker-desktop-disk"}})'
        )

    expressions = {
        "host_up": 'up{job="host"}',
        "host_cpu": '100 * (1 - avg(rate(node_cpu_seconds_total{job="host",mode="idle"}[1m])))',
        "memory_total": 'node_memory_MemTotal_bytes{job="host"}',
        "memory_available": 'node_memory_MemAvailable_bytes{job="host"}',
        "disk_total": disk_query("size"),
        "disk_available": disk_query("avail"),
        "uptime": 'node_time_seconds{job="host"} - node_boot_time_seconds{job="host"}',
        "load1": 'node_load1{job="host"}',
        "container_cpu": 'sum by (name) (rate(container_cpu_usage_seconds_total{image!=""}[1m])) * 100',
        "container_memory": 'container_memory_working_set_bytes{image!=""}',
        "web_requests": 'rate(nginx_http_requests_total{job="nginx"}[1m])',
        "app_latency": 'sum(rate(noshut_http_request_seconds_sum{job="web-app"}[5m])) / sum(rate(noshut_http_request_seconds_count{job="web-app"}[5m]))',
        "file_used": 'noshut_file_storage_used_bytes{job="file"}',
        "file_limit": 'noshut_file_storage_limit_bytes{job="file"}',
        "file_count": 'noshut_file_count{job="file"}',
        "db_threads": 'mysql_global_status_threads_connected{job="mysql"}',
    }
    futures = {
        key: _dashboard_pool.submit(_prometheus_query, expression)
        for key, expression in expressions.items()
    }
    results = {}
    for key, future in futures.items():
        try:
            results[key] = future.result(timeout=4)
        except Exception as e:
            log.debug("대시보드 지표 조회 시간 초과 (%s): %s", key, e)
            results[key] = []

    def value(key):
        return _first_value(results.get(key, []))

    memory_total = value("memory_total")
    memory_available = value("memory_available")
    disk_total = value("disk_total")
    disk_available = value("disk_available")
    host_up = value("host_up")
    host = {
        "status": "ok" if host_up == 1 else ("fail" if host_up == 0 else "unknown"),
        "cpuPct": value("host_cpu"),
        "memoryTotalBytes": memory_total,
        "memoryUsedBytes": max(0, memory_total - memory_available)
            if memory_total is not None and memory_available is not None else None,
        "diskTotalBytes": disk_total,
        "diskUsedBytes": max(0, disk_total - disk_available)
            if disk_total is not None and disk_available is not None else None,
        "uptimeSeconds": value("uptime"),
        "load1": value("load1"),
    }

    container_cpu = _service_metric_values(results.get("container_cpu", []))
    container_memory = _service_metric_values(results.get("container_memory", []))
    file_used = value("file_used")
    file_limit = value("file_limit")
    file_pct = health_body.get("file_disk_used_pct")
    if file_pct is None and file_used is not None and file_limit:
        file_pct = round(file_used / file_limit * 100, 1)

    services = [
        {
            "id": "web", "name": "웹 게이트웨이", "technology": "Nginx",
            "status": "ok", "cpuPct": container_cpu.get("web"),
            "memoryBytes": container_memory.get("web"),
            "detail": {"label": "요청 처리량", "value": value("web_requests"), "unit": "req/s"},
        },
        {
            "id": "web-app", "name": "웹 애플리케이션", "technology": "Flask",
            "status": "ok", "cpuPct": container_cpu.get("web-app"),
            "memoryBytes": container_memory.get("web-app"),
            "detail": {"label": "평균 응답 시간", "value": value("app_latency"), "unit": "s"},
        },
        {
            "id": "file", "name": "파일 서버", "technology": "File API",
            "status": health_body.get("file", "unknown"),
            "cpuPct": container_cpu.get("file"), "memoryBytes": container_memory.get("file"),
            "storagePct": file_pct, "storageUsedBytes": file_used,
            "storageLimitBytes": file_limit, "fileCount": value("file_count"),
        },
        {
            "id": "db", "name": "데이터베이스", "technology": "MySQL",
            "status": health_body.get("db", "unknown"),
            "cpuPct": container_cpu.get("db"), "memoryBytes": container_memory.get("db"),
            "detail": {"label": "활성 연결", "value": value("db_threads"), "unit": "개"},
        },
    ]
    return jsonify({"sampledAt": time.time(), "host": host, "services": services})


@app.get("/livez")
def livez():
    return jsonify(status="ok")


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


# ───────────── 장애 유발 (시연·테스트용) ─────────────
_fault_lock = threading.Lock()
_leak_chunks: list[bytearray] = []
_slow_ms = 0
_cpu_stop = threading.Event()

MAX_LEAK_MB = 1024
MAX_CPU_SECONDS = 300
MAX_SLOW_MS = 30000


def _debug_guard():
    return None if DEBUG_ENABLED else err("not_found", 404)


def _int_arg(name, default, upper):
    try:
        value = int(request.args.get(name, default))
    except ValueError:
        value = default
    return max(0, min(value, upper))


def _burn_cpu(seconds):
    FAULT_CPU_ACTIVE.set(1)
    end = time.time() + seconds
    while time.time() < end and not _cpu_stop.is_set():
        pass
    FAULT_CPU_ACTIVE.set(0)
    log.warning("CPU 부하 종료")


@app.post("/debug/cpu")
def debug_cpu():
    if (blocked := _debug_guard()):
        return blocked
    seconds = _int_arg("seconds", 60, MAX_CPU_SECONDS)
    _cpu_stop.clear()
    threading.Thread(target=_burn_cpu, args=(seconds,), daemon=True).start()
    log.warning("장애 유발: CPU 부하 %d초", seconds)
    return jsonify(fault="cpu", seconds=seconds)


@app.post("/debug/leak")
def debug_leak():
    if (blocked := _debug_guard()):
        return blocked
    mb = _int_arg("mb", 100, MAX_LEAK_MB)
    with _fault_lock:
        current_mb = sum(len(c) for c in _leak_chunks) // (1024 * 1024)
        mb = min(mb, MAX_LEAK_MB - current_mb)
        for _ in range(mb):
            _leak_chunks.append(bytearray(b"x" * 1024 * 1024))
        total = sum(len(c) for c in _leak_chunks)
    FAULT_LEAK_BYTES.set(total)
    log.warning("장애 유발: 메모리 %dMB 추가 (총 %dMB)", mb, total // (1024 * 1024))
    return jsonify(fault="leak", added_mb=mb, total_mb=total // (1024 * 1024))


@app.post("/debug/slow")
def debug_slow():
    global _slow_ms
    if (blocked := _debug_guard()):
        return blocked
    _slow_ms = _int_arg("ms", 3000, MAX_SLOW_MS)
    FAULT_SLOW_MS.set(_slow_ms)
    log.warning("장애 유발: 응답 지연 %dms", _slow_ms)
    return jsonify(fault="slow", ms=_slow_ms)


@app.post("/debug/reset")
def debug_reset():
    global _slow_ms
    if (blocked := _debug_guard()):
        return blocked
    _cpu_stop.set()
    with _fault_lock:
        _leak_chunks.clear()
    _slow_ms = 0
    FAULT_LEAK_BYTES.set(0)
    FAULT_SLOW_MS.set(0)
    log.warning("장애 유발 상태 초기화")
    return jsonify(fault="reset")


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
