"""NoShut 파일 서버 (file-api).

웹 서버(web-app)만 내부망에서 호출합니다. 외부에는 노출되지 않습니다.

- PUT    /files/<id> : 파일 저장 (요청 본문 그대로)
- GET    /files/<id> : 파일 내려받기
- DELETE /files/<id> : 파일 삭제
- GET    /health     : 저장 공간 쓰기 가능 여부 + 사용량
- GET    /metrics    : Prometheus 메트릭
- /debug/*           : 시연용 장애 유발 (DEBUG_ENDPOINTS=true일 때만)
"""
import logging
import os
import re
import shutil
import threading
import time
import uuid

from flask import Flask, Response, jsonify, request, stream_with_context
from prometheus_client import CONTENT_TYPE_LATEST, Counter, Gauge, generate_latest

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("noshut-file")

DATA_DIR = os.getenv("DATA_DIR", "/data")
FILES_DIR = os.path.join(DATA_DIR, "files")
JUNK_DIR = os.path.join(DATA_DIR, ".junk")          # 장애 유발용 쓰레기 파일
LIMIT_BYTES = int(os.getenv("STORAGE_LIMIT_MB", "200")) * 1024 * 1024
MAX_FILE_BYTES = int(os.getenv("MAX_FILE_MB", "10")) * 1024 * 1024
HOST_RESERVE_BYTES = 100 * 1024 * 1024               # 호스트 디스크는 최소 100MB 남겨둠
DEBUG_ENABLED = os.getenv("DEBUG_ENDPOINTS", "false").lower() == "true"
CHUNK = 64 * 1024

# 파일 ID는 웹 서버가 만든 32자리 16진수만 허용 → 경로 조작(../) 차단
ID_RE = re.compile(r"^[a-f0-9]{32}$")

os.makedirs(FILES_DIR, exist_ok=True)
os.makedirs(JUNK_DIR, exist_ok=True)

app = Flask(__name__)

REQUESTS = Counter("noshut_file_requests_total", "파일 서버 요청 수", ["op", "status"])
USED = Gauge("noshut_file_storage_used_bytes", "저장 공간 사용량(바이트)")
LIMIT = Gauge("noshut_file_storage_limit_bytes", "저장 공간 한도(바이트)")
FILES = Gauge("noshut_file_count", "저장된 파일 수")
WRITABLE = Gauge("noshut_file_writable", "저장 공간 쓰기 가능 여부 (1=가능)")
LIMIT.set(LIMIT_BYTES)

_usage_lock = threading.Lock()
_usage_cache = {"at": 0.0, "used": 0, "files": 0}


def storage_usage(fresh=False):
    """저장 공간 사용량. 매 요청마다 디렉터리를 훑지 않도록 2초 캐시."""
    with _usage_lock:
        if not fresh and time.time() - _usage_cache["at"] < 2:
            return _usage_cache["used"], _usage_cache["files"]
        used, files = 0, 0
        for root, _, names in os.walk(DATA_DIR):
            for n in names:
                try:
                    used += os.path.getsize(os.path.join(root, n))
                except OSError:
                    pass
                if root == FILES_DIR and not n.endswith(".part"):
                    files += 1
        _usage_cache.update(at=time.time(), used=used, files=files)
    USED.set(used)
    FILES.set(files)
    return used, files


def has_room(incoming):
    used, _ = storage_usage(fresh=True)
    if used + incoming > LIMIT_BYTES:
        return False
    return shutil.disk_usage(DATA_DIR).free - incoming > HOST_RESERVE_BYTES


def file_path(file_id):
    return os.path.join(FILES_DIR, file_id)


# ───────────── 파일 API ─────────────
@app.put("/files/<file_id>")
def put_file(file_id):
    if not ID_RE.match(file_id):
        REQUESTS.labels("put", 400).inc()
        return jsonify(error="invalid id"), 400
    size = request.content_length
    if size is None or size <= 0 or size > MAX_FILE_BYTES:
        REQUESTS.labels("put", 413).inc()
        return jsonify(error="invalid size"), 413
    if not has_room(size):
        log.warning("저장 공간 부족: %d바이트 업로드 거부", size)
        REQUESTS.labels("put", 507).inc()
        return jsonify(error="storage full"), 507   # 507 Insufficient Storage

    tmp = file_path(file_id) + ".part"
    written = 0
    try:
        with open(tmp, "wb") as f:
            while True:
                chunk = request.stream.read(CHUNK)
                if not chunk:
                    break
                written += len(chunk)
                if written > MAX_FILE_BYTES:
                    raise ValueError("too large")
                f.write(chunk)
        os.replace(tmp, file_path(file_id))      # 다 받은 뒤에만 정식 파일로
    except (OSError, ValueError) as e:
        log.error("파일 저장 실패 %s: %s", file_id, e)
        if os.path.exists(tmp):
            os.remove(tmp)
        REQUESTS.labels("put", 500).inc()
        return jsonify(error="write failed"), 500

    storage_usage(fresh=True)
    REQUESTS.labels("put", 201).inc()
    return jsonify(id=file_id, size=written), 201


@app.get("/files/<file_id>")
def get_file(file_id):
    path = file_path(file_id)
    if not ID_RE.match(file_id) or not os.path.isfile(path):
        REQUESTS.labels("get", 404).inc()
        return jsonify(error="not found"), 404

    def stream():
        with open(path, "rb") as f:
            while chunk := f.read(CHUNK):
                yield chunk

    REQUESTS.labels("get", 200).inc()
    return Response(stream_with_context(stream()), mimetype="application/octet-stream",
                    headers={"Content-Length": str(os.path.getsize(path))})


@app.delete("/files/<file_id>")
def delete_file(file_id):
    path = file_path(file_id)
    if not ID_RE.match(file_id) or not os.path.isfile(path):
        REQUESTS.labels("delete", 404).inc()
        return jsonify(error="not found"), 404
    os.remove(path)
    storage_usage(fresh=True)
    REQUESTS.labels("delete", 204).inc()
    return "", 204


# ───────────── 모니터링용 ─────────────
@app.get("/livez")
def livez():
    return jsonify(status="ok")


@app.get("/health")
def health():
    # 실제로 쓰고 지워봐야 "저장 가능"을 확인할 수 있음
    writable = True
    probe = os.path.join(DATA_DIR, f".probe-{uuid.uuid4().hex}")
    try:
        with open(probe, "wb") as f:
            f.write(b"ok")
        os.remove(probe)
    except OSError as e:
        writable = False
        log.warning("헬스체크 쓰기 실패: %s", e)
    WRITABLE.set(1 if writable else 0)

    used, files = storage_usage()
    used_pct = round(used / LIMIT_BYTES * 100, 1)
    full = used >= LIMIT_BYTES
    ok = writable and not full
    return jsonify(
        status="ok" if ok else "fail",
        writable=writable,
        disk_used_pct=used_pct,
        disk_used_mb=round(used / 1024 / 1024, 1),
        disk_limit_mb=LIMIT_BYTES // 1024 // 1024,
        files=files,
    ), (200 if ok else 503)


@app.get("/metrics")
def metrics():
    storage_usage()
    return Response(generate_latest(), mimetype=CONTENT_TYPE_LATEST)


# ───────────── 장애 유발 (시연용) ─────────────
def _guard():
    return None if DEBUG_ENABLED else (jsonify(error="not found"), 404)


@app.post("/debug/fill")
def debug_fill():
    """저장 공간을 쓰레기 파일로 채움. 한도까지만 채우므로 호스트 디스크는 안전."""
    if (blocked := _guard()):
        return blocked
    try:
        mb = max(1, min(int(request.args.get("mb", 50)), 2048))
    except ValueError:
        mb = 50
    used, _ = storage_usage(fresh=True)
    room = max(0, LIMIT_BYTES - used)
    target = min(mb * 1024 * 1024, room)
    block = b"\0" * (1024 * 1024)
    written = 0
    path = os.path.join(JUNK_DIR, f"junk-{int(time.time())}-{uuid.uuid4().hex[:6]}.bin")
    with open(path, "wb") as f:
        while written < target:
            n = min(len(block), target - written)
            f.write(block[:n])
            written += n
    used, _ = storage_usage(fresh=True)
    log.warning("장애 유발: 저장 공간 %dMB 채움 (사용률 %.1f%%)",
                written // 1024 // 1024, used / LIMIT_BYTES * 100)
    return jsonify(fault="fill", added_mb=written // 1024 // 1024,
                   used_pct=round(used / LIMIT_BYTES * 100, 1))


@app.post("/debug/reset")
def debug_reset():
    """쓰레기 파일 정리. 복구 서버가 '디스크 정리' 조치로 호출할 수도 있음."""
    if (blocked := _guard()):
        return blocked
    removed = 0
    for n in os.listdir(JUNK_DIR):
        os.remove(os.path.join(JUNK_DIR, n))
        removed += 1
    used, _ = storage_usage(fresh=True)
    log.warning("장애 유발 정리: 쓰레기 파일 %d개 삭제", removed)
    return jsonify(fault="reset", removed=removed, used_pct=round(used / LIMIT_BYTES * 100, 1))


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=5000)
