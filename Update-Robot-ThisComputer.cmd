@echo off
setlocal
echo Updating MultiAgentRobot-office01 to 0.5.1.
echo Run this file as administrator. Existing identity and task state are retained.
powershell.exe -NoProfile -NonInteractive -File "%~dp0scripts\Update-InstalledRobot.ps1" -InstanceName office01 -PackageDirectory "%~dp0releases\Robot-0.5.1-win-x64"
if errorlevel 1 (
    echo Update failed. Review artifacts\robot-update-office01-0.5.1.json.
    pause
    exit /b 1
)
echo Update completed. Review artifacts\robot-update-office01-0.5.1.json.
pause
exit /b 0
