@echo off
rem Servidor de validacion PROPIO y privado (E5). Se ejecuta en un SEGUNDO equipo tuyo, NO en la MSI.
rem Uso: SERVIDOR_VALIDACION.cmd <IP de escucha> [IP permitida]
rem   p. ej. SERVIDOR_VALIDACION.cmd 100.100.24.25 100.98.48.105   (escucha en Tailscale; solo admite a la MSI)
rem E24: con la segunda IP, cualquier otro origen recibe 404 aunque conozca la clave.
rem Python: si CAUCE_PY tiene la ruta comprobada de python.exe, se usa esa; si no, py -3 o python.
rem Parar: Ctrl+C o cerrar la ventana. No abre puertos en el router ni publica nada.
setlocal
cd /d "%~dp0\..\.."
set "IP=%~1"
set "PERMITIR="
if not "%~2"=="" set "PERMITIR=--permitir %~2"
if "%IP%"=="" (
  echo Direcciones IPv4 de este equipo:
  ipconfig | findstr /R /C:"IPv4"
  set /p IP=">>> Escribe la IPv4 privada de este equipo (192.168.x.x, 10.x.x.x o 100.x.x.x de Tailscale): "
)
set "DATOS=%USERPROFILE%\cauce-servidor-validacion"
if not exist "%DATOS%" mkdir "%DATOS%"
if defined CAUCE_PY (set "PY="%CAUCE_PY%"") else (where py >nul 2>nul && (set "PY=py -3") || (set "PY=python"))
echo.
echo Firewall de Windows: si aparece una ventana pidiendo permiso, pulsa CANCELAR y avisa (no se crean excepciones).
echo La URL para la MSI es http://%IP%:8770/^<clave^>; la clave esta en %DATOS%\clave.txt
if defined PERMITIR echo Solo se admite el origen %~2.
echo.
%PY% -m cauce labserver --host %IP% --port 8770 --clave-archivo "%DATOS%\clave.txt" %PERMITIR%
endlocal
