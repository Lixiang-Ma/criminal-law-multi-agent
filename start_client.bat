@echo off
setlocal
rem Start the desktop client (native window, no browser, no console left behind).
rem
rem This file must stay ASCII-only with CRLF line endings. cmd.exe reads a batch
rem file byte by byte using the console code page (936/GBK on zh-CN Windows), so
rem UTF-8 text or LF-only newlines make cmd lose its place in the file and run
rem fragments of later lines as commands: garbled errors, and the launcher below
rem never runs. Keep all Chinese text out of this file.
rem
rem Equivalent to running in the project root:
rem     .venv\Scripts\pythonw.exe main.py --app
rem Extra arguments are passed through:
rem     start_client.bat --mock      (offline debugging with a local fake LLM)
cd /d "%~dp0"
if exist ".venv\Scripts\pythonw.exe" (
    start "" ".venv\Scripts\pythonw.exe" main.py --app %*
    exit /b 0
)
echo.
echo [ERROR] Virtual environment not found: .venv\Scripts\pythonw.exe
echo Create it in the project root, then run this file again:
echo     python -m venv .venv
echo     .venv\Scripts\pip install -r requirements.txt
echo.
pause
exit /b 1
