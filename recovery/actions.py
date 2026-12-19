"""Fixed recovery policy. Alert labels never supply commands, URLs or container IDs."""
import os
import socket
import time

import requests

LIVE = {
    "web": "http://web/",
    "web-app": "http://web-app:5000/livez",
    "file": "http://file:5000/livez",
    "db": None,
}
APP = "http://web-app:5000"
FILE = "http://file:5000"
POLICY = {("ServiceDown", service): "restart" for service in LIVE}
POLICY.update({
    ("AppSlow", "web-app"): "restart",
    ("AppMemoryHigh", "web-app"): "restart",
    ("StorageFull", "file"): "clean",
})


def reachable(service):
    try:
        if service == "db":
            with socket.create_connection(("db", 3306), timeout=3):
                return True
        return requests.get(LIVE[service], timeout=3, allow_redirects=False).status_code == 200
    except OSError:
        return False


def faulty(alert, service):
    # Missing evidence for a resource alert raises an error instead of triggering a restart.
    if alert == "ServiceDown":
        return not reachable(service)
    if alert == "StorageFull":
        reply = requests.get(FILE + "/health", timeout=3)
        if reply.status_code == 200 and reply.json()["status"] == "ok":
            return False
        if reply.status_code == 503 and reply.json()["disk_used_pct"] >= 100:
            return True
        raise RuntimeError("storage health could not be confirmed")
    if alert == "AppMemoryHigh":
        reply = requests.get(APP + "/metrics", timeout=3)
        reply.raise_for_status()
        rss = next(line.split()[1] for line in reply.text.splitlines()
                   if line.startswith("process_resident_memory_bytes "))
        return float(rss) > 256 * 1024 * 1024
    if alert == "AppSlow":
        start = time.monotonic()
        reply = requests.get(APP + "/health", timeout=35)
        reply.raise_for_status()
        body = reply.json()
        return (time.monotonic() - start > 4
                and max(body["db_latency_ms"], body["file_latency_ms"]) < 4000)
    raise ValueError("unknown alert")


def restart(service):
    import docker

    project = os.environ["COMPOSE_PROJECT_NAME"]
    client = docker.DockerClient(base_url="unix:///var/run/docker.sock", timeout=20)
    try:
        targets = client.containers.list(all=True, filters={"label": [
            "com.docker.compose.project=" + project,
            "com.docker.compose.service=" + service,
            "com.docker.compose.oneoff=False",
        ]})
        if len(targets) != 1:
            raise RuntimeError("expected one Compose container")
        targets[0].restart(timeout=5)
    finally:
        client.close()


def recover(alert, service, enabled):
    action = POLICY.get((alert, service))
    if not action:
        return "notify"
    if not enabled:
        return "dry_run"
    if not faulty(alert, service):
        return "skipped"
    if action == "clean":
        # Only the file service can remove its own demo .junk files.
        requests.post(FILE + "/debug/reset", timeout=5).raise_for_status()
        return "escalated" if faulty(alert, service) else "cleaned"

    # Never loop indefinitely on a bad config. Recheck the original symptom too.
    for _ in range(2):
        restart(service)
        for _ in range(15):
            time.sleep(2)
            if reachable(service) and (alert == "ServiceDown" or not faulty(alert, service)):
                return "restarted"
    return "escalated"
