"""Run offline configuration and recovery tests using the Compose image versions."""
import json
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ["docker", "compose", "--env-file", ".env.example", "-f", "docker-compose.yml"]


def run(*args):
    subprocess.run(args, cwd=ROOT, check=True)


def main():
    config = json.loads(subprocess.check_output(
        COMPOSE + ["config", "--format", "json"], cwd=ROOT))
    services = config["services"]
    assert services["recovery"]["environment"]["RECOVERY_ENABLED"] == "false"
    run(*COMPOSE, "-f", "compose.recovery.yml", "config", "--quiet")

    def check(name, folder, program, *args):
        run("docker", "run", "--rm", "--network", "none",
            "-v", f"{ROOT / folder}:/cfg:ro", "-w", "/cfg",
            "--entrypoint", program, services[name]["image"], *args)

    check("prometheus", "prometheus", "/bin/promtool", "check", "config", "prometheus.yml")
    check("prometheus", "prometheus", "/bin/promtool", "test", "rules", "alerts.test.yml")
    check("alertmanager", "alertmanager", "/bin/amtool", "check-config", "alertmanager.yml")
    run("docker", "build", "-q", "-t", "noshut-recovery-tests:local", "recovery")
    run("docker", "run", "--rm", "--network", "none",
        "-v", f"{ROOT / 'recovery'}:/srv:ro", "noshut-recovery-tests:local",
        "python", "-m", "unittest", "-v")


if __name__ == "__main__":
    main()
