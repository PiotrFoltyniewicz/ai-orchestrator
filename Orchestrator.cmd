@echo off
setlocal
pushd "%~dp0"
title Orchestrator - Local dashboard
if exist "%USERPROFILE%\.local\bin\uv.exe" set "PATH=%USERPROFILE%\.local\bin;%PATH%"
where codex.exe >nul 2>nul
if errorlevel 1 (
    for /d %%D in ("%USERPROFILE%\.vscode\extensions\openai.chatgpt-*-win32-x64") do (
        if exist "%%D\bin\windows-x86_64\codex.exe" set "PATH=%PATH%;%%D\bin\windows-x86_64"
    )
)
uv run --locked orchestrator ui
if errorlevel 1 pause
popd
endlocal
