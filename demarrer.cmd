@echo off
rem Double-cliquez : lance Ollama puis MaintiDoc (site web et bot Telegram), et ouvre le navigateur.
chcp 65001 >nul
title MaintiDoc
cd /d "%~dp0"
set "PATH=%USERPROFILE%\Ollama;%LOCALAPPDATA%\Programs\Ollama;%USERPROFILE%\.local\bin;%PATH%"
curl -s -m 2 http://127.0.0.1:11434/api/version >nul 2>&1 || start "Ollama" /min ollama serve
curl -s -m 2 http://127.0.0.1:8000/health >nul 2>&1 && (
  echo MaintiDoc tourne deja.
  start "" http://127.0.0.1:8000
  "%SystemRoot%\System32\timeout.exe" /t 4 >nul
  exit /b
)
start "" /min powershell -NoProfile -WindowStyle Hidden -Command "for($i=0;$i -lt 60;$i++){try{Invoke-WebRequest http://127.0.0.1:8000/health -UseBasicParsing -TimeoutSec 2|Out-Null;Start-Process http://127.0.0.1:8000;break}catch{Start-Sleep 1}}"
echo Laissez cette fenetre ouverte. Ctrl+C arrete MaintiDoc.
uv run --no-sync python -m maintidoc start
pause
