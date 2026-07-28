@echo off
setlocal EnableDelayedExpansion
title Jarvis Voice Assistant
cd /d "%~dp0"

echo ========================================================
echo   JARVIS - Launch
echo   Folder: %CD%
echo ========================================================
echo.

if not exist ".env" (
    echo ERROR: .env file not found in this folder.
    echo Create .env with GEMINI_API_KEY=your-key
    goto :end
)

for /f "usebackq tokens=*" %%i in (`findstr /b /i "GEMINI_API_KEY=" ".env" 2^>nul`) do set "%%i"

if not defined GEMINI_API_KEY (
    echo ERROR: GEMINI_API_KEY is not set in .env
    goto :end
)

if "%GEMINI_API_KEY%"=="your-gemini-api-key-here" (
    echo ERROR: Replace the placeholder GEMINI_API_KEY in .env with your real key.
    goto :end
)

echo GEMINI_API_KEY loaded from .env
echo.

if exist ".venv\Scripts\python.exe" (
    set "PY=.venv\Scripts\python.exe"
) else (
    set "PY=python"
)

echo Starting Jarvis with: %PY% main.py
echo.
"%PY%" main.py

:end
echo.
echo ========================================================
echo   Jarvis session ended. Review output above.
echo ========================================================
pause
