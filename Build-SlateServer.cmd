@echo off
rem Double-click to build out\slate-server.iso (the Slate Server installer) through WSL Debian.
rem Uses the same WSL Debian that Build-Slate.cmd set up. The first build downloads Debian's
rem network installer (about 750 MB); later builds reuse it and take about a minute.
setlocal
set "HERE=%~dp0"
wsl.exe -d Debian -u root --exec bash -lc "cd \"$(wslpath -a '%HERE%')\" && bash slate-server/iso/build-iso.sh \"$PWD/out\""
if errorlevel 1 (echo. & echo Build failed. See the messages above.)
pause