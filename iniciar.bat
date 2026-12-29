@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title Gravador de VODs

where python >nul 2>&1
if errorlevel 1 (
  echo [ERRO] Python nao encontrado no PATH. Instale o Python 3.10+ e marque "Add to PATH".
  goto :erro
)

if not exist ".venv\Scripts\python.exe" (
  echo Criando ambiente virtual...
  python -m venv .venv
  if errorlevel 1 goto :erro
)

call ".venv\Scripts\activate.bat"
if errorlevel 1 goto :erro

echo Verificando dependencias...
python -m pip install -q --disable-pip-version-check -r requirements.txt
if errorlevel 1 goto :erro

where ffmpeg >nul 2>&1
if errorlevel 1 (
  echo [AVISO] FFmpeg nao esta no PATH. Instale com: winget install Gyan.FFmpeg
  echo         ou defina ffmpeg_path no config.json. O programa vai checar de novo.
)

if "%~1"=="" (
  echo Abrindo o painel no navegador...
  start "" ".venv\Scripts\pythonw.exe" main.py
  goto :fim
)
python main.py %*
if errorlevel 1 goto :erro
goto :fim

:erro
echo.
echo Ocorreu um erro. Veja a mensagem acima e o arquivo logs\app.log
pause
exit /b 1

:fim
endlocal
