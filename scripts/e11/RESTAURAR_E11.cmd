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
rem Restauracion segura (combinacion PARADA). Uso: RESTAURAR_E11.cmd RUTA\datos-e10-AAAAMMDD-HHMMSS.zip
if "%~1"=="" (echo Falta la ruta del respaldo .zip & pause & exit /b 2)
%PY% e11.py restaurar %1
set "RC=%ERRORLEVEL%"
if not "%CAUCE_LAB_SIN_PAUSA%"=="1" if not "%CAUCE_E11_MENU%"=="1" pause
exit /b %RC%
