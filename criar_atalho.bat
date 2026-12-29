@echo off
cd /d "%~dp0"
powershell -NoProfile -ExecutionPolicy Bypass -Command ^
 "$d=[Environment]::GetFolderPath('Desktop'); $s=(New-Object -ComObject WScript.Shell).CreateShortcut((Join-Path $d 'Gravador de VODs.lnk')); $s.TargetPath='%~dp0iniciar.bat'; $s.WorkingDirectory='%~dp0'; $s.IconLocation='%~dp0live_recorder.ico,0'; $s.WindowStyle=7; $s.Description='Gravador de VODs'; $s.Save()"
if errorlevel 1 (echo Erro ao criar o atalho. & pause & exit /b 1)
echo Atalho "Gravador de VODs" criado na Area de Trabalho.
timeout /t 3 >nul
