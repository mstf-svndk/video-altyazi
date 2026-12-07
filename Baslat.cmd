@echo off
cd /d "%~dp0"
echo Video Altyazi Studyosu baslatiliyor...
start "" "http://127.0.0.1:8765"
python -m uvicorn backend.server:app --host 127.0.0.1 --port 8765
pause
