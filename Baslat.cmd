@echo off
cd /d "%~dp0"
python -c "import socket, subprocess, sys, time, pathlib; s=socket.socket(); ok=(s.connect_ex(('127.0.0.1',8765))==0); s.close(); pyw=pathlib.Path(sys.executable).with_name('pythonw.exe'); (None if ok else subprocess.Popen([str(pyw if pyw.is_file() else sys.executable), 'backend\\run_service.py'], creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0)|getattr(subprocess,'DETACHED_PROCESS',0), close_fds=True)); time.sleep(0 if ok else 2)"
start "" "http://127.0.0.1:8765"
