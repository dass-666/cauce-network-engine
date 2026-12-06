@echo off
rem P0 permanente (E31.1): comprueba que la candidata PUEDE abrir sus puertos, sin tocar a E14. Solo abre y cierra sockets temporales en 127.0.0.1.
rem Uso: COMPROBAR_PUERTOS.cmd [--raiz <clon del codigo>] [--destino <carpeta de la candidata>] [--json]
setlocal
where py >nul 2>nul && (py -3 -I "%~dp0comprobar_puertos.py" --manifiesto "%~dp0manifiesto.json" %* & exit /b %errorlevel%)
python -I "%~dp0comprobar_puertos.py" --manifiesto "%~dp0manifiesto.json" %*
exit /b %errorlevel%
