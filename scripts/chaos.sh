#!/usr/bin/env bash
# 시연·테스트용 장애 유발 스크립트
# 사용법: ./scripts/chaos.sh <명령> [값]
set -euo pipefail
cd "$(dirname "$0")/.."

# 앱의 /debug 엔드포인트는 외부에서 막혀 있으므로 web 컨테이너 안에서 호출
debug_call() {
  docker compose exec -T web wget -qO- --post-data='' "http://app:5000/debug/$1"
  echo
}

case "${1:-}" in
  stop)        docker compose stop "${2:?서비스 이름 필요 (web|app|db)}" ;;
  start)       docker compose start "${2:?서비스 이름 필요 (web|app|db)}" ;;
  cpu)         debug_call "cpu?seconds=${2:-60}" ;;
  leak)        debug_call "leak?mb=${2:-100}" ;;
  slow)        debug_call "slow?ms=${2:-3000}" ;;
  reset)       debug_call "reset" ;;
  break-nginx)
    # 재시작해도 해결되지 않는 장애: 설정 파일 문법 오류
    cp web/nginx.conf web/nginx.conf.bak
    echo "this_is_broken;" >> web/nginx.conf
    docker compose restart web || true
    echo "nginx 설정을 망가뜨렸습니다. 복구: ./scripts/chaos.sh fix-nginx"
    ;;
  fix-nginx)
    cat web/nginx.conf.bak > web/nginx.conf   # 같은 파일에 덮어써서 마운트 유지
    rm -f web/nginx.conf.bak
    docker compose restart web
    ;;
  status)      docker compose ps ;;
  *)
    cat <<'USAGE'
사용법: ./scripts/chaos.sh <명령> [값]
  stop <서비스>     서비스 중단 (web|app|db)
  start <서비스>    서비스 시작
  cpu [초]          앱 CPU 부하 (기본 60초, 최대 300초)
  leak [MB]         앱 메모리 누수 (기본 100MB, 누적 최대 1024MB)
  slow [ms]         앱 응답 지연 (기본 3000ms)
  reset             cpu/leak/slow 초기화
  break-nginx       nginx 설정 파일 망가뜨리기 (재시작으로 해결 안 됨)
  fix-nginx         nginx 설정 원상 복구
  status            컨테이너 상태 보기
USAGE
    exit 1
    ;;
esac
