#!/bin/sh
# 컨테이너 시작: 자동 발송 스케줄러(뒤)와 Streamlit 앱(앞)을 함께 띄운다.
# 스케줄러가 어떤 이유로든 죽으면 1분 뒤 다시 띄운다. Streamlit 이 죽으면 컨테이너가 종료돼 플랫폼이 다시 띄운다.
set -u
cd "$(dirname "$0")"

(
  while true; do
    python scheduler.py
    echo "[start.sh] scheduler.py 가 종료됐다. 60초 뒤 다시 시작" >&2
    sleep 60
  done
) &

exec streamlit run app.py --server.port "${PORT:-3000}" --server.address 0.0.0.0
