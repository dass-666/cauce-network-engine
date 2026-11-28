@echo off
setlocal
cd /d "%~dp0"
:menu
cls
echo ==============================================================
echo   CAUCE E11 - laboratorio integral (NE + Monitor + Forms)
echo   Carpeta: %USERPROFILE%\cauce-lab-e11   Puertos 8400/9165/9180/9170
echo   Solo laboratorio: red simulada, portal propio, datos ficticios
echo ==============================================================
echo   1. Comprobar (solo lee)
echo   2. Demostracion: abrir los tres motores y el portal propio
echo   3. Detener todo
echo   4. Jornadas simuladas 6, 10, 20 y 50
echo   5. Validacion rapida (incluye 09b con Forms nativo)
echo   6. Prueba FISICA con el Samsung por USB (en persona)
echo   7. Respaldar datos (con todo detenido)
echo   8. Repetir solo F6 (corte fisico, en persona, unos 5 min)
echo   0. Salir
echo.
choice /c 123456780 /n /m "Elige una opcion: "
set "O=%ERRORLEVEL%"
if "%O%"=="9" exit /b 0
set "CAUCE_E11_MENU=1"
if "%O%"=="1" call COMPROBAR_E11.cmd
if "%O%"=="2" call DEMO_E11.cmd
if "%O%"=="3" call DETENER_E11.cmd
if "%O%"=="4" call JORNADAS_E11.cmd 6 10 20 50
if "%O%"=="5" call VALIDAR_E11.cmd rapido
if "%O%"=="6" call PRUEBA_FISICA_E11.cmd
if "%O%"=="7" call RESPALDAR_E11.cmd
if "%O%"=="8" call REPETIR_F6_E11.cmd
set "CAUCE_E11_MENU="
echo.
pause
goto menu
