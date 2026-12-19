#!/usr/bin/env bash
# 시연·테스트용 장애 유발 스크립트 (Windows에서는 Git Bash로 실행)
# 사용법: ./scripts/chaos.sh <명령> [값]
set -euo pipefail
cd "$(dirname "$0")/.."

# /debug 엔드포인트는 외부에서 막혀 있으므로 web 컨테이너 안에서 내부망으로 호출
call() {
  docker compose exec -T web wget -qO- --post-data='' "http://$1/debug/$2"
  echo
}

case "${1:-}" in
  # ───── 서비스 중단/시작 ─────
  stop)  docker compose stop  "${2:?서비스 이름 필요 (web | web-app | file | db)}" ;;
  start) docker compose start "${2:?서비스 이름 필요 (web | web-app | file | db)}" ;;

  # ───── 웹 서버(앱) ─────
  cpu)   call web-app:5000 "cpu?seconds=${2:-60}" ;;
  leak)  call web-app:5000 "leak?mb=${2:-100}" ;;
  slow)  call web-app:5000 "slow?ms=${2:-3000}" ;;
  reset) call web-app:5000 "reset" ;;

  # ───── 파일 서버 ─────
  fill)  call file:5000 "fill?mb=${2:-50}" ;;      # 저장 공간 채우기 (한도까지만)
  clean) call file:5000 "reset" ;;                 # 채운 쓰레기 파일 정리

  # ───── 웹 서버(nginx) 설정 오류: 재시작해도 안 살아남 ─────
  break-nginx)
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

  status) docker compose ps ;;
  *)
    cat <<'USAGE'
사용법: ./scripts/chaos.sh <명령> [값]

  서비스
    stop <서비스>     중단 (web | web-app | file | db)
    start <서비스>    시작

  웹 서버 (앱)
    cpu [초]          CPU 부하 (기본 60, 최대 300)
    leak [MB]         메모리 누수 (기본 100, 누적 최대 1024)
  slow [ms]         응답 지연 (기본 3000, 5000으로 지연 경보 시연, nginx 제한 6초)
    reset             cpu / leak / slow 초기화

  파일 서버
    fill [MB]         저장 공간 채우기 (기본 50, 한도까지만)
    clean             채운 공간 정리

  웹 서버 (nginx)
    break-nginx       설정 파일 망가뜨리기 (재시작으로 해결 안 됨)
    fix-nginx         원상 복구

  status              컨테이너 상태 보기
USAGE
    exit 1
    ;;
esac
