@echo off
cd /d "%~dp0"
echo Starting HR & IT Helpdesk AI Agent at http://localhost:8000 ...
"C:\Users\Pulkit\AppData\Local\goaified-venv\Scripts\python.exe" -m uvicorn app.main:app --host 127.0.0.1 --port 8000
pause
