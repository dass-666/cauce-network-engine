@echo off
setlocal
cd /d "%~dp0"
:menu
cls
echo ==============================================================
echo   CAUCE (E13) - Network Engine + Monitor + Forms
echo   Solo laboratorio: portal propio y expedientes ficticios
echo ==============================================================
echo   1. ABRIR Cauce (tres motores + portal propio)
echo   D. ABRIR con la modalidad automatica de Forms DISPONIBLE (solo portal propio)
echo   2. DETENER todo
echo   3. Que hay pendiente (revisiones y envios recibidos)
echo   4. Copiar la contrasena de Monitor al portapapeles
echo.
echo   A. Analizar una pagina autorizada (solo lectura, no envia nada)
echo   B. Autorizar un dominio para analisis (solo con permiso expreso)
echo.
echo   Pruebas en persona (Samsung por USB + Wi-Fi):
echo   5. Monitor ante un corte fisico real (unos 5 min)
echo   6. Repetir F6/F7 (corte fisico, unos 5 min)
echo   C. Continuidad por TUNEL Tailscale con el servidor de Ronaldo (F4t-F9t)
echo.
echo   Mantenimiento:
echo   7. Comprobar la instalacion (solo lee)
echo   8. Validacion rapida (unos 5 min)
echo   9. Respaldar datos (con todo detenido)
echo   0. Salir
echo.
choice /c 1234567890ABCD /n /m "Elige una opcion: "
set "O=%ERRORLEVEL%"
if "%O%"=="10" exit /b 0
set "CAUCE_E13_MENU=1"
if "%O%"=="1" call DEMO_E13.cmd
if "%O%"=="2" call DETENER_E13.cmd
if "%O%"=="3" call RESUMEN_E13.cmd
if "%O%"=="4" call CLAVE_E13.cmd
if "%O%"=="5" call FISICA_MONITOR_E13.cmd
if "%O%"=="6" call REPETIR_F6_E13.cmd
if "%O%"=="7" call COMPROBAR_E13.cmd
if "%O%"=="8" call VALIDAR_E13.cmd rapido
if "%O%"=="9" call RESPALDAR_E13.cmd
if "%O%"=="11" call ANALIZAR_E13.cmd
if "%O%"=="12" call AUTORIZAR_DOMINIO_E13.cmd
if "%O%"=="13" call TUNEL_E13.cmd
if "%O%"=="14" call DEMO_E13.cmd --automatica
set "CAUCE_E13_MENU="
echo.
pause
goto menu
