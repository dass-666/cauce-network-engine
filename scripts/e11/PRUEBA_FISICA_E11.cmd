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
rem Prueba FISICA guiada (perfil completo): Samsung por USB (06, 06b) y corte de Wi-Fi (08c). HAZLA EN PERSONA, NO por escritorio remoto: apagar el Wi-Fi corta la sesion remota.
echo Esta prueba te pedira conectar el Samsung por USB y apagar el Wi-Fi. Hazla sentado frente a la MSI, no por escritorio remoto.
choice /c SN /m "Estas frente al equipo y sin escritorio remoto"
if errorlevel 2 (echo Cancelado: no se cambio nada. & pause & exit /b 2)
%PY% e11.py validar completo %*
set "RC=%ERRORLEVEL%"
if not "%CAUCE_LAB_SIN_PAUSA%"=="1" if not "%CAUCE_E11_MENU%"=="1" pause
exit /b %RC%
