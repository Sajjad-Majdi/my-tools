@echo off
rem Keeps the answer daemon running: log and exit marker in data\daemon. Start it hidden (answer-hidden.vbs).
rem A crash, a lost WSL or no network yet at boot: it starts again after 20 s (60 s from the 5th try on).
rem A clean stop (exit 0, SIGTERM to the daemon) ends the loop. Only one copy runs (answer.lock).
setlocal enabledelayedexpansion
set "PATH=%SystemRoot%\System32;%SystemRoot%;%SystemRoot%\System32\WindowsPowerShell\v1.0;%PATH%"
set "D=%~dp0data\daemon"
if not exist "%D%" mkdir "%D%"
2>nul (
  9>"%D%\answer.lock" (
    call :loop
  )
) || echo %date% %time% already running, second copy ended >> "%D%\restarts.log"
exit /b 0

:loop
set N=0
:again
del "%D%\answer.exit" 2>nul
if exist "%D%\answer.log" move /y "%D%\answer.log" "%D%\answer.prev.log" >nul
call "%~dp0pa.cmd" answer > "%D%\answer.log" 2>&1
set RC=!errorlevel!
if "!RC!"=="0" (
  echo EXIT 0 > "%D%\answer.exit"
  exit /b 0
)
set /a N+=1
echo %date% !time! exit !RC!, start !N! again >> "%D%\restarts.log"
set W=20
if !N! geq 5 set W=60
ping -n !W! 127.0.0.1 >nul
goto again
