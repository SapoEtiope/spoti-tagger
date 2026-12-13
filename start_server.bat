@echo off
cd /d "%~dp0"
echo Iniciando SpotiTagger en modo servidor (red local / futuro servidor)...
echo Abre en el PC: http://localhost:8765
echo Abre en el movil (misma Wi-Fi): http://IP_DE_TU_PC:8765
".venv\Scripts\python.exe" app.py --server --host 0.0.0.0 --port 8765
pause
