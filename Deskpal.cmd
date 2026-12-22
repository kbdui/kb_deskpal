@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

set "DESKPAL_LAUNCH_PYTHON=%CD%\.venv\Scripts\python.exe"
if not exist "%DESKPAL_LAUNCH_PYTHON%" (
    echo Deskpal Explore requires its own .venv.
    popd
    exit /b 1
)
set "DESKPAL_EXPLORE_ROOT=%CD%"

"%DESKPAL_LAUNCH_PYTHON%" -I -m deskpal.gui %*
set "DESKPAL_LAUNCH_STATUS=%ERRORLEVEL%"
if not "%DESKPAL_LAUNCH_STATUS%"=="0" (
    echo.
    echo Deskpal could not start. Check the Python environment and GUI dependencies above.
    pause
)
popd
exit /b %DESKPAL_LAUNCH_STATUS%
