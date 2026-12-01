@echo off
REM Drop this .bat (or a shortcut to it) into shell:sendto on Windows.
REM Update REPO_DIR below to your local media-utilities folder path.
set "REPO_DIR=%~dp0"
if exist "%REPO_DIR%\.venv\Scripts\pythonw.exe" (
    start "" "%REPO_DIR%\.venv\Scripts\pythonw.exe" "%REPO_DIR%\gui.py" %*
) else (
    start "" pythonw "%REPO_DIR%\gui.py" %*
)
