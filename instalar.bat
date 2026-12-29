@echo off
setlocal
cd /d "%~dp0"
chcp 65001 >nul
title Gravador de VODs - Instalacao

echo === Verificando Python ===
python -c "import sys; sys.exit(0 if sys.version_info>=(3,10) else 1)" >nul 2>&1
if errorlevel 1 (
  echo Instalando Python 3.12 via winget...
  winget install -e --id Python.Python.3.12 --scope user --silent --accept-package-agreements --accept-source-agreements
  call :refresh
)
python -c "import sys" >nul 2>&1
if errorlevel 1 (
  echo [ERRO] Python ainda nao disponivel. Feche esta janela e rode instalar.bat de novo.
  goto :erro
)

echo === Verificando FFmpeg ===
where ffmpeg >nul 2>&1
if errorlevel 1 (
  echo Instalando FFmpeg via winget...
  winget install -e --id Gyan.FFmpeg --silent --accept-package-agreements --accept-source-agreements
  call :refresh
)
where ffmpeg >nul 2>&1
if errorlevel 1 (
  echo [ERRO] FFmpeg ainda nao disponivel. Feche esta janela e rode instalar.bat de novo.
  goto :erro
)

echo === Tudo pronto. Abrindo o Gravador de VODs ===
call iniciar.bat
exit /b %errorlevel%

:refresh
for /f "usebackq delims=" %%p in (`powershell -NoProfile -Command "[Environment]::GetEnvironmentVariable('Path','Machine')+';'+[Environment]::GetEnvironmentVariable('Path','User')"`) do set "PATH=%%p"
exit /b 0

:erro
pause
exit /b 1
