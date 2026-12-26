@echo off
rem SPDX-License-Identifier: Apache-2.0
"%~dp0runtime\python\cpython-3.15.2-windows-x86_64-none\python.exe" -I -B "%~dp0runtime\runtime.py" stop
exit /b %errorlevel%
