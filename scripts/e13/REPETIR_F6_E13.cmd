@echo off
setlocal
cd /d "%~dp0"
set "PY="
where py >nul 2>nul && set "PY=py -3.13"
if defined PY %PY% -c "1" >nul 2>nul || set "PY="
if not defined PY where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
if not defined PY (
  echo No se encontro Python. Instala Python 3.13 de python.org y vuelve a intentarlo.
  pause
  exit /b 2
)
set "PYTHONIOENCODING=utf-8"
rem Repeticion SOLO de F6/F7 (corte fisico guiado, unos 5 min). EN PERSONA: necesita el Samsung por USB con Modem USB activo y el Wi-Fi encendido.
rem Usa el Network Engine INSTALADO del laboratorio E13, solo observa (no toca rutas ni adaptadores) y solo abre y cierra conexiones TCP a github.com:443.
set "NE=%USERPROFILE%\cauce-lab-e13\network-engine"
if not exist "%NE%\cauce" (echo No esta instalado el laboratorio E13: ejecuta INSTALAR_E13.cmd. & pause & exit /b 2)
echo Repeticion de F6: la ventana te dira CUAL es el enlace principal y COMO cortarlo.
echo Antes: Samsung conectado por USB con "Modem USB" activo y Wi-Fi de la MSI encendido.
choice /c SN /m "Estas frente al equipo y sin escritorio remoto"
if errorlevel 2 (echo Cancelado: no se cambio nada. & pause & exit /b 2)
for /f %%i in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "T=%%i"
set "OUT=%USERPROFILE%\cauce-lab-e13\informes\f6-repeticion-%T%"
pushd "%NE%"
%PY% -m cauce fieldcheck --objetivo github.com:443 --engines lab --lab-port-offset 500 --out "%OUT%"
set "RC=%ERRORLEVEL%"
popd
echo.
echo Informe: %OUT%\fieldcheck.md
if not "%CAUCE_E13_MENU%"=="1" pause
exit /b %RC%
