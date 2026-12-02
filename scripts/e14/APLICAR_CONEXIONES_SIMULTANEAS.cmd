@echo off
rem E18d: permite Wi-Fi y telefono USB a la vez y da preferencia a la Wi-Fi (pide permiso de administrador). Reversible.
powershell -NoProfile -Command "Start-Process powershell -Verb RunAs -ArgumentList '-NoProfile -ExecutionPolicy Bypass -NoExit -File \"%~dp0CONEXIONES_SIMULTANEAS.ps1\" -Aplicar'"
