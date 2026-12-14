@echo off
setlocal
cd /d "%~dp0.."
if not exist dist\index.html (
    echo Run node scripts/build-standalone.mjs first.
    exit /b 1
)
python -m PyInstaller --noconfirm --clean --onefile --console --name FACI-SVG-Compare --add-data "dist\index.html:." __main__.py
if errorlevel 1 exit /b 1
echo Built dist\FACI-SVG-Compare.exe
