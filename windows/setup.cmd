@echo off
cd /d "%~dp0"
py -3.12 -m venv .venv || goto :fail
.venv\Scripts\python.exe -m pip install pyserial==3.5 pywin32==308 psutil==6.1.1 || goto :fail
echo Setup complete. Open start.cmd.
pause
exit /b 0
:fail
echo Setup failed. Install Python 3.12 x64 with the Python launcher, then retry.
pause
exit /b 1
