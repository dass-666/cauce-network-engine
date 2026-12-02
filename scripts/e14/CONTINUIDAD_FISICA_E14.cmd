@echo off
setlocal
cd /d "%~dp0"
rem Cauce E14 - Continuidad FISICA con dos enlaces y TU servidor propio autorizado (F4, F5, F8, F9). EN PERSONA.
rem Requisitos: Samsung por USB con "Modem USB" + Wi-Fi encendido; el servidor propio arrancado en OTRO equipo autorizado:
rem   python -m cauce labserver --host <IP privada o 100.x> --port 8770 --clave-archivo clave_lab.txt
rem El corte del enlace principal es imprescindible: es lo que se mide (la sesion y las escrituras deben sobrevivirlo).
rem No es repetir F6/F7: esta vez se observa la continuidad A TRAVES del corte. No toca rutas, adaptadores ni el firewall.
set "PY="
where py >nul 2>nul && set "PY=py -3.13"
if defined PY %PY% -c "1" >nul 2>nul || set "PY="
if not defined PY where py >nul 2>nul && set "PY=py -3"
if not defined PY where python >nul 2>nul && set "PY=python"
set "PYTHONIOENCODING=utf-8"
set "NE=%USERPROFILE%\cauce-lab-e14\network-engine"
if not exist "%NE%\cauce" (echo E14 no esta instalada. & pause & exit /b 2)
if "%~1"=="" (
  set /p "URL=Direccion del servidor propio (http://IP:8770/CLAVE): "
) else (set "URL=%~1")
choice /c SN /m "Estas frente al equipo, sin escritorio remoto, con el Samsung por USB y el Wi-Fi encendido"
if errorlevel 2 (echo Cancelado: no se cambio nada. & pause & exit /b 2)
for /f %%t in ('powershell -NoProfile -Command "Get-Date -Format yyyyMMdd-HHmmss"') do set "T=%%t"
set "OUT=%USERPROFILE%\cauce-lab-e14\informes\continuidad-fisica-%T%"
cd /d "%NE%"
%PY% -m cauce fieldcheck --lab-url "%URL%" --out "%OUT%" --steps 240 --lab-port-offset 500
set "RC=%ERRORLEVEL%"
echo.
echo Informe: %OUT%  (F4 sesion de navegador, F5 tarea larga, F8 sin escrituras repetidas, F9 que le paso a la sesion)
if not "%CAUCE_LAB_SIN_PAUSA%"=="1" pause
exit /b %RC%
