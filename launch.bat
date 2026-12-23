@echo off
title Trading Journal AI Launcher

echo Starting Trading Journal AI...
echo.

REM Use the repo's virtualenv if it exists
if exist "%~dp0.venv\Scripts" set "PATH=%~dp0.venv\Scripts;%PATH%"

REM Start backend
start "Trading Journal AI - Backend" cmd /k "cd /d %~dp0backend && python -m uvicorn main:app --reload --port 8010"

REM Wait a moment then start frontend. HOST keeps the dev server on this computer only; without it,
REM the rest of your network can reach it.
timeout /t 2 /nobreak >nul
start "Trading Journal AI - Frontend" cmd /k "cd /d %~dp0frontend && set HOST=localhost&& set PORT=3010&& npm start"

echo Backend starting on http://localhost:8010
echo Frontend starting on http://localhost:3010
echo.
echo Both servers are launching in separate windows.
echo Close those windows to stop the servers.
pause
