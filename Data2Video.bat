@echo off
cd /d "%~dp0"
if not exist .venv\Scripts\pythonw.exe (
  echo Setting up Data2Video for the first run...
  python -m venv .venv || goto :err
  .venv\Scripts\python -m pip install -r requirements.txt || goto :err
)
start "" .venv\Scripts\pythonw.exe -m data2video.gui %*
exit /b
:err
echo Setup failed. Is Python 3.10 or newer installed and on your PATH?
pause
