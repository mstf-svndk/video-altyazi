@echo off
cd /d "%~dp0"
python -c "import os, socket, subprocess, time, pathlib; s=socket.socket(); ok=(s.connect_ex(('127.0.0.1',8765))==0); s.close(); lnk=pathlib.Path(os.environ.get('APPDATA',''))/'Microsoft'/'Windows'/'Start Menu'/'Programs'/'Startup'/'VideoAltyaziStudyosu.lnk'; (None if ok else (subprocess.run(['explorer.exe', str(lnk)], check=False) if lnk.is_file() else subprocess.run(['python', 'scripts\\install_windows.py', '--no-browser'], check=False))); time.sleep(0 if ok else 3)"
start "" "http://127.0.0.1:8765"
