@echo off
rem Instalación NUEVA de la candidata E14 (laboratorio). Uso: INSTALAR_CANDIDATA.cmd <carpeta destino vacía> [/SIMULAR]
setlocal
set "SIM="
if /i "%~2"=="/SIMULAR" set "SIM=-Simular"
if "%~1"=="" (echo Uso: INSTALAR_CANDIDATA.cmd ^<carpeta destino^> [/SIMULAR] ^& exit /b 2)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0candidata.ps1" -Modo nueva -Destino "%~1" %SIM%
exit /b %errorlevel%
