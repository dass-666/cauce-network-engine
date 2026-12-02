@echo off
rem E18d: deshace APLICAR_CONEXIONES_SIMULTANEAS (pide permiso de administrador).
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -NoExit -File \"%~dp0CONEXIONES_SIMULTANEAS.ps1\" -Revertir'"
