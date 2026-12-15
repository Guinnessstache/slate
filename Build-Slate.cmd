@echo off
rem Double-click to build slate.iso. Pass options through, e.g.  Build-Slate.cmd -TestVM
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0Build-Slate.ps1" %*
pause
