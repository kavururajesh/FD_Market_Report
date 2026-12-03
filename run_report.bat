@echo off
rem Corporate FD market report - ONE command, end to end:
rem   gets new data from every bank's official page (the MVP's Live refresh), compares it with the previous day,
rem   writes the HTML report + a ready-to-send e-mail draft in reports\, and opens the report.
rem Options: --no-refresh (use the latest data)  --force (build again)  --no-open  --send (only after e-mail approval)
cd /d %~dp0
set "PY=python"
if exist "%USERPROFILE%\miniconda3\envs\sber_analytics\python.exe" set "PY=%USERPROFILE%\miniconda3\envs\sber_analytics\python.exe"
if exist "%USERPROFILE%\anaconda3\envs\sber_analytics\python.exe" set "PY=%USERPROFILE%\anaconda3\envs\sber_analytics\python.exe"
if exist "%~dp0..\FD_Rate_Analysis_MVP\.venv\Scripts\python.exe" set "PY=%~dp0..\FD_Rate_Analysis_MVP\.venv\Scripts\python.exe"
if defined FD_PYTHON set "PY=%FD_PYTHON%"
"%PY%" -m fd_report %*
if errorlevel 1 pause
