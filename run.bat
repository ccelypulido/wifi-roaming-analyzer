@echo off
setlocal EnableExtensions
cd /d "%~dp0"

echo ======================================================
echo   Wi-Fi ^& AP Roaming Telemetry Analyzer
echo ======================================================

set "CUSTOM_PY=%PYTHON_EXE%"
set "PYTHON_EXE="

rem 1. Variable de entorno explicita PYTHON_EXE (override manual sin editar el script)
if defined CUSTOM_PY call :try_python "%CUSTOM_PY%"
if defined PYTHON_EXE goto :run_server

rem 2. Entorno virtual local del proyecto (si existe)
call :try_python "%~dp0.venv\Scripts\python.exe"
if defined PYTHON_EXE goto :run_server
call :try_python "%~dp0venv\Scripts\python.exe"
if defined PYTHON_EXE goto :run_server

rem 3. Buscar en PATH ignorando el alias de Microsoft Store (WindowsApps)
call :scan_path "python.exe"
if defined PYTHON_EXE goto :run_server
call :scan_path "python3.exe"
if defined PYTHON_EXE goto :run_server

rem 4. Carpetas locales y de sistema de instalaciones estandar de Python (mas reciente primero)
if defined LOCALAPPDATA call :scan_python_dir "%LOCALAPPDATA%\Programs\Python"
if defined PYTHON_EXE goto :run_server
if defined LOCALAPPDATA call :scan_python_dir "%LOCALAPPDATA%\Python"
if defined PYTHON_EXE goto :run_server
if defined ProgramFiles call :scan_python_dir "%ProgramFiles%"
if defined PYTHON_EXE goto :run_server
if defined ProgramFiles(x86) call :scan_python_dir "%ProgramFiles(x86)%"
if defined PYTHON_EXE goto :run_server
call :scan_python_dir "C:\"
if defined PYTHON_EXE goto :run_server

rem 5. Registro de Windows (PEP 514: instalaciones locales o en rutas personalizadas)
call :scan_registry "HKCU\Software\Python\PythonCore"
if defined PYTHON_EXE goto :run_server
call :scan_registry "HKLM\Software\Python\PythonCore"
if defined PYTHON_EXE goto :run_server
call :scan_registry "HKLM\Software\WOW6432Node\Python\PythonCore"
if defined PYTHON_EXE goto :run_server

rem 6. Python Launcher (py.exe) resolviendo el ejecutable real de Python 3
call :scan_path_py
if defined PYTHON_EXE goto :run_server
if defined SystemRoot call :try_py_launcher "%SystemRoot%\py.exe"
if defined PYTHON_EXE goto :run_server
if defined LOCALAPPDATA call :try_py_launcher "%LOCALAPPDATA%\Programs\Python\Launcher\py.exe"
if defined PYTHON_EXE goto :run_server

echo [ERROR] No se encontro una instalacion local valida de Python 3.6+.
echo Se omitio el alias de Microsoft Store (WindowsApps).
echo Por favor instala Python 3.6+ desde https://www.python.org/downloads/ (marca "Add python.exe to PATH")
echo o define la variable de entorno PYTHON_EXE apuntando a tu python.exe.
pause
goto :end

:run_server
echo Python detectado: %PYTHON_EXE%
echo Iniciando servidor en http://localhost:8050 ...
echo Presiona Ctrl+C en esta ventana para detener el servidor.
echo.
"%PYTHON_EXE%" "%~dp0server.py" %*
goto :end

:scan_path
set "TARGET_EXE=%~1"
set "REST_PATH=%PATH:"=%"
:scan_path_loop
if not defined REST_PATH exit /b 0
set "DIR_ITEM="
set "CUR_PATH=%REST_PATH%"
set "REST_PATH="
for /f "tokens=1* delims=;" %%A in ("%CUR_PATH%") do (
    set "DIR_ITEM=%%A"
    set "REST_PATH=%%B"
)
if defined DIR_ITEM call :try_python "%DIR_ITEM%\%TARGET_EXE%"
if defined PYTHON_EXE exit /b 0
goto :scan_path_loop

:scan_path_py
set "REST_PATH=%PATH:"=%"
:scan_path_py_loop
if not defined REST_PATH exit /b 0
set "DIR_ITEM="
set "CUR_PATH=%REST_PATH%"
set "REST_PATH="
for /f "tokens=1* delims=;" %%A in ("%CUR_PATH%") do (
    set "DIR_ITEM=%%A"
    set "REST_PATH=%%B"
)
if defined DIR_ITEM call :try_py_launcher "%DIR_ITEM%\py.exe"
if defined PYTHON_EXE exit /b 0
goto :scan_path_py_loop

:scan_python_dir
set "BASE_DIR=%~1"
if not exist "%BASE_DIR%" exit /b 1
if "%BASE_DIR:~-1%"=="\" set "BASE_DIR=%BASE_DIR:~0,-1%"
call :scan_python_pattern "%BASE_DIR%" "Python32*"
if defined PYTHON_EXE exit /b 0
call :scan_python_pattern "%BASE_DIR%" "Python31*"
if defined PYTHON_EXE exit /b 0
call :scan_python_pattern "%BASE_DIR%" "pythoncore-3.2*"
if defined PYTHON_EXE exit /b 0
call :scan_python_pattern "%BASE_DIR%" "pythoncore-3.1*"
if defined PYTHON_EXE exit /b 0
call :scan_python_pattern "%BASE_DIR%" "pythoncore-3.*"
if defined PYTHON_EXE exit /b 0
call :scan_python_pattern "%BASE_DIR%" "Python3*"
exit /b 0

:scan_python_pattern
for /f "delims=" %%D in ('dir /b /ad /o-n "%~1\%~2" 2^>nul') do (
    if not defined PYTHON_EXE call :try_python "%~1\%%D\python.exe"
)
exit /b 0

:scan_registry
set "REG_ROOT=%~1"
for /f "delims=" %%K in ('reg query "%REG_ROOT%" 2^>nul') do (
    if not defined PYTHON_EXE call :check_reg_subkey "%%K"
)
exit /b 0

:check_reg_subkey
set "SUBKEY=%~1"
if /i not "%SUBKEY:~0,5%"=="HKEY_" exit /b 1
for /f "tokens=1,2,*" %%A in ('reg query "%SUBKEY%\InstallPath" /v ExecutablePath 2^>nul') do (
    if not defined PYTHON_EXE (
        if /i "%%B"=="REG_SZ" call :try_python "%%C"
    )
)
if defined PYTHON_EXE exit /b 0
for /f "tokens=1,2,*" %%A in ('reg query "%SUBKEY%\InstallPath" /ve 2^>nul') do (
    if not defined PYTHON_EXE (
        if /i "%%B"=="REG_SZ" call :try_python "%%C\python.exe"
    )
)
exit /b 0

:try_py_launcher
set "PY_BIN=%~1"
if not defined PY_BIN exit /b 1
if /i not "%PY_BIN:\Microsoft\WindowsApps\=%"=="%PY_BIN%" exit /b 1
if not exist "%PY_BIN%" exit /b 1
for /f "delims=" %%R in ('"%PY_BIN%" -3 -c "import sys; print(sys.executable)" 2^>nul') do (
    if not defined PYTHON_EXE call :try_python "%%~R"
)
exit /b 0

:try_python
set "CAND=%~1"
if not defined CAND exit /b 1
if /i not "%CAND:\Microsoft\WindowsApps\=%"=="%CAND%" exit /b 1
if not exist "%CAND%" exit /b 1
for %%F in ("%CAND%") do set "CAND=%%~fF"
"%CAND%" -c "import sys; sys.exit(0 if sys.version_info >= (3, 6) else 1)" >nul 2>nul
if errorlevel 1 exit /b 1
set "PYTHON_EXE=%CAND%"
exit /b 0

:end
endlocal
