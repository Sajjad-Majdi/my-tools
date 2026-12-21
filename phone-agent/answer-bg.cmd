@echo off
rem Runs the answer daemon with a log and an exit marker (data\daemon). Start it hidden, e.g. from answer-hidden.vbs.
setlocal
set "D=%~dp0data\daemon"
if not exist "%D%" mkdir "%D%"
del "%D%\answer.exit" 2>nul
call "%~dp0pa.cmd" answer > "%D%\answer.log" 2>&1
echo EXIT %errorlevel% > "%D%\answer.exit"
