@echo off
cd /d "%~dp0"
if not exist .venv (
  python -m venv .venv
  .venv\Scripts\python.exe -m pip install -r requirements.txt
)
if not exist .env (
  copy .env.example .env >nul
  echo Created .env - paste your GEMINI_API_KEY, save, and run run.bat again.
  notepad .env
  exit /b
)
findstr /c:"GEMINI_API_KEY=paste-your-key-here" .env >nul
if not errorlevel 1 (
  echo Please replace paste-your-key-here with your real GEMINI_API_KEY in .env, save, and run run.bat again.
  notepad .env
  exit /b
)
start "" http://127.0.0.1:5000
.venv\Scripts\python.exe app.py

