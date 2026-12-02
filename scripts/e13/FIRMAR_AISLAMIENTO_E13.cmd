@echo off
rem Firma PERSONAL del resultado A1-A11 de Cauce E13. Solo la persona responsable, tras revisar resultado_A1_A11.md.
rem No abre el bloqueo por si sola: Monitor lo comprueba ademas como la cuenta en cada uso.
cd /d "%USERPROFILE%\cauce-lab-e13\monitor"
set "PYTHONIOENCODING=utf-8"
type "%USERPROFILE%\Cauce-AI-Center\cauce-lab-e13\aislamiento\resultado_A1_A11.md"
echo.
.venv\Scripts\python.exe scripts\firmar_aislamiento.py "%USERPROFILE%\Cauce-AI-Center\cauce-lab-e13\aislamiento\resultado_A1_A11.json" --cuenta cauce_conector --clave "%USERPROFILE%\cauce-lab-e13\datos\claves\firma_aislamiento.dpapi" --salida "%USERPROFILE%\cauce-lab-e13\datos\claves\aislamiento_firmado.json"
pause
