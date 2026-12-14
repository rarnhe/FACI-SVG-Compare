@echo off
setlocal EnableExtensions DisableDelayedExpansion
echo [FACI] Starting Windows EXE build...
pushd "%~dp0.." || (
    echo [ERROR] Cannot enter the project directory.
    exit /b 1
)
echo [1/4] Checking project files in "%CD%"
if not exist "__main__.py" (
    echo [ERROR] Missing __main__.py in the project root.
    goto :failed
)
if not exist "dist\index.html" goto :nohtml
for %%F in ("dist\index.html") do if %%~zF EQU 0 goto :nohtml

echo [2/4] Checking Python and dependencies...
set "FACI_PYTHON=..\python-3.14.6-embed-amd64\python.exe"
if not exist "%FACI_PYTHON%" (
    echo [ERROR] Missing "%FACI_PYTHON%". See README.md for embedded Python setup.
    goto :failed
)
echo [FACI] Interpreter: "%FACI_PYTHON%"
"%FACI_PYTHON%" -u -c "import sys; print(sys.executable, sys.version); import PyInstaller, tornado, openpyxl; print('PyInstaller', PyInstaller.__version__, 'Tornado', tornado.version, 'openpyxl', openpyxl.__version__)"
if errorlevel 1 (
    echo [ERROR] Check the embedded Python dependencies and python314._pth. See README.md.
    goto :failed
)

echo [3/4] Running PyInstaller. This may take several minutes...
"%FACI_PYTHON%" -u -m PyInstaller --noconfirm --clean --onefile --windowed --name FACI-SVG-Compare --add-data "dist\index.html:." "__main__.py"
if errorlevel 1 (
    echo [ERROR] PyInstaller failed. Check the output above and close any running copy of the EXE.
    goto :failed
)

echo [4/4] Checking generated EXE...
if not exist "dist\FACI-SVG-Compare.exe" goto :noexe
for %%F in ("dist\FACI-SVG-Compare.exe") do (
    if %%~zF EQU 0 goto :noexe
    echo [OK] "%%~fF" - %%~zF bytes
)
popd
exit /b 0

:nohtml
echo [ERROR] Missing or empty dist\index.html. Run this command first:
echo node scripts\build-standalone.mjs .build-deps/node_modules
goto :failed

:noexe
echo [ERROR] Missing or empty dist\FACI-SVG-Compare.exe

:failed
popd
exit /b 1
