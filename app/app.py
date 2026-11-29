"""NoShut 모니터링 대상 앱 서버.

- /api/messages : 방명록 API (실제 서비스 역할)
- /health       : 앱 + DB 상태 확인 (모니터링용)
- /livez        : 프로세스 생존 확인 (Docker healthcheck용)
- /metrics      : Prometheus 메트릭
- /debug/*      : 시연용 장애 유발 (DEBUG_ENDPOINTS=true일 때만, 외부 차단)
"""
import logging
import os
import threading
import time

import pymysql
from flask import Flask, Response, g, jsonify, request
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, Histogram, generate_latest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("noshut-app")

app = Flask(__name__)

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
    # 시간은 UTC로 주고받고, 표시할 때 브라우저가 한국 시간으로 변환
    init_command="SET time_zone = '+00:00'",
)
DEBUG_ENABLED = os.getenv("DEBUG_ENDPOINTS", "false").lower() == "true"

# ───────────── Prometheus 메트릭 ─────────────
REQUESTS = Counter("noshut_http_requests_total", "HTTP 요청 수", ["method", "endpoint", "status"])
LATENCY = Histogram("noshut_http_request_seconds", "HTTP 응답 시간(초)", ["endpoint"])
DB_UP = Gauge("noshut_db_up", "마지막 헬스체크 기준 DB 연결 상태 (1=정상, 0=실패)")
FAULT_LEAK_BYTES = Gauge("noshut_fault_leak_bytes", "장애 유발로 점유 중인 메모리(바이트)")
FAULT_SLOW_MS = Gauge("noshut_fault_slow_ms", "장애 유발로 추가된 응답 지연(ms)")
FAULT_CPU_ACTIVE = Gauge("noshut_fault_cpu_active", "CPU 부하 장애 유발 중 여부")

# ───────────── 장애 유발 상태 ─────────────
_fault_lock = threading.Lock()
_leak_chunks: list[bytearray] = []
_slow_ms = 0
_cpu_stop = threading.Event()

MAX_LEAK_MB = 1024     # 실수로 호스트를 멈추지 않도록 상한
MAX_CPU_SECONDS = 300
MAX_SLOW_MS = 30000


def db_conn():
    return pymysql.connect(**DB_CONFIG)


@app.before_request
def _before():
    g.start = time.perf_counter()
    # /api 요청에만 인위적 지연 적용 (헬스체크 지연은 /health에서 별도 반영)
    if _slow_ms and request.path.startswith("/api/"):
        time.sleep(_slow_ms / 1000)


@app.after_request
def _after(resp):
    endpoint = request.url_rule.rule if request.url_rule else "unknown"
    if endpoint != "/metrics":
        REQUESTS.labels(request.method, endpoint, resp.status_code).inc()
        LATENCY.labels(endpoint).observe(time.perf_counter() - g.get("start", time.perf_counter()))
    return resp


# ───────────── 서비스 API ─────────────
@app.get("/api/messages")
def list_messages():
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute(
                "SELECT id, name, content, created_at FROM messages ORDER BY id DESC LIMIT 50"
            )
            rows = cur.fetchall()
    except pymysql.MySQLError as e:
        log.error("DB 조회 실패: %s", e)
        return jsonify(error="database unavailable"), 503
    for r in rows:
        r["created_at"] = r["created_at"].isoformat() + "Z"  # Z = UTC 표시
    return jsonify(rows)


@app.post("/api/messages")
def create_message():
    data = request.get_json(silent=True) or {}
    name = str(data.get("name", "")).strip()
    content = str(data.get("content", "")).strip()
    if not (1 <= len(name) <= 30 and 1 <= len(content) <= 300):
        return jsonify(error="name 1~30자, content 1~300자"), 400
    try:
        with db_conn() as conn, conn.cursor() as cur:
            # 파라미터 바인딩으로 SQL 인젝션 방지
            cur.execute("INSERT INTO messages (name, content) VALUES (%s, %s)", (name, content))
            new_id = cur.lastrowid
    except pymysql.MySQLError as e:
        log.error("DB 저장 실패: %s", e)
        return jsonify(error="database unavailable"), 503
    return jsonify(id=new_id), 201


# ───────────── 모니터링용 ─────────────
@app.get("/livez")
def livez():
    return jsonify(status="ok")


@app.get("/health")
def health():
    if _slow_ms:
        time.sleep(_slow_ms / 1000)

    started = time.perf_counter()
    db_ok, db_error = True, None
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1")
            cur.fetchone()
    except pymysql.MySQLError as e:
        db_ok, db_error = False, str(e)
        log.warning("헬스체크 DB 실패: %s", e)
    DB_UP.set(1 if db_ok else 0)

    body = {
        "status": "ok" if db_ok else "fail",
        "app": "ok",
        "db": "ok" if db_ok else "fail",
        "db_latency_ms": round((time.perf_counter() - started) * 1000, 1),
    }
    if db_error:
        body["db_error"] = db_error
    return jsonify(body), (200 if db_ok else 503)


@app.get("/metrics")
def metrics():
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


# ───────────── 장애 유발 (시연·테스트용) ─────────────
def _debug_guard():
    if not DEBUG_ENABLED:
        return jsonify(error="not found"), 404
    return None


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
            _leak_chunks.append(bytearray(b"x" * 1024 * 1024))  # 실제로 메모리 점유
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
