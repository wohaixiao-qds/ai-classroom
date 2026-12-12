#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
mode="${1:-all}"
API_PORT="${API_PORT:-8100}"
WEB_PORT="${WEB_PORT:-5273}"
case "$mode" in all|api|web) ;; *) echo '用法: ./start.sh [all|api|web]'; exit 2 ;; esac
check_port() {
  local pids
  pids=$(lsof -nP -iTCP:"$1" -sTCP:LISTEN -t 2>/dev/null || true)
  if [ -n "$pids" ]; then
    echo "端口 $1 已被占用（PID ${pids}），没有启动。请先处理占用它的进程"
    exit 1
  fi
}
if [ "$mode" != web ]; then check_port "$API_PORT"; fi
if [ "$mode" != api ]; then check_port "$WEB_PORT"; fi
mkdir -p .run
wait_http() {
  for ((i=0; i<120; i++)); do
    if curl --noproxy '*' -fsS "$1" >/dev/null 2>&1; then return; fi
    sleep 0.5
  done
  echo "启动超时：$1，请查看 .run 日志"
  return 1
}
if [ "$mode" != web ]; then
  nohup uv run --project apps/api --directory apps/api uvicorn app.main:app --host 127.0.0.1 --port "$API_PORT" --reload >.run/api.log 2>&1 &
  echo "$!" >.run/api.pid
  wait_http "http://127.0.0.1:$API_PORT/openapi.json"
  echo "API: http://127.0.0.1:$API_PORT （PID $(cat .run/api.pid)）"
fi
if [ "$mode" != api ]; then
  nohup pnpm --dir apps/web dev --port "$WEB_PORT" >.run/web.log 2>&1 &
  echo "$!" >.run/web.pid
  wait_http "http://localhost:$WEB_PORT/"
  echo "网页: http://localhost:$WEB_PORT （PID $(cat .run/web.pid)）"
fi
