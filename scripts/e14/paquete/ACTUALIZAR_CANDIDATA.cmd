@echo off
rem ACTUALIZA una instalación EXISTENTE de la candidata E14. Uso: ACTUALIZAR_CANDIDATA.cmd <laboratorio> <clon de Network Engine> [/SIMULAR]
setlocal
set "SIM="
if /i "%~3"=="/SIMULAR" set "SIM=-Simular"
if "%~2"=="" (echo Uso: ACTUALIZAR_CANDIDATA.cmd ^<laboratorio^> ^<clon^> [/SIMULAR] ^& exit /b 2)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0candidata.ps1" -Modo actualizar -Lab "%~1" -Clon "%~2" %SIM%
exit /b %errorlevel%
