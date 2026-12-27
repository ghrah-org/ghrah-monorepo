@echo off
rem SPDX-License-Identifier: Apache-2.0
if "%~1"=="" exit /b 2
"%~f1\runtime\python\cpython-3.15.2-windows-x86_64-none\python.exe" -I -B "%~dp0desktop_update.py" --app %*
exit /b %errorlevel%
