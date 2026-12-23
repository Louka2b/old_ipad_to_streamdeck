@echo off
set "LOG=%TEMP%\ipad_streamdeck_plugin.log"
echo [%date% %time%] start %* >> "%LOG%"
where python >nul 2>&1
if %errorlevel%==0 (
  python "%~dp0bridge.py" %* 2>> "%LOG%"
  exit /b
)
where py >nul 2>&1
if %errorlevel%==0 (
  py -3 "%~dp0bridge.py" %* 2>> "%LOG%"
  exit /b
)
for /d %%D in ("%LOCALAPPDATA%\Programs\Python\Python3*") do (
  "%%D\python.exe" "%~dp0bridge.py" %* 2>> "%LOG%"
  exit /b
)
echo Python introuvable >> "%LOG%"
