@echo off
rem Cauce E13 - verificacion TRAS EL REINICIO y firma personal. Se abre sola al iniciar sesion (tarea programada).
rem No necesita administrador. Solo firma si las pruebas pasan Y se ejecutan despues de un reinicio posterior a los filtros.
setlocal
set "AQUI=%USERPROFILE%\Cauce-AI-Center\cauce-lab-e13\aislamiento"
if exist "%USERPROFILE%\cauce-lab-e13\datos\claves\aislamiento_firmado.json" exit /b 0
set "PYTHONIOENCODING=utf-8"
echo Cauce E13 - verificacion del aislamiento tras el reinicio. Espera unos minutos...
cd /d "%USERPROFILE%\Cauce-AI-Center\cauce-lab-e13\ne-src\scripts\e13"
python e13.py demo --no-abrir >nul 2>&1
cd /d "%USERPROFILE%\cauce-lab-e13\monitor"
.venv\Scripts\python.exe "%AQUI%\prueba_red_e13.py"
.venv\Scripts\python.exe "%AQUI%\aceptacion_e13.py" >nul 2>&1
echo.
type "%AQUI%\resultado_A1_A11.md"
echo.
.venv\Scripts\python.exe -c "import json,sys;r=json.load(open(r'%AQUI%\resultado_A1_A11.json',encoding='utf-8'));sys.exit(0 if r['veredicto']=='AISLAMIENTO_DEMOSTRADO_EN_ESTE_ENTORNO' and r.get('tras_reinicio') else 1)"
if errorlevel 1 (
  echo NO SE PUEDE FIRMAR: el resultado no es AISLAMIENTO DEMOSTRADO o no se ejecuto tras un reinicio. Avisa a Claude.
  pause
  exit /b 1
)
echo Si estas conforme con el resultado, firmalo a continuacion (tu nombre y FIRMO). Si no, cierra esta ventana.
.venv\Scripts\python.exe scripts\firmar_aislamiento.py "%AQUI%\resultado_A1_A11.json" --cuenta cauce_conector --clave "%USERPROFILE%\cauce-lab-e13\datos\claves\firma_aislamiento.dpapi" --salida "%USERPROFILE%\cauce-lab-e13\datos\claves\aislamiento_firmado.json"
pause
