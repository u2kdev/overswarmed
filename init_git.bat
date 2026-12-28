@echo off
cd /d "D:\DRONE PROJECT"
git init
git add -A
git commit -m "initial: Graphite ground station stage A"
echo.
echo Git repo initialized.
echo.
echo To push to GitHub, run:
echo   git remote add origin https://github.com/u2kdev/overswarmed.git
echo   git push -u origin main
pause