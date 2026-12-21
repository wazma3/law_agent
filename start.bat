@echo off
setlocal
pushd "%~dp0" || exit /b 1
py -3 -c "import sys;sys.exit(sys.version_info[:2] < (3,10))" >nul 2>&1
if not errorlevel 1 (
  py -3 -B -X utf8 server.py --open
  goto done
)
python -c "import sys;sys.exit(sys.version_info[:2] < (3,10))" >nul 2>&1
if errorlevel 1 (
  echo Python 3.10+ required. Please install Python and add it to PATH.
  pause
  popd
  exit /b 1
)
python -B -X utf8 server.py --open
:done
if errorlevel 1 pause
popd
endlocal
