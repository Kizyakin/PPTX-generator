#!/bin/bash
set -e
cd "$(dirname "$0")"
if [ ! -d ".venv" ]; then
  python3 -m venv .venv
fi
source .venv/bin/activate
python -m pip install --upgrade pip >/dev/null
pip install -r requirements.txt
python -m uvicorn app.main:app --host 127.0.0.1 --port 8000 &
PID=$!
sleep 2
open "http://127.0.0.1:8000"
wait $PID
