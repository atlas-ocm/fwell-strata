@echo off
setlocal EnableExtensions DisableDelayedExpansion
if not exist "%~dp0python\python.exe" (
  echo Portable Python is missing: "%~dp0python\python.exe"
  exit /b 9
)
"%~dp0python\python.exe" -m fwell.prepare %*
set "exitcode=%errorlevel%"
exit /b %exitcode%
