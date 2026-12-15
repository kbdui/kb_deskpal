@echo off
setlocal DisableDelayedExpansion
pushd "%~dp0" || exit /b 1

set "DESKPAL_LAUNCH_PYTHON=%DESKPAL_PYTHON%"
if not defined DESKPAL_LAUNCH_PYTHON if exist ".venv\Scripts\python.exe" set "DESKPAL_LAUNCH_PYTHON=%CD%\.venv\Scripts\python.exe"
if not defined DESKPAL_LAUNCH_PYTHON if defined VIRTUAL_ENV if exist "%VIRTUAL_ENV%\Scripts\python.exe" set "DESKPAL_LAUNCH_PYTHON=%VIRTUAL_ENV%\Scripts\python.exe"
if not defined DESKPAL_LAUNCH_PYTHON if defined CONDA_PREFIX if /i not "%CONDA_DEFAULT_ENV%"=="base" if exist "%CONDA_PREFIX%\python.exe" set "DESKPAL_LAUNCH_PYTHON=%CONDA_PREFIX%\python.exe"
if not defined DESKPAL_LAUNCH_PYTHON if exist "%USERPROFILE%\.conda\environments.txt" (
    for /f "usebackq delims=" %%I in ("%USERPROFILE%\.conda\environments.txt") do (
        if not defined DESKPAL_LAUNCH_PYTHON if /i "%%~nxI"=="deskpal_env" if exist "%%~I\python.exe" set "DESKPAL_LAUNCH_PYTHON=%%~I\python.exe"
    )
)
if not defined DESKPAL_LAUNCH_PYTHON set "DESKPAL_LAUNCH_PYTHON=python"

"%DESKPAL_LAUNCH_PYTHON%" -m deskpal.gui %*
set "DESKPAL_LAUNCH_STATUS=%ERRORLEVEL%"
if not "%DESKPAL_LAUNCH_STATUS%"=="0" (
    echo.
    echo Deskpal could not start. Check the Python environment and GUI dependencies above.
    pause
)
popd
exit /b %DESKPAL_LAUNCH_STATUS%
