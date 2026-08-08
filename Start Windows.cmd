@echo off
REM ===================================================================
REM  Iowa Districting Machine - double-click to run.
REM
REM  Installs anything missing (asking first), then starts the app and
REM  opens it in your browser. Safe to run again; it skips whatever is
REM  already done.
REM ===================================================================
setlocal enabledelayedexpansion
cd /d "%~dp0"
title Iowa Districting Machine

REM Everything worth reporting also goes to this file, because a cmd window
REM vanishes the moment you press a key at "pause" and the text goes with it.
set "LOG=%~dp0last-run-log.txt"
set "PIPLOG=%TEMP%\idm-pip.txt"
set "NPMLOG=%TEMP%\idm-npm.txt"
set "SRVLOG=%TEMP%\idm-server.txt"
del "%PIPLOG%" "%NPMLOG%" "%SRVLOG%" >nul 2>&1
> "%LOG%" echo Iowa Districting Machine - run log
>>"%LOG%" echo %DATE% %TIME%
>>"%LOG%" echo folder: %~dp0
set "HERE=%~dp0"
REM strip trailing backslash so %HERE%\web is not %HERE%\\web
if "%HERE:~-1%"=="\" set "HERE=%HERE:~0,-1%"
>>"%LOG%" echo os arch: %PROCESSOR_ARCHITECTURE%  %PROCESSOR_IDENTIFIER%
>>"%LOG%" echo.

echo.
echo   Iowa Districting Machine
echo   =======================
echo.

set "WINGET=0"
where winget >nul 2>&1 && set "WINGET=1"

REM ==== Node.js ======================================================
call :find_node
if defined NODE_EXE goto :node_done

echo   Node.js is required and was not found.
echo.
if "%WINGET%"=="0" (
  echo   This PC does not have winget, so it cannot install it for you.
  echo   Get the LTS installer here, then run this file again:
  echo       https://nodejs.org/
  echo.
  start "" "https://nodejs.org/"
  set "STAGE_FAILED=finding Node.js - no winget on this PC"
  goto :report_and_stop
)
choice /C YN /N /M "  Install Node.js now? [Y/N] "
if errorlevel 2 (
  echo.
  echo   No problem. Install it from https://nodejs.org/ and run this again.
  echo.
  pause
  exit /b 1
)
echo.
echo   Installing Node.js via winget. Windows may ask for permission...
winget install -e --id OpenJS.NodeJS.LTS --accept-package-agreements --accept-source-agreements
echo.
call :find_node
if not defined NODE_EXE (
  echo   Node.js was installed but this window cannot see it yet.
  echo   Close this window and double-click Start Windows.cmd again.
  echo.
  pause
  exit /b 1
)
:node_done

REM ==== Python =======================================================
call :find_python
if defined PY_EXE goto :py_done
if defined PY_ARM goto :py_arm_only

echo   Python is required and was not found.
if "%STORE_STUB%"=="1" (
  echo.
  echo   Note: Windows has a placeholder "python" that only opens the
  echo   Microsoft Store. That is not Python, so it does not count.
)
call :show_scan
goto :py_install

:py_arm_only
echo   Found Python, but it is the ARM64 build:
echo       %PY_ARM%
echo.
echo   The solver ^(OR-Tools^) is not published for ARM64 Windows, so it
echo   cannot be installed against that one. The normal 64-bit build
echo   works fine on this PC - Windows runs it under emulation.

:py_install
echo.
choice /C YN /N /M "  Install the 64-bit Python now? [Y/N] "
if errorlevel 2 (
  echo.
  echo   No problem. Install the 64-bit build from
  echo   https://www.python.org/downloads/windows/ and run this again.
  echo   Pick "Windows installer ^(64-bit^)", NOT the ARM64 one.
  echo.
  pause
  exit /b 1
)

REM Attempt 1: winget, but under a different version ID. winget identifies a
REM package by ID alone, so asking for 3.12 x64 when 3.12 ARM64 is already
REM present just reports "already installed" and does nothing.
if "%WINGET%"=="1" (
  echo.
  echo   Installing 64-bit Python via winget. Windows may ask for permission...
  winget install -e --id Python.Python.3.13 --architecture x64 --force --accept-package-agreements --accept-source-agreements
  set "PY_ARM="
  call :find_python
  if defined PY_EXE goto :py_done
  echo   winget did not give us a usable 64-bit Python. Trying a direct download...
)

REM Attempt 2: the official installer from python.org, run per-user so it
REM needs no administrator rights.
echo.
echo   Downloading the official 64-bit Python installer ^(about 29 MB^)...
set "PYSETUP=%TEMP%\idm-python-x64.exe"
if exist "%PYSETUP%" del "%PYSETUP%" >nul 2>&1
call :download "https://www.python.org/ftp/python/3.13.7/python-3.13.7-amd64.exe" "%PYSETUP%"
if not exist "%PYSETUP%" call :download "https://www.python.org/ftp/python/3.12.10/python-3.12.10-amd64.exe" "%PYSETUP%"
if exist "%PYSETUP%" (
  echo   Installing. This takes a minute and the window may look idle...
  "%PYSETUP%" /quiet InstallAllUsers=0 PrependPath=1 Include_test=0
  del "%PYSETUP%" >nul 2>&1
  set "PY_ARM="
  call :find_python
  if defined PY_EXE goto :py_done
)

REM Attempt 3: hand it over, but show exactly what was searched so we are not
REM guessing about where it ended up.
echo.
echo   Could not find a usable 64-bit Python, even after installing.
call :show_scan
echo   To do it by hand:
echo     1. Open https://www.python.org/downloads/windows/
echo     2. Pick "Windows installer ^(64-bit^)" - NOT "ARM64"
echo     3. Tick "Add python.exe to PATH" during setup
echo     4. Close this window and double-click Start Windows.cmd again
echo.
start "" "https://www.python.org/downloads/windows/"
set "STAGE_FAILED=finding a 64-bit Python after trying to install one"
goto :report_and_stop
:py_done

echo   Using Python:  %PY_EXE%   ^(%PY_ARCH%^)
echo   Using Node:    %NODE_EXE%
echo.

REM ==== virtual environment ==========================================
REM A venv remembers the interpreter that made it, so one built with a
REM different Python has to be rebuilt rather than reused.
if exist "%HERE%\.venv\Scripts\python.exe" (
  call :is_arm_python "%HERE%\.venv\Scripts\python.exe"
  if "!IS_ARM!"=="1" (
    echo   The existing environment was built with the ARM64 Python, which
    echo   cannot install the solver. Rebuilding it...
    rmdir /s /q "%HERE%\.venv"
  )
)

if not exist "%HERE%\.venv\Scripts\python.exe" (
  echo   Creating the Python environment, one moment...
  "%PY_EXE%" -m venv "%HERE%\.venv"
  if errorlevel 1 goto :failed
)

set "VENV_PY=%HERE%\.venv\Scripts\python.exe"

"%VENV_PY%" -c "import ortools" >nul 2>&1
if errorlevel 1 (
  echo   Installing the solver ^(OR-Tools^). This takes a minute the first time...
  "%VENV_PY%" -m pip install --quiet --upgrade pip >nul 2>&1
  "%VENV_PY%" -m pip install ortools > "%PIPLOG%" 2>&1
  if errorlevel 1 (
    type "%PIPLOG%"
    goto :failed_ortools
  )
)

REM ==== node packages ================================================
REM Absolute paths only - pushd inside parenthesised blocks is unreliable.
REM ==== node packages ================================================
REM Check that the web directory actually exists and has what it needs.
if not exist "%HERE%\web\package.json" (
  echo.
  echo   The web/ folder is missing or incomplete. This can happen if the
  echo   zip was not fully extracted. Try deleting the folder, extracting
  echo   the zip again, and running Start Windows.cmd once more.
  echo.
  echo   If it still fails, extract to a simple path like C:\IowaDistrictingMachine
  echo   instead of a temp folder.
  set "STAGE_FAILED=web/package.json not found - incomplete extraction"
  goto :report_and_stop
)

if not exist "%HERE%\web\node_modules" (
  echo   Installing the web packages. This takes a minute the first time...
  call npm install --prefix "%HERE%\web" > "%NPMLOG%" 2>&1
  if errorlevel 1 (
    type "%NPMLOG%"
    set "STAGE_FAILED=npm install"
    goto :report_and_stop
  )
)

if not exist "%HERE%\web\dist\index.html" (
  echo   Building the interface...
  call npm run build --prefix "%HERE%\web" > "%NPMLOG%" 2>&1
  if errorlevel 1 (
    type "%NPMLOG%"
    set "STAGE_FAILED=building the interface"
    goto :report_and_stop
  )
)

REM ==== go ===========================================================
echo.
echo   Starting. Your browser will open at http://localhost:5175
echo   Leave this window open while you use the app; close it to stop.
echo.
REM Run from the web dir so paths like web/dist resolve, but keep an
REM absolute reference so the log file lands next to the launcher.
node "%HERE%\web\server\index.js" --serve-dist --open 2> "%SRVLOG%"
set "SERVER_EXIT=!ERRORLEVEL!"
if not "!SERVER_EXIT!"=="0" (
  echo.
  echo   The app stopped unexpectedly ^(exit code !SERVER_EXIT!^).
  if exist "%SRVLOG%" type "%SRVLOG%"
  set "STAGE_FAILED=running the app - exit code !SERVER_EXIT!"
  goto :report_and_stop
)

echo.
echo   The app has stopped. You can close this window.
echo.
pause
goto :eof


REM ===================================================================
REM  Finding things.
REM
REM  Three traps. A PATH changed by an installer does not reach a window
REM  that was already open, so install folders get checked directly.
REM  Windows ships placeholder python.exe in WindowsApps that answers
REM  `where` but only opens the Store, so a candidate has to actually
REM  run. And OR-Tools publishes no ARM64 Windows package, so an ARM64
REM  Python is set aside rather than used.
REM ===================================================================
:find_python
set "PY_EXE="
set "PY_ARCH="
set "PY_ARM="
set "STORE_STUB=0"
set "SCAN_LOG=%TEMP%\idm-python-scan.txt"
break > "%SCAN_LOG%" 2>nul

REM An escape hatch: put the full path to a python.exe in python-path.txt
REM next to this script and it will be used before anything else.
if exist "python-path.txt" (
  set "MANUAL_PY="
  set /p MANUAL_PY=<"python-path.txt"
  if defined MANUAL_PY call :consider_python "!MANUAL_PY!"
)
if defined PY_EXE exit /b 0

REM Enumerate the install folders rather than guessing version numbers - a
REM hardcoded list misses whatever version actually got installed.
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do call :consider_python "%%~D\python.exe"
for /d %%D in ("%ProgramFiles%\Python3*") do call :consider_python "%%~D\python.exe"
set "PF86=%ProgramFiles(x86)%"
for /d %%D in ("%PF86%\Python3*") do call :consider_python "%%~D\python.exe"
call :consider_python "C:\Python313\python.exe"
call :consider_python "C:\Python312\python.exe"
if defined PY_EXE exit /b 0

for /f "delims=" %%P in ('py -3 -c "import sys;print(sys.executable)" 2^>nul') do (
  call :consider_python "%%P"
)
if defined PY_EXE exit /b 0

for %%C in (python.exe python3.exe) do (
  for /f "delims=" %%P in ('where %%C 2^>nul') do (
    echo %%P | find /i "WindowsApps" >nul
    if errorlevel 1 (
      call :consider_python "%%P"
    ) else (
      set "STORE_STUB=1"
      >>"%SCAN_LOG%" echo   skipped ^(Microsoft Store placeholder^): %%P
    )
  )
)
exit /b 0

:show_scan
echo.
echo   ---- what was checked -------------------------------------------
if exist "%SCAN_LOG%" type "%SCAN_LOG%"
if not exist "%SCAN_LOG%" echo   ^(nothing was found to check^)
echo   -----------------------------------------------------------------
echo   If none of the above is the Python you installed, put its full
echo   path into a file called python-path.txt next to this script and
echo   run again. It looks like:
echo       C:\Users\you\AppData\Local\Programs\Python\Python313\python.exe
echo.
exit /b 0

:consider_python
REM Decisions here use exit codes only. Capturing a command's output with
REM `for /f` breaks when the command starts with a quoted path and contains
REM further quotes - cmd mangles the line and hands back nothing, which is
REM indistinguishable from "not ARM64" and silently picks the wrong Python.
if defined PY_EXE exit /b 0
if not exist "%~1" exit /b 0
>>"%SCAN_LOG%" echo   found: %~1
"%~1" -c "import sys;raise SystemExit(0 if sys.version_info>=(3,9) else 1)" >nul 2>&1
if errorlevel 1 (
  >>"%SCAN_LOG%" echo          rejected: will not run, or older than Python 3.9
  exit /b 0
)

call :is_arm_python "%~1"
>>"%SCAN_LOG%" echo          build platform: !PY_PLATFORM!
if "!IS_ARM!"=="1" (
  >>"%SCAN_LOG%" echo          rejected: ARM64 build, OR-Tools has no ARM64 package
  if not defined PY_ARM set "PY_ARM=%~1"
  exit /b 0
)
set "PY_EXE=%~1"
if "!IS_ARM!"=="0" (set "PY_ARCH=64-bit") else (set "PY_ARCH=unknown")
>>"%SCAN_LOG%" echo          ACCEPTED ^(!PY_ARCH! / !PY_PLATFORM!^)
exit /b 0

:is_arm_python
REM IS_ARM = 1 ARM64, 0 not, ? could not tell.
REM
REM Do NOT use platform.machine() here. On Windows it just reads the
REM PROCESSOR_ARCHITECTURE environment variable, which a child process
REM inherits from its parent - so an x64 Python launched from an ARM64
REM cmd.exe reports ARM64 and gets rejected even though it is the one we
REM want. sysconfig.get_platform() is fixed when Python is compiled
REM ("win-amd64" or "win-arm64") and cannot be fooled by the environment.
set "IS_ARM=?"
set "PY_PLATFORM="
"%~1" -c "import sysconfig;print(sysconfig.get_platform())" > "%TEMP%\idm-plat.txt" 2>nul
if exist "%TEMP%\idm-plat.txt" set /p PY_PLATFORM=<"%TEMP%\idm-plat.txt"

"%~1" -c "import sysconfig,sys;sys.exit(0 if 'arm' in sysconfig.get_platform().lower() else 1)" >nul 2>&1
if not errorlevel 1 (
  set "IS_ARM=1"
  exit /b 0
)
REM win-amd64 is the only Windows platform OR-Tools publishes a wheel for -
REM not win-arm64, and not win32 either.
"%~1" -c "import sysconfig,sys;sys.exit(0 if 'amd64' in sysconfig.get_platform().lower() else 1)" >nul 2>&1
if not errorlevel 1 (
  set "IS_ARM=0"
  exit /b 0
)
if defined PY_PLATFORM (
  REM sysconfig answered, and it is neither arm64 nor amd64 - a 32-bit or
  REM otherwise unusual build that OR-Tools does not ship for
  set "IS_ARM=1"
  exit /b 0
)
REM sysconfig did not answer at all - fall back to the folder name, which
REM python.org suffixes with -arm64 for that build.
echo %~1 | find /i "arm64" >nul
if not errorlevel 1 (set "IS_ARM=1") else (set "IS_ARM=0")
exit /b 0

:download
REM %1 = url, %2 = destination. curl ships with Windows 10 1803+; PowerShell
REM covers anything older.
where curl >nul 2>&1
if not errorlevel 1 (
  curl -L --fail --silent --show-error -o "%~2" "%~1"
  if exist "%~2" exit /b 0
)
powershell -NoProfile -ExecutionPolicy Bypass -Command "try{[Net.ServicePointManager]::SecurityProtocol=[Net.SecurityProtocolType]::Tls12;Invoke-WebRequest -Uri '%~1' -OutFile '%~2' -UseBasicParsing}catch{exit 1}" >nul 2>&1
exit /b 0

:find_node
set "NODE_EXE="
for /f "delims=" %%P in ('where node 2^>nul') do (
  if not defined NODE_EXE set "NODE_EXE=%%P"
)
if defined NODE_EXE goto :verify_node
call :try_node_dir "%ProgramFiles%\nodejs"
call :try_node_dir "%ProgramFiles(x86)%\nodejs"
call :try_node_dir "%LOCALAPPDATA%\Programs\nodejs"
goto :verify_node

:try_node_dir
if defined NODE_EXE exit /b 0
if exist "%~1\node.exe" (
  set "NODE_EXE=%~1\node.exe"
  set "PATH=%~1;!PATH!"
)
exit /b 0

:verify_node
if not defined NODE_EXE exit /b 0
"%NODE_EXE%" -v >nul 2>&1
if errorlevel 1 set "NODE_EXE="
exit /b 0

:failed_ortools
set "STAGE_FAILED=installing OR-Tools"
echo.
echo   The solver ^(OR-Tools^) could not be installed.
call :is_arm_python "%PY_EXE%"
if "%IS_ARM%"=="1" (
  echo.
  echo   This is the ARM64 build of Python, and OR-Tools is not published
  echo   for ARM64 Windows - there is no package to install. Get the
  echo   ordinary 64-bit build instead; it runs fine on this PC:
  echo       https://www.python.org/downloads/windows/
  echo   Pick "Windows installer ^(64-bit^)", NOT the ARM64 one.
  echo.
  echo   Removing the half-built environment so the next run starts clean.
  if exist "%HERE%\.venv" rmdir /s /q "%HERE%\.venv"
)
echo.
echo   The app will still start without the solver, but it searches much
echo   less well and the ratchet and proofs will not work.
goto :report_and_stop

:failed
set "STAGE_FAILED=setup"
echo.
echo   Something went wrong above. Nothing was damaged - you can close
echo   this window and try again.
goto :report_and_stop

:report_and_stop
REM Collect everything into one file. A cmd window disappears as soon as a
REM key is pressed at "pause", taking the error with it, so the file is the
REM only reliable way to get this back to me.
>>"%LOG%" echo ==== FAILED while: %STAGE_FAILED% ====
>>"%LOG%" echo.
>>"%LOG%" echo Python chosen : %PY_EXE%  (%PY_ARCH%)
>>"%LOG%" echo Python ARM64  : %PY_ARM%
>>"%LOG%" echo Node chosen   : %NODE_EXE%
>>"%LOG%" echo winget present: %WINGET%
>>"%LOG%" echo.
>>"%LOG%" echo ---- python paths checked ----
if exist "%SCAN_LOG%" type "%SCAN_LOG%" >> "%LOG%"
>>"%LOG%" echo.
>>"%LOG%" echo ---- pip output ----
if exist "%PIPLOG%" type "%PIPLOG%" >> "%LOG%"
>>"%LOG%" echo.
>>"%LOG%" echo ---- npm output ----
if exist "%NPMLOG%" type "%NPMLOG%" >> "%LOG%"
>>"%LOG%" echo.
>>"%LOG%" echo ---- server errors ----
if exist "%SRVLOG%" type "%SRVLOG%" >> "%LOG%"
>>"%LOG%" echo.
>>"%LOG%" echo ---- versions ----
if defined NODE_EXE "%NODE_EXE%" -v >> "%LOG%" 2>&1
if defined PY_EXE "%PY_EXE%" -V >> "%LOG%" 2>&1
if exist "%HERE%\.venv\Scripts\python.exe" "%HERE%\.venv\Scripts\python.exe" -c "import ortools;print('ortools',ortools.__version__)" >> "%LOG%" 2>&1
>>"%LOG%" echo.
>>"%LOG%" echo ---- folders present ----
if exist "%HERE%\.venv" (>>"%LOG%" echo .venv exists) else (>>"%LOG%" echo .venv missing)
if exist "%HERE%\web\node_modules" (>>"%LOG%" echo node_modules exists) else (>>"%LOG%" echo node_modules missing)
if exist "%HERE%\web\dist\index.html" (>>"%LOG%" echo dist exists) else (>>"%LOG%" echo dist missing)

echo.
echo   ==================================================================
echo   The full details were saved to:
echo.
echo       %LOG%
echo.
echo   It is opening in Notepad now. Select all ^(Ctrl+A^), copy
echo   ^(Ctrl+C^) and send it over - that is all I need.
echo   ==================================================================
echo.
start "" notepad "%LOG%"
pause
exit /b 1
