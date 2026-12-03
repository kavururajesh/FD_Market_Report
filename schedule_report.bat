@echo off
rem Runs run_report.bat every day at a set time (Windows Task Scheduler). The PC must be on and online at that time.
rem Usage: schedule_report.bat [HH:MM]   default 07:30.   Remove: schtasks /Delete /TN "FD Market Report" /F
cd /d %~dp0
set T=%1
if "%T%"=="" set T=07:30
schtasks /Create /SC DAILY /ST %T% /TN "FD Market Report" /TR "\"%~dp0run_report.bat\" --no-open" /F
if errorlevel 1 (echo Could not create the task. & pause & exit /b 1)
echo Scheduled daily at %T%. Reports: %~dp0reports
pause
