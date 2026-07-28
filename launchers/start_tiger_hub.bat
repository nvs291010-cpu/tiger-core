@echo off
REM TIGER Hub quiet launcher (Windows)
cd /d "C:\Users\nvs29\OneDrive\Desktop\jarvis-agent"
start "" /MIN "C:\Users\nvs29\AppData\Local\Python\pythoncore-3.14-64\python.exe" -m streamlit run "C:\Users\nvs29\OneDrive\Desktop\jarvis-agent\app.py" --server.headless true --server.port 8501 --browser.gatherUsageStats false
timeout /t 3 /nobreak >nul
start "" "http://localhost:8501"
