@echo off
setlocal DisableDelayedExpansion
set "launcher="
if exist "%SystemRoot%\py.exe" set "launcher=%SystemRoot%\py.exe"
if not defined launcher for %%P in (py.exe) do set "launcher=%%~$PATH:P"
if defined launcher (
    "%launcher%" -3 -I -B "%~dp0manage.py"
    goto done
)
for %%P in (python.exe) do set "launcher=%%~$PATH:P"
if not defined launcher (
    echo Install Python 3.10 or later from python.org and add it to PATH.
    pause
    exit /b 1
)
"%launcher%" -I -B "%~dp0manage.py"
:done
set "result=%errorlevel%"
if not "%result%"=="0" echo Please check the message above.
pause
exit /b %result%
