@echo off
cd /d "%~dp0"
echo Video Altyazi Studyosu kuruluyor ve otomatik baslatma ekleniyor...
python scripts\install_windows.py
echo.
echo Tamamlandi. Artik her Windows acilisinda arka planda sessizce calisacak.
pause
