#!/usr/bin/env bash
# TIGER Hub quiet launcher (macOS / Linux)
set -euo pipefail
cd "C:\Users\nvs29\OneDrive\Desktop\jarvis-agent"
nohup "C:\Users\nvs29\AppData\Local\Python\pythoncore-3.14-64\python.exe" -m streamlit run "C:\Users\nvs29\OneDrive\Desktop\jarvis-agent\app.py" --server.headless true --server.port 8501 --browser.gatherUsageStats false >/tmp/tiger_hub_streamlit.log 2>&1 &
sleep 3
if command -v open >/dev/null 2>&1; then
  open "http://localhost:8501"
elif command -v xdg-open >/dev/null 2>&1; then
  xdg-open "http://localhost:8501"
fi
