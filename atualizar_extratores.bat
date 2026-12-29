@echo off
cd /d "%~dp0"
call ".venv\Scripts\activate.bat" || (echo Rode iniciar.bat primeiro. & pause & exit /b 1)
python -m pip install -U yt-dlp streamlink
pause
